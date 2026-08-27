"""
Listing photos, copied to our own storage instead of hotlinked.

WHY THIS EXISTS
---------------
Bright Data returns Facebook Marketplace CDN URLs, and those URLs are
signed and time-limited. Every one carries `oh=` (a signature) and `oe=`
(an expiry, hex Unix seconds). Measured against the delivered store on
2026-08-20: 431 of 431 listings held an fbcdn URL, and 431 of 431 had
already expired — the newest expiry was 2026-07-29, roughly three weeks
earlier. The observed signed lifetime is about four to five days from
scrape.

Hotlinking a URL with a four-day life means a listing's photo is visible
for four days and then silently becomes a broken image forever. That is
not a transient failure to retry around; it is the guaranteed end state
of every photo we do not copy.

So: at scrape time, while the signature is still valid, we fetch the
bytes and write them to our own storage. After that the signed URL can
expire freely — we are serving our own copy and never touch fbcdn again.

CONTENT-ADDRESSED, NOT LISTING-KEYED
------------------------------------
The cache key is a hash of the URL's *identity* (scheme + host + path),
deliberately excluding the query string. Facebook re-signs the same
underlying image with a fresh `oh`/`oe` on every scrape, so keying on the
full URL would store the same bytes again on every scan and never hit
cache. Keying on the path means a re-scrape of an unchanged photo is a
cache hit, and the expiry churn in the query string is ignored.

FAILURE IS RECORDED, NOT SWALLOWED
----------------------------------
`fetch_and_store` returns a status string, never a bare None. The caller
persists it, and the UI renders the distinction between "we never tried",
"the source is gone", and "we have it". A photo that cannot be shown must
say why; see dashboard.py's image cell.
"""
import hashlib
import ipaddress
import os
import re
import socket
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from paths import DATA_DIR

# Where the copies live. On the deployed stack DATA_DIR is the EFS mount
# (see docker/Dockerfile), so cached photos survive task restarts and are
# shared by the dashboard and the scheduled scanner.
IMAGE_DIR = os.path.join(DATA_DIR, "images")

# A listing page shows at most this many photos. Bright Data returns up to
# 10; the raw snapshot averages ~5.5 per record (5336 images across 975
# records). Capping keeps a scan's extra fetches bounded.
MAX_IMAGES_PER_LISTING = 6

FETCH_TIMEOUT = 15.0

# Refuse anything that is not actually an image, and anything absurdly
# large — we are copying attacker-influenced URLs from a scraper.
MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

# Status values persisted on the listing and read by the UI.
CACHED = "cached"            # we hold our own copy; always renderable
SOURCE_GONE = "source_gone"  # the signed URL expired or 404'd
FETCH_FAILED = "fetch_failed"  # network/timeout/unreadable response
NOT_AN_IMAGE = "not_an_image"  # responded, but not an image payload
NO_SOURCE = "no_source"       # the listing never had a photo URL
NOT_FETCHED = "not_fetched"   # never attempted (pre-cache listing)

# A cache id is <40 hex chars><extension>. Anything else is rejected
# before it reaches the filesystem — this value arrives from a URL path.
_SAFE_ID = re.compile(r"^[0-9a-f]{40}\.(jpg|png|webp|gif)$")


def _ensure_dir() -> None:
    os.makedirs(IMAGE_DIR, exist_ok=True)


def cache_key(url: str) -> str:
    """Stable identity for an image, ignoring the signature/expiry.

    Facebook re-signs the same photo on every scrape, so `oh`/`oe`/`ccb`
    change while the bytes do not. Hashing scheme+host+path gives the
    same key across re-scrapes of an unchanged photo.
    """
    parsed = urlparse(url or "")
    identity = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return hashlib.sha1(identity.encode("utf-8")).hexdigest()


def path_for_id(cache_id: str) -> Optional[str]:
    """Absolute path for a cache id, or None if the id is malformed.

    The id comes off an HTTP route, so it is validated against a strict
    pattern rather than passed to os.path.join on trust.
    """
    if not cache_id or not _SAFE_ID.match(cache_id):
        return None
    return os.path.join(IMAGE_DIR, cache_id)


