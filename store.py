import json
import os
import tempfile
from datetime import datetime
from typing import Dict, List, Optional
from paths import DATA_DIR as DEFAULT_DATA_DIR
from filelock_compat import FileLock


class Store:
    def __init__(self, data_dir: str = None):
        self.data_dir = data_dir or DEFAULT_DATA_DIR
        self.listings_file = os.path.join(self.data_dir, "listings.json")
        self.alerts_file = os.path.join(self.data_dir, "alerts.json")
        # One lock guards the whole store so a read-modify-write in the CLI
        # process and one in the dashboard process can't interleave and lose
        # each other's writes.
        self.lock_path = os.path.join(self.data_dir, ".store.lock")
        os.makedirs(self.data_dir, exist_ok=True)
        self._ensure_files()

    def _lock(self) -> FileLock:
        return FileLock(self.lock_path)

    def _ensure_files(self):
        """Create empty JSON files if they don't exist."""
        for file_path in [self.listings_file, self.alerts_file]:
            if not os.path.exists(file_path):
                self._atomic_write(file_path, [])

    def _atomic_write(self, path: str, data) -> None:
        """Write JSON atomically: dump to a temp file in the same directory,
        flush+fsync, then os.replace() (atomic on POSIX and Windows). A crash
        or concurrent read never sees a half-written file."""
        dir_name = os.path.dirname(path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def _read_listings(self) -> List[Dict]:
        with open(self.listings_file, "r") as f:
            return json.load(f)

    def _write_listings(self, listings: List[Dict]) -> None:
        self._atomic_write(self.listings_file, listings)

    def _read_alerts(self) -> List[Dict]:
        with open(self.alerts_file, "r") as f:
            return json.load(f)

    def _write_alerts(self, alerts: List[Dict]) -> None:
        self._atomic_write(self.alerts_file, alerts)

    def save_listing(self, raw_listing: Dict) -> bool:
        """
        Save a listing, deduplicate by ID, and track price history.
        Returns True if the listing is new or price changed, False if unchanged.
        """
        listing_id = raw_listing.get("id")
        if not listing_id:
            raise ValueError("Listing must have an 'id' field.")

        normalized = {
            "id": listing_id,
            "title": raw_listing.get("title") or "",
            "price": self._parse_price(raw_listing.get("price", "$0")),
            "location": raw_listing.get("location") or "",
            "description": raw_listing.get("description") or "",
            "url": raw_listing.get("url", ""),
            "image_url": raw_listing.get("image_url", ""),
            "posted_time": raw_listing.get("posted_time", datetime.now().isoformat()),
            "category": raw_listing.get("category"),
            # Carried through from Bright Data. is_sold is the authoritative
            # delisting signal; the rest were previously discarded.
            "is_sold": raw_listing.get("is_sold"),
            "condition": raw_listing.get("condition"),
            "brand": raw_listing.get("brand"),
            "currency": raw_listing.get("currency"),
            "source_timestamp": raw_listing.get("source_timestamp"),
            "last_seen": datetime.now().isoformat(),
            "first_seen": None,
            "price_history": [],
            "absent_count": 0,
            "active": True,
            "alerted": False,
            "followup_alerted": False,
            "telegram_alerted": False,
            "valuation": None,
            "score": None,
            "score_reasons": [],
        }

        with self._lock():
            listings = self._read_listings()
            existing_index = self._find_index(listings, listing_id)

            if existing_index is not None:
                existing = listings[existing_index]
                normalized["first_seen"] = existing.get("first_seen", datetime.now().isoformat())
                normalized["price_history"] = existing.get("price_history", [])
                normalized["absent_count"] = existing.get("absent_count", 0)
                normalized["alerted"] = existing.get("alerted", False)
                normalized["followup_alerted"] = existing.get("followup_alerted", False)
                normalized["telegram_alerted"] = existing.get("telegram_alerted", False)
                normalized["valuation"] = existing.get("valuation")
                normalized["score"] = existing.get("score")
                normalized["score_reasons"] = existing.get("score_reasons", [])

                old_price = existing.get("price")
                new_price = normalized["price"]
                if old_price != new_price:
                    normalized["price_history"].append({
                        "old_price": old_price,
                        "new_price": new_price,
                        "timestamp": datetime.now().isoformat(),
                        "changed_from": existing.get("url"),
                    })
                    normalized["absent_count"] = 0
                    listings[existing_index] = normalized
                    self._write_listings(listings)
                    return True
                else:
                    existing["last_seen"] = normalized["last_seen"]
                    existing["absent_count"] = 0
                    existing["title"] = normalized["title"]
                    existing["description"] = normalized["description"]
                    existing["category"] = normalized["category"]
                    existing["price"] = normalized["price"]
                    # A sold listing normally keeps the same price, so it
                    # arrives down THIS branch. Refreshing is_sold here is
                    # what makes sale detection work at all.
                    for k in ("is_sold", "condition", "brand", "currency",
                              "source_timestamp"):
                        if normalized.get(k) is not None:
                            existing[k] = normalized[k]
                    self._write_listings(listings)
                    return False
            else:
                normalized["first_seen"] = datetime.now().isoformat()
                normalized["price_history"].append({
                    "old_price": None,
                    "new_price": normalized["price"],
                    "timestamp": normalized["first_seen"],
                    "changed_from": None,
                })
                listings.append(normalized)
                self._write_listings(listings)
                return True

    def _find_index(self, listings: List[Dict], listing_id: str) -> Optional[int]:
        for idx, listing in enumerate(listings):
            if listing.get("id") == listing_id:
                return idx
        return None

    def get_listing(self, listing_id: str) -> Optional[Dict]:
        listings = self._read_listings()
        idx = self._find_index(listings, listing_id)
        return listings[idx] if idx is not None else None

    def get_all_listings(self, active_only: bool = True) -> List[Dict]:
        listings = self._read_listings()
        if active_only:
            return [l for l in listings if l.get("active", True)]
        return listings

    def mark_inactive(self, listing_id: str) -> None:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["active"] = False
                self._write_listings(listings)

    def increment_absent(self, listing_id: str) -> int:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["absent_count"] = listings[idx].get("absent_count", 0) + 1
                new_count = listings[idx]["absent_count"]
                self._write_listings(listings)
                return new_count
            return 0

    def mark_alerted(self, listing_id: str, score: int, draft: str) -> None:
        """Record that we alerted a human about this listing.

        This is deliberately independent of the CRM push (see
        mark_crm_pushed). One flag must not gate the other: a failed Odoo
        push should be retried on the next scan *without* re-sending an
        alert to a seller we have already pinged.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            listing_url = None
            if idx is not None:
                listings[idx]["alerted"] = True
                listings[idx]["score_at_alert"] = score
                listings[idx]["draft_at_alert"] = draft
                listings[idx]["alerted_at"] = datetime.now().isoformat()
                # Legacy key, kept so records written by older versions and
                # anything still reading it stay consistent.
                listings[idx]["alert_timestamp"] = listings[idx]["alerted_at"]
                listing_url = listings[idx].get("url")
                self._write_listings(listings)

            alerts = self._read_alerts()
            alerts.append({
                "listing_id": listing_id,
                "timestamp": datetime.now().isoformat(),
                "score_at_alert": score,
                "draft": draft,
                "listing_url": listing_url,
            })
            self._write_alerts(alerts)

    def mark_followup_alerted(self, listing_id: str) -> None:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["followup_alerted"] = True
                self._write_listings(listings)

    def is_alerted(self, listing_id: str) -> bool:
        listing = self.get_listing(listing_id)
        return bool(listing and listing.get("alerted", False))

    def is_followup_alerted(self, listing_id: str) -> bool:
        listing = self.get_listing(listing_id)
        return bool(listing and listing.get("followup_alerted", False))

    def mark_crm_pushed(self, listing_id: str, crm_record_id) -> None:
        """Record a *successful* Odoo push. Called only on success, so a
        failed push leaves crm_pushed_at unset and the next scan retries
        it — without re-alerting (that's mark_alerted's separate flag)."""
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["crm_pushed_at"] = datetime.now().isoformat()
                listings[idx]["crm_record_id"] = crm_record_id
                self._write_listings(listings)

    def is_crm_pushed(self, listing_id: str) -> bool:
        listing = self.get_listing(listing_id)
        return bool(listing and listing.get("crm_pushed_at"))

    def is_telegram_alerted(self, listing_id: str) -> bool:
        listing = self.get_listing(listing_id)
        return bool(listing and listing.get("telegram_alerted", False))

    def mark_telegram_alerted(self, listing_id: str) -> None:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["telegram_alerted"] = True
                self._write_listings(listings)

    def update_valuation(self, listing_id: str, valuation: Dict) -> None:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["valuation"] = valuation
                self._write_listings(listings)

    def update_score(self, listing_id: str, score: int, reasons: List[str]) -> None:
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is not None:
                listings[idx]["score"] = score
                listings[idx]["score_reasons"] = reasons
                self._write_listings(listings)

    def _parse_price(self, price_str) -> float:
        """Convert price string like '$18,500' to float 18500.0."""
        if price_str is None:
            return 0.0
        if isinstance(price_str, (int, float)):
            return float(price_str)
        cleaned = str(price_str).replace("$", "").replace(",", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return 0.0

    def get_alert_export(self) -> List[Dict]:
        return self._read_alerts()

    def remove_where(self, predicate) -> int:
        """Remove every listing for which predicate(listing) is True.
        Returns the number removed."""
        with self._lock():
            listings = self._read_listings()
            kept = [l for l in listings if not predicate(l)]
            removed = len(listings) - len(kept)
            if removed:
                self._write_listings(kept)
            return removed
