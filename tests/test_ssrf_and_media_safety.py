"""The image cache fetches attacker-influenceable URLs. These pin the guard.

`image_url` / `image_urls` come off a scraper, so the host in them is
chosen by whoever posted the listing. Without a guard, fetch_and_store is
a server-side request forgery primitive aimed at whatever network the ECS
task sits in — including the metadata endpoint at 169.254.169.254.
"""
import socket
from unittest import mock

import pytest

import image_cache


# --- scheme allowlist -------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://example.com/a.jpg",        # cleartext
    "file:///etc/passwd",
    "gopher://example.com/a",
    "ftp://example.com/a.jpg",
    "data:image/png;base64,AAAA",
    "//example.com/a.jpg",             # protocol-relative
    "",
    None,
])
def test_only_https_is_fetchable(url):
    assert image_cache.is_fetchable(url) is False


# --- host must resolve public ----------------------------------------

BLOCKED_HOSTS = [
    "https://169.254.169.254/latest/meta-data/",   # cloud metadata
    "https://127.0.0.1/a.jpg",
    "https://localhost/a.jpg",
    "https://10.0.0.5/a.jpg",
    "https://192.168.1.1/a.jpg",
    "https://172.16.0.1/a.jpg",
    "https://[::1]/a.jpg",
    "https://0.0.0.0/a.jpg",
    "https://100.64.0.1/a.jpg",                    # CGNAT
]


@pytest.mark.parametrize("url", BLOCKED_HOSTS)
def test_private_and_link_local_hosts_are_refused(url):
    assert image_cache.is_fetchable(url) is False


def test_metadata_endpoint_is_refused_even_ipv6_mapped():
    assert image_cache.is_fetchable("https://[::ffff:169.254.169.254]/a") is False


def test_a_public_host_is_fetchable():
    with mock.patch.object(image_cache.socket, "getaddrinfo",
                           return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
        assert image_cache.is_fetchable("https://example.com/a.jpg") is True


def test_a_name_resolving_to_both_public_and_private_is_refused():
    """DNS rebinding shape: the connection could take either address."""
    with mock.patch.object(image_cache.socket, "getaddrinfo",
                           return_value=[(2, 1, 6, "", ("93.184.216.34", 443)),
                                         (2, 1, 6, "", ("169.254.169.254", 443))]):
        assert image_cache.is_fetchable("https://evil.example/a.jpg") is False


def test_unresolvable_host_is_refused():
    with mock.patch.object(image_cache.socket, "getaddrinfo",
                           side_effect=socket.gaierror("nope")):
        assert image_cache.is_fetchable("https://nx.example/a.jpg") is False


# --- the guard is actually wired into fetch_and_store -----------------

def test_fetch_and_store_refuses_a_blocked_url_without_opening_a_socket():
    with mock.patch.object(image_cache.requests, "get") as get:
        cid, status = image_cache.fetch_and_store(
            "https://169.254.169.254/latest/meta-data/iam/")
    assert cid is None
    assert status == image_cache.BLOCKED_URL
    get.assert_not_called()


def test_fetch_and_store_refuses_plain_http_without_opening_a_socket():
    with mock.patch.object(image_cache.requests, "get") as get:
        cid, status = image_cache.fetch_and_store("http://example.com/a.jpg")
    assert status == image_cache.BLOCKED_URL
    get.assert_not_called()


def test_redirects_are_not_followed():
    """A permitted public host must not be able to bounce us inward."""
    resp = mock.Mock(status_code=302, ok=True, headers={"Location": "https://169.254.169.254/"})
    with mock.patch.object(image_cache, "is_fetchable", return_value=True), \
         mock.patch.object(image_cache.requests, "get", return_value=resp) as get:
        cid, status = image_cache.fetch_and_store("https://example.com/a.jpg")
    assert get.call_args.kwargs["allow_redirects"] is False
    assert cid is None
    assert status == image_cache.BLOCKED_URL


def test_a_blocked_url_gets_an_explaining_state_not_a_blank():
    state = image_cache.listing_image_state(
        {"image_url": "https://x/a.jpg", "image_status": image_cache.BLOCKED_URL})
    assert state["state"] == image_cache.BLOCKED_URL
    assert state["message"]
    assert state["ids"] == []


# --- no svg, ever -----------------------------------------------------

def test_svg_is_not_a_storable_content_type():
    """SVG is script-bearing; serving one from our origin is stored XSS."""
    assert "image/svg+xml" not in image_cache.ALLOWED_CONTENT_TYPES
    assert all(ext in (".jpg", ".png", ".webp", ".gif")
               for ext in image_cache.ALLOWED_CONTENT_TYPES.values())


# --- how our copies are SERVED ---------------------------------------
#
# We store bytes fetched from an external host and hand them back from
# our own origin. The extension allowlist above is the primary defence;
# these headers are the second layer.

@pytest.fixture
def media(tmp_path, monkeypatch):
    """A logged-in user and one real cached image on disk."""
    import dashboard
    from fastapi.testclient import TestClient

    image_dir = tmp_path / "images"
    image_dir.mkdir()
    cache_id = "a" * 40 + ".jpg"
    (image_dir / cache_id).write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 64)
    monkeypatch.setattr(image_cache, "IMAGE_DIR", str(image_dir))

    listing = {"id": "M1", "title": "JD", "active": True,
               "cached_images": [cache_id], "image_status": image_cache.CACHED}
    monkeypatch.setattr(dashboard._store, "get_listing",
                        lambda lid: listing if lid == "M1" else None)

    users = dashboard._users
    if users.by_username("mediauser") is None:
        users.create("mediauser", "correct-horse-battery")
    client = TestClient(dashboard.app, follow_redirects=False)
    client.post("/login", data={"username": "mediauser",
                                "password": "correct-horse-battery"})
    return client


def test_media_requires_a_session():
    import dashboard
    from fastapi.testclient import TestClient
    anon = TestClient(dashboard.app, follow_redirects=False)
    assert anon.get("/media/listing/M1/0").status_code in (302, 303, 401)


def test_media_is_served_with_nosniff_and_a_disposition(media):
    resp = media.get("/media/listing/M1/0")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"].startswith("inline;")
    # The saved filename is our cache id, never anything the source host chose.
    assert "a" * 40 in resp.headers["content-disposition"]


@pytest.mark.parametrize("path", [
    "/media/listing/M1/-1",
    "/media/listing/M1/99",
    "/media/listing/..%2F..%2F..%2Fetc%2Fpasswd/0",
    "/media/listing/M1/..%2F..%2Fetc%2Fpasswd",
])
def test_media_refuses_out_of_range_and_traversal(media, path):
    assert media.get(path).status_code in (404, 422)


@pytest.mark.parametrize("bad", [
    "../../../etc/passwd",
    "a" * 40 + ".jpg/../../x",
    "0" * 40 + ".svg",
    "0" * 39 + ".jpg",
    "/etc/passwd",
    "",
])
def test_path_for_id_refuses_anything_not_a_cache_id(bad):
    assert image_cache.path_for_id(bad) is None


def test_path_for_id_accepts_a_real_cache_id():
    assert image_cache.path_for_id("0" * 40 + ".jpg") is not None