def is_cached(cache_id: str) -> bool:
    path = path_for_id(cache_id)
    return bool(path and os.path.exists(path))


def _existing_id(key: str) -> Optional[str]:
    """Find an already-stored copy for this key under any extension."""
    for ext in (".jpg", ".png", ".webp", ".gif"):
        candidate = key + ext
        if os.path.exists(os.path.join(IMAGE_DIR, candidate)):
            return candidate
    return None


# --- SSRF GUARD -------------------------------------------------------
#
# fetch_and_store copies bytes from a URL that came out of a scraper, so
# the host is attacker-influenceable: a listing can carry any image_url
# its poster likes. Without a guard this function is a request forgery
# primitive pointed at whatever network the task happens to sit in — on
# ECS that includes the instance metadata endpoint at 169.254.169.254
# and the whole of the VPC's RFC1918 space.
#
# Three rules, all enforced before a socket is opened:
#   1. https only. No http (cleartext, and the usual way an internal
#      service is reached), no file://, no gopher://, no data:.
#   2. The host must resolve to a public address. Every A/AAAA record is
#      checked, not just the first, because a hostname can resolve to a
#      public and a private address at once.
#   3. Redirects are NOT followed. A permitted public host that 302s to
#      169.254.169.254 would otherwise walk straight through rules 1
#      and 2, which are applied to the original URL only.
#
# If redirects are ever enabled, resolve and re-validate EVERY hop —
# checking only the final URL is the same bug one step later.
ALLOWED_SCHEMES = frozenset({"https"})

BLOCKED_URL = "blocked_url"  # scheme/host refused by the guard


def _is_public_ip(raw: str) -> bool:
    """True only for a global-scope address.

    ip_address() classifies loopback, link-local (169.254.0.0/16, which
    is where cloud metadata lives), the RFC1918 private ranges, CGNAT,
    multicast and the reserved blocks. `is_global` is the inverse of all
    of them, so this needs no hand-written range list to fall behind.
    """
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        # ::ffff:169.254.169.254 is the metadata endpoint wearing a hat.
        ip = ip.ipv4_mapped
    return ip.is_global


def is_fetchable(url: str) -> bool:
    """Is this URL safe to fetch — right scheme, public host?

    Returns False rather than raising: a listing with a hostile or
    malformed image URL is a photo we skip, not a scan we abort.
    """
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return False
    host = parsed.hostname
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443,
                                   proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    if not infos:
        return False
    # EVERY resolved address must be public. A name that returns one
    # public and one private address is a DNS-rebinding shape, and the
    # connection could take either.
    return all(_is_public_ip(info[4][0]) for info in infos)


def fetch_and_store(url: str) -> Tuple[Optional[str], str]:
    """Copy one image to our storage. Returns (cache_id, status).

    Never raises. A photo we cannot copy must not abort a scan — the
    lead is worth more than the picture — but the reason is returned so
    it can be persisted and shown, rather than collapsing to a blank.
    """
    if not url:
        return None, NO_SOURCE
    if not is_fetchable(url):
        return None, BLOCKED_URL

    key = cache_key(url)
    existing = _existing_id(key)
    if existing:
        return existing, CACHED

    _ensure_dir()
    try:
        # allow_redirects=False is load-bearing, not a default being
        # restated: see the SSRF guard note above.
        resp = requests.get(url, timeout=FETCH_TIMEOUT, stream=True,
                            allow_redirects=False)
    except requests.RequestException:
        return None, FETCH_FAILED

    # An expired signature comes back as 403 or 410 from fbcdn; a removed
    # photo as 404. All three mean the same thing operationally: the
    # source no longer has it, and retrying will not help.
    # With allow_redirects=False a 3xx arrives here as a "successful"
    # response with no body. Treat it as blocked rather than letting it
    # fall through to the content-type check: the redirect target was
    # never validated, and following it is exactly what the guard
    # exists to prevent.
    if 300 <= resp.status_code < 400:
        resp.close()
        return None, BLOCKED_URL
    if resp.status_code in (403, 404, 410):
        resp.close()
        return None, SOURCE_GONE
    if not resp.ok:
        resp.close()
        return None, FETCH_FAILED

    content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    ext = ALLOWED_CONTENT_TYPES.get(content_type)
    if ext is None:
        resp.close()
        return None, NOT_AN_IMAGE

    cache_id = key + ext
    path = os.path.join(IMAGE_DIR, cache_id)
    # Write to a temp name and rename, so a crash mid-download cannot
    # leave a truncated file that later reads as a valid cache hit.
    tmp_path = path + ".part"
    total = 0
    try:
        with open(tmp_path, "wb") as handle:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise ValueError("image exceeds size cap")
                handle.write(chunk)
        if total == 0:
            raise ValueError("empty response body")
        os.replace(tmp_path, path)
    except (OSError, ValueError, requests.RequestException):
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return None, FETCH_FAILED
    finally:
        resp.close()

    return cache_id, CACHED


