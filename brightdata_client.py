import time
import json
import requests

import image_cache
import settings
import snapshot_ledger
from exceptions import ScanAborted, MissingSearchConfigError


class BrightDataClient:
    @staticmethod
    def normalize_record(raw: dict) -> dict:
        images = raw.get("images") or []
        price = raw.get("final_price", raw.get("initial_price"))
        breadcrumbs = raw.get("breadcrumbs") or []
        category = raw.get("root_category") or (
            breadcrumbs[0].get("breadcrumbs_name") if breadcrumbs else None
        )
        return {
            "id": raw.get("product_id") or raw.get("id") or raw.get("url", "")[:80],
            "title": raw.get("title", ""),
            "price": f"${price}" if price is not None else "$0",
            "location": raw.get("location", ""),
            "description": raw.get("description") or raw.get("seller_description") or "",
            "url": raw.get("url", ""),
            # First photo, kept under the original name so every existing
            # reader keeps working.
            "image_url": images[0] if images else "",
            # ALL photos, not just the first. The raw snapshot carries
            # 5336 images across 975 records (~5.5 each) and this used to
            # discard every one but images[0]. These are signed fbcdn
            # URLs with a ~4-day life; image_cache copies the bytes at
            # scan time and nothing renders from these URLs directly.
            "image_urls": [u for u in images if u][:image_cache.MAX_IMAGES_PER_LISTING],
            "posted_time": raw.get("listing_date", ""),
            "category": category,
            # Authoritative delisting signal. Bright Data returns this on
            # every record and it used to be dropped here, which is why
            # "is it gone?" was being inferred from absence instead of read
            # directly. None means "not reported", which is NOT sold —
            # only an explicit True deactivates a listing.
            "is_sold": raw.get("is_sold"),
            # Previously discarded for no reason; all useful downstream.
            "condition": raw.get("condition"),
            "brand": raw.get("brand"),
            "currency": raw.get("currency"),
            # Bright Data's own scrape time. Named distinctly so it can't be
            # confused with our first_seen/last_seen bookkeeping.
            "source_timestamp": raw.get("timestamp"),
        }

    def __init__(self):
        # Fails loudly with a clear message if either key is missing.
        self.api_key, self.dataset_id = settings.require(
            "BRIGHT_DATA_API_KEY", "BRIGHT_DATA_DATASET_ID"
        )
        self.timeout = settings.HTTP_TIMEOUT
        self.async_url = "https://api.brightdata.com/datasets/v3/trigger"

    def trigger_async(
        self,
        keyword: str,
        limit: int = 1000,
        extra_input: dict = None,
        notify: bool = False,
        include_errors: bool = True,
    ) -> dict:
        """Trigger Bright Data async mode and return the raw response."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        params = {
            "dataset_id": self.dataset_id,
            "notify": str(notify).lower(),
            "include_errors": str(include_errors).lower(),
            "type": "discover_new",
            "discover_by": "keyword",
            "limit_per_input": limit,
        }
        input_record = {"keyword": keyword}
        if extra_input:
            input_record.update(extra_input)
        payload = {"input": [input_record]}

        # Log what was ASKED FOR, never what authenticates it. The
        # Authorization header is not printed, and the dataset id is
        # redacted out of the params: scan output ends up in log files,
        # screenshots and support tickets, and account-scoped identifiers
        # do not belong in any of those.
        loggable_params = dict(params, dataset_id="<redacted>")
        print(f"   Request URL: {self.async_url}")
        print(f"   Params: {loggable_params}")
        print(f"   Payload: {payload}")

        response = requests.post(
            self.async_url,
            params=params,
            json=payload,
            headers=headers,
            timeout=self.timeout,
        )
        print(f"   Status: {response.status_code}")
        print(f"   Response: {response.text[:500]}")
        response.raise_for_status()
        return response.json()

    def start_fetch(self, keyword: str, limit: int = 1000, extra_input: dict = None,
                    run_id: str = None) -> str:
        """Start async fetch and return the snapshot_id immediately.

        The id is written to the snapshot ledger BEFORE returning, so it
        can never be lost to a crash between trigger and first poll —
        the window in which the money is already spent but nothing local
        knows the snapshot exists. See snapshot_ledger.py.
        """
        result = self.trigger_async(keyword, limit, extra_input)
        snapshot_id = result.get("snapshot_id")
        if snapshot_id:
            try:
                snapshot_ledger.record_trigger(
                    snapshot_id, keyword=keyword,
                    city=(extra_input or {}).get("city"),
                    run_id=run_id, limit=limit,
                )
            except Exception as e:
                # Ledger trouble must not lose a snapshot we just paid
                # for — print it loudly and carry the id in the log.
                print(f"   ⚠️ Could not write snapshot {snapshot_id} to the "
                      f"ledger: {e}. RECORD THIS ID MANUALLY.")
        return snapshot_id

    def poll_status(self, snapshot_id: str, timeout: int = 600, stop_check=None) -> bool:  # noqa: C901
        """Poll until snapshot is ready.

        Bright Data returns a 404 when the snapshot is not ready yet, a 202
        while it is still processing, and a 200 once the snapshot resource is
        available.

        `stop_check`, if given, is called between poll attempts; if it
        returns True the poll aborts immediately with ScanAborted, so a
        pause takes effect within a couple of seconds instead of blocking
        for the full `timeout` (up to 10 minutes).
        """
        status_url = f"https://api.brightdata.com/datasets/v3/snapshot/{snapshot_id}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        deadline = time.time() + timeout

        while True:
            if stop_check is not None and stop_check():
                raise ScanAborted("Snapshot polling interrupted by pause/stop request.")

            resp = requests.get(status_url, headers=headers, timeout=self.timeout)
            if resp.status_code == 200:
                snapshot_ledger.update_state(snapshot_id, snapshot_ledger.READY)
                return True
            if resp.status_code == 404:
                if time.time() >= deadline:
                    # STUCK, not empty. The records are paid for and may
                    # still land; the ledger keeps the id so they can be
                    # collected later.
                    snapshot_ledger.update_state(
                        snapshot_id, snapshot_ledger.STUCK,
                        note=f"not ready after {timeout}s")
                    raise TimeoutError(
                        f"Snapshot {snapshot_id} did not become available within {timeout}s. "
                        "It is recorded STUCK in the ledger — already billed, records "
                        "may still arrive. Do NOT treat it as zero results."
                    )
                self._interruptible_sleep(2, stop_check)
                continue
            if resp.status_code >= 400:
                resp.raise_for_status()

            # Non-404 status body before the snapshot is ready: retryable.
            self._interruptible_sleep(2, stop_check)

    @staticmethod
    def _reusable_snapshot(keyword: str, extra_input: dict, run_id: str):
        """The ledger entry for this cell, if one exists. Never raises —
        a ledger problem must degrade to 'trigger a fresh one', which
        costs money but always works, rather than aborting the run."""
        try:
            return snapshot_ledger.find(
                keyword=keyword, city=(extra_input or {}).get("city"),
                run_id=run_id)
        except Exception as e:
            print(f"   ⚠️ Could not read the snapshot ledger ({e}); "
                  "triggering a fresh snapshot.")
            return None

    @staticmethod
    def _interruptible_sleep(seconds: float, stop_check=None) -> None:
        """Sleep in short steps so a stop request is noticed quickly."""
        end = time.time() + seconds
        while time.time() < end:
            if stop_check is not None and stop_check():
                raise ScanAborted("Interrupted by pause/stop request.")
            time.sleep(min(0.5, end - time.time()))

    def fetch_snapshot(self, snapshot_id: str) -> list:
        """Fetch the snapshot data.

        Bright Data's snapshot endpoint can return NDJSON (one JSON object
        per line) unless you explicitly ask for `format=json`. As a fallback
        (in case format=json is ever ignored), parse line-by-line.
        """
        fetch_url = f"https://api.brightdata.com/datasets/v3/snapshot/{snapshot_id}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        resp = requests.get(
            fetch_url, headers=headers, params={"format": "json"}, timeout=self.timeout
        )
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError:
            records = []
            for line in resp.text.splitlines():
                line = line.strip()
                if line:
                    records.append(json.loads(line))
            return records

    def fetch_listings(
        self, keyword: str, limit: int = 1000, extra_input: dict = None,
        stop_check=None, run_id: str = None, reuse: bool = False
    ) -> list:
        """High-level: trigger -> poll -> fetch -> return records.

        `stop_check` is threaded into poll_status so a pause during the
        (potentially multi-minute) polling wait aborts cleanly.

        `reuse=True` makes this RESUMABLE. Before spending anything it
        asks the snapshot ledger whether this exact (run_id, keyword,
        city) cell already has a snapshot, and re-fetches that instead of
        triggering a new one. A snapshot already consumed is still
        reusable — the records are paid for and the provider serves them
        again.

        WHY: a 12-request measurement run was interrupted twice, once by
        a kill and once by an unhandled HTTP 400. Both times the billed
        snapshots survived on the provider's side and the local process
        knew nothing about them. Re-running the measurement from scratch
        would have paid for the first eight requests a second time.

        Off by default. A normal scan wants fresh inventory, and silently
        serving yesterday's records to a scan would be its own defect.
        """
        if reuse:
            existing = self._reusable_snapshot(keyword, extra_input, run_id)
            if existing:
                snapshot_id = existing["snapshot_id"]
                print(f"   ♻️  Reusing snapshot {snapshot_id} for "
                      f"'{keyword}' / {(extra_input or {}).get('city')!r} "
                      f"(state: {existing.get('state')}) — already paid for, "
                      "not re-triggering.")
                self.poll_status(snapshot_id, timeout=600, stop_check=stop_check)
                records = self.fetch_snapshot(snapshot_id)
                if isinstance(records, dict) and "data" in records:
                    records = records["data"]
                snapshot_ledger.update_state(
                    snapshot_id, snapshot_ledger.CONSUMED, records=len(records))
                print(f"   ✅ Recovered {len(records)} records at no extra cost.")
                return [self.normalize_record(r) for r in records]

        print(f"Triggering Bright Data discovery for '{keyword}' (limit: {limit})...")
        # No fallback. This used to default to {"city": "all"} — a config
        # error silently became a nationwide scrape, billed per record and
        # returning inventory from anywhere in the country. Abort instead.
        if not extra_input:
            raise MissingSearchConfigError(
                "No search targeting supplied to fetch_listings(): extra_input is "
                f"{extra_input!r}. Expected a location payload from "
                "config.build_search_filters(). Refusing to run an untargeted "
                "(nationwide) scrape. Fix the search configuration and re-run."
            )
        if not extra_input.get("city"):
            raise MissingSearchConfigError(
                "Search targeting is missing a city: "
                f"{extra_input!r}. Refusing to run an untargeted (nationwide) "
                "scrape. Fix the search configuration and re-run."
            )

        snapshot_id = self.start_fetch(keyword, limit, extra_input=extra_input,
                                       run_id=run_id)
        if not snapshot_id:
            raise RuntimeError("Bright Data did not return a snapshot_id.")
        print(f"   Snapshot ID: {snapshot_id}. Waiting for processing...")
        self.poll_status(snapshot_id, timeout=600, stop_check=stop_check)
        print("   Snapshot ready. Fetching data...")
        records = self.fetch_snapshot(snapshot_id)
        if isinstance(records, dict) and "data" in records:
            records = records["data"]
        print(f"   ✅ Fetched {len(records)} records.")
        snapshot_ledger.update_state(snapshot_id, snapshot_ledger.CONSUMED,
                                     records=len(records))
        return [self.normalize_record(r) for r in records]