def source_urls(listing: Dict) -> List[str]:
    """Every source URL we know for a listing, newest field first.

    `image_urls` is the full list captured from Bright Data. `image_url`
    is the single-photo field that predates it and is still written for
    back-compatibility; a listing stored before the list existed has only
    that one.
    """
    urls = [u for u in (listing.get("image_urls") or []) if u]
    if not urls:
        single = listing.get("image_url")
        if single:
            urls = [single]
    return urls[:MAX_IMAGES_PER_LISTING]


def prefetch_listing(listing: Dict, logger=print) -> Dict:
    """Copy a listing's photos while its signed URLs are still valid.

    Called from the scan path. Returns the fields to persist:
    `cached_images` (ids we can serve) and `image_status` (why, if we
    cannot serve any).
    """
    urls = source_urls(listing)
    if not urls:
        return {"cached_images": [], "image_status": NO_SOURCE}

    cached: List[str] = []
    statuses: List[str] = []
    for url in urls:
        cache_id, status = fetch_and_store(url)
        statuses.append(status)
        if cache_id:
            cached.append(cache_id)

    if cached:
        status = CACHED
    elif SOURCE_GONE in statuses:
        # The commonest real case: we found the listing after its photo
        # URLs had already expired.
        status = SOURCE_GONE
    elif NOT_AN_IMAGE in statuses:
        status = NOT_AN_IMAGE
    else:
        status = FETCH_FAILED

    if status != CACHED:
        logger(f"   ⚠️ No photo copied for listing "
               f"{listing.get('id')}: {status} "
               f"({len(urls)} source URL(s) tried).")

    return {"cached_images": cached, "image_status": status}


def listing_image_state(listing: Dict) -> Dict:
    """What the UI should show for this listing's photos.

    Returns ids to render plus an explicit state and a human sentence.
    There is deliberately no "blank" outcome: a listing with no visible
    photo carries the reason it has none.
    """
    cached = [cid for cid in (listing.get("cached_images") or []) if is_cached(cid)]
    if cached:
        return {"state": CACHED, "ids": cached, "message": ""}

    stored_status = listing.get("image_status")
    urls = source_urls(listing)

    if stored_status == NO_SOURCE or not urls:
        return {"state": NO_SOURCE, "ids": [],
                "message": "This listing was posted without photos."}
    if stored_status in (SOURCE_GONE, FETCH_FAILED, NOT_AN_IMAGE,
                         BLOCKED_URL):
        return {"state": stored_status, "ids": [],
                "message": {
                    SOURCE_GONE: "Photo expired at the source before it "
                                 "could be copied.",
                    FETCH_FAILED: "Photo could not be downloaded — "
                                  "retry on the next scan.",
                    NOT_AN_IMAGE: "The source returned something that was "
                                  "not an image.",
                    BLOCKED_URL: "Photo URL was refused for safety — it "
                                 "was not a public https address.",
                }[stored_status]}

    # No status recorded at all: stored before photo copying existed.
    return {"state": NOT_FETCHED, "ids": [],
            "message": "Photo not copied yet — this listing predates photo "
                       "caching. It will be copied on the next scan."}
