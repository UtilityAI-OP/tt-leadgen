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
        self.deleted_audit_file = os.path.join(
            self.data_dir, "deleted_listings_audit.json")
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
        for file_path in [self.listings_file, self.alerts_file,
                          self.deleted_audit_file]:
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
            "equipment_category": raw_listing.get("equipment_category"),
            # Carried through from Bright Data. is_sold is the authoritative
            # delisting signal; the rest were previously discarded.
            "is_sold": raw_listing.get("is_sold"),
            "condition": raw_listing.get("condition"),
            "brand": raw_listing.get("brand"),
            "currency": raw_listing.get("currency"),
            "source_timestamp": raw_listing.get("source_timestamp"),
            "seller_name": raw_listing.get("seller_name"),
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

                old_price = existing.get("price")
                new_price = normalized["price"]
                if old_price != new_price:
                    # ------------------------------------------------------
                    # MERGE INTO THE EXISTING RECORD. Do not replace it.
                    #
                    # This branch used to assign `normalized` over the whole
                    # record, carrying forward an explicit allowlist of ten
                    # fields. Everything not on that list was silently
                    # destroyed by a price change — including:
                    #
                    #   crm_push_suppressed, alert_suppressed  the stamps that
                    #       are the only reason a fabricated appraisal was
                    #       never sent to a farmer (see archive_legacy.py)
                    #   superseded, active                     the archive marks
                    #   crm_pushed_at, crm_record_id           push dedupe
                    #   contact_status, contact_history        the attribution
                    #       trail this feature exists to keep
                    #   make/model/hours/year, equipment_category
                    #
                    # So a price DROP — the strongest buying signal, and the
                    # likeliest update — un-archived a superseded listing,
                    # cleared its suppression, reset it to active, and made
                    # it eligible to alert and push all over again.
                    #
                    # The fix is structural, not another entry on the list:
                    # the record persists and only PROVIDER-OWNED fields are
                    # overwritten. A field added anywhere in this system is
                    # now preserved by default, and forgetting to list it is
                    # no longer a data-loss bug.
                    # ------------------------------------------------------
                    history = existing.get("price_history") or []
                    history.append({
                        "old_price": old_price,
                        "new_price": new_price,
                        "timestamp": datetime.now().isoformat(),
                        "changed_from": existing.get("url"),
                    })
                    existing.update(self._provider_fields(normalized))
                    existing["price_history"] = history
                    existing["absent_count"] = 0
                    self._write_listings(listings)
                    return True
                else:
                    # Same merge rule as the price-change branch above:
                    # provider fields refresh, everything of ours persists.
                    # A sold listing normally keeps the same price, so it
                    # arrives down THIS branch — refreshing is_sold here is
                    # what makes sale detection work at all.
                    refreshed = self._provider_fields(normalized)
                    # Never let a field the provider omitted this time
                    # blank out one we already have. None means "not
                    # reported", which is not "no longer true".
                    for key in ("is_sold", "condition", "brand", "currency",
                                "source_timestamp"):
                        if refreshed.get(key) is None:
                            refreshed.pop(key, None)
                    existing.update(refreshed)
                    existing["absent_count"] = 0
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

    # Fields the PROVIDER owns. A re-save overwrites exactly these and
    # nothing else. Everything absent from this set is ours — bookkeeping,
    # lifecycle, suppression, attribution — and survives every re-save.
    #
    # An allowlist is correct HERE, where a denylist would be wrong: if we
    # forget to list a provider field, the listing shows slightly stale
    # provider data until the next scan. If we forgot to list one of ours
    # under the old inverted logic, a suppression stamp was destroyed.
    # The failure modes are not comparable.
    PROVIDER_FIELDS = (
        "title", "price", "location", "description", "url", "image_url",
        "posted_time", "category", "is_sold", "condition", "brand",
        "currency", "source_timestamp", "last_seen", "seller_name",
        "equipment_category",
    )

    @classmethod
    def _provider_fields(cls, normalized: Dict) -> Dict:
        return {k: normalized[k] for k in cls.PROVIDER_FIELDS
                if k in normalized}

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

    def archive_listing(self, listing_id: str, user, reason: str) -> bool:
        """Soft-archive: excluded from dashboard/CRM, never hard-deleted.

        Matches the existing pattern in archive_legacy.py (active=False,
        alert_suppressed, crm_push_suppressed) plus who/when/why, added
        2026-08-08 for a manual per-listing archive feature. Reversible
        via unarchive_listing — nothing here is destructive.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return False
            listings[idx]["active"] = False
            listings[idx]["archived"] = True
            listings[idx]["alert_suppressed"] = True
            listings[idx]["crm_push_suppressed"] = True
            listings[idx]["archived_by"] = getattr(user, "username", str(user))
            listings[idx]["archived_at"] = datetime.now().isoformat()
            listings[idx]["archive_reason"] = reason
            self._write_listings(listings)
            return True

    def unarchive_listing(self, listing_id: str, user) -> bool:
        """Reverse archive_listing. Does not restore `active` on its own —
        the next scan will re-set it correctly if the listing still
        exists in the feed; this only clears the archive/suppression
        stamps so it's eligible again."""
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return False
            listings[idx]["archived"] = False
            listings[idx]["alert_suppressed"] = False
            listings[idx]["crm_push_suppressed"] = False
            listings[idx]["unarchived_by"] = getattr(user, "username", str(user))
            listings[idx]["unarchived_at"] = datetime.now().isoformat()
            self._write_listings(listings)
            return True

    def delete_listing(self, listing_id: str, user, reason: str) -> bool:
        """Permanently remove one listing. NOT reversible.

        Added 2026-08-08 at the operator's request, as a step up from
        archive_listing (which is reversible and keeps the record).
        Before removal, a minimal trace (id, title, url, who, when, why)
        is appended to deleted_listings_audit.json — the same principle
        as archive_legacy.py's comment that a defect's evidence should
        survive even when the bad data itself does not. The full
        listing record (price history, drafts, CRM push state) is NOT
        kept — only enough to answer 'what was this and who removed it'
        later.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return False
            listing = listings[idx]
            audit = self._read_deleted_audit()
            audit.append({
                "id": listing.get("id"),
                "title": listing.get("title"),
                "url": listing.get("url"),
                "deleted_by": getattr(user, "username", str(user)),
                "deleted_at": datetime.now().isoformat(),
                "reason": reason,
            })
            self._write_deleted_audit(audit)
            del listings[idx]
            self._write_listings(listings)
            return True

    def _read_deleted_audit(self) -> List[Dict]:
        try:
            with open(self.deleted_audit_file, "r") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def _write_deleted_audit(self, audit: List[Dict]) -> None:
        self._atomic_write(self.deleted_audit_file, audit)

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

    # ------------------------------------------------------------------
    # SUPPRESSION STAMPS — DO NOT "OPTIMISE AWAY"
    #
    # `alert_suppressed` and `crm_push_suppressed` are the only reason a
    # fabricated appraisal was never sent to a farmer.
    #
    # The old scoring model quoted an invented market value in outreach
    # drafts, under Iron Solutions' real trademark. 19 of the 431 stored
    # listings scored >= 65 under that model and every one of them
    # carried a valuation, so all 19 would have generated a draft
    # asserting an appraisal that never happened. Exactly one draft was
    # ever produced; these stamps stopped the other 18.
    #
    # They are TWO independent fields on purpose. Alerting and the CRM
    # push are decoupled so a failed push can retry without re-alerting a
    # seller, which means `alerted=True` does NOT gate the push. Collapse
    # them into one flag and a suppressed record becomes pushable again.
    #
    # Pinned by tests/test_legacy_import_suppression.py.
    # ------------------------------------------------------------------

    def mark_alerted(self, listing_id: str, score: int, draft: str,
                     draft_source: Optional[str] = None) -> None:
        """Record that we alerted a human about this listing.

        This is deliberately independent of the CRM push (see
        mark_crm_pushed). One flag must not gate the other: a failed Odoo
        push should be retried on the next scan *without* re-sending an
        alert to a seller we have already pinged.

        `draft_source` records HOW the draft was produced — "model" for a
        generated one, "template" for the labelled fallback. It is stored
        because a fallback draft makes no listing-specific claim, and a
        reader six months from now must be able to tell the two apart
        from the record rather than by inspecting the prose.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            listing_url = None
            if idx is not None:
                listings[idx]["alerted"] = True
                listings[idx]["score_at_alert"] = score
                listings[idx]["draft_at_alert"] = draft
                listings[idx]["draft_source_at_alert"] = draft_source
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
                "draft_source": draft_source,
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

    def update_parsed(self, listing_id: str, parsed: Dict) -> None:
        """Store make/model/hours/year parsed from the listing's own text.

        These are FACTS READ FROM THE SELLER'S WORDS, not estimates. This
        replaces update_valuation(), which stored an internally-invented
        market value; that model has been deleted (see scoring.py).
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return
            listings[idx]["make"] = (parsed or {}).get("make")
            listings[idx]["model"] = (parsed or {}).get("model")
            listings[idx]["hours"] = (parsed or {}).get("hours")
            listings[idx]["year"] = (parsed or {}).get("year")
            self._write_listings(listings)

    def update_equipment_category(self, listing_id: str, category: str) -> None:
        """Backfill/refresh equipment_category on an already-stored listing.

        Added alongside the fix that stopped `save_listing()` from
        silently dropping this field (it was computed every scan by
        `equipment_category.tag_listing()` but never made it into
        `normalized`/`PROVIDER_FIELDS`, so it was never persisted).

        This is the --dry-run backfill path: it re-derives the category
        from title/description already on disk, no network call, so
        existing listings saved before the fix get tagged without a
        re-scrape.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return
            listings[idx]["equipment_category"] = category
            self._write_listings(listings)

    def update_ironvalue(self, listing_id: str, result: Optional[Dict]) -> None:
        """Store IronValue's real API response, or the fact that it had
        no match / wasn't available. Added 2026-08-08.

        Originally display-only. Reversed the same day: score_breakdown()
        in scoring.py now reads listing["ironvalue"] as its preferred
        value signal (deal_component()), an explicit business decision —
        see scoring.py's module header and compute_score()'s docstring
        for the full reasoning and the historical evidence it overrides.

        `result` is IronValueClient.get_valuation()'s raw return value —
        a real ValuationResponse dict, or None. None is stored as None,
        not omitted or replaced — a listing IronValue has no comp data
        for is a real, distinct state from one never checked, and
        scoring falls back to the premium-only model for it.
        """
        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                return
            listings[idx]["ironvalue"] = result
            listings[idx]["ironvalue_checked_at"] = datetime.now().isoformat()
            self._write_listings(listings)

    # ------------------------------------------------------------------
    # CONTACT ATTRIBUTION — who acted on this lead, and when.
    #
    # Distinct from `origin`/`written_at`, which record what CODE wrote a
    # record. This records what PERSON acted on it. See contact_status.py.
    # ------------------------------------------------------------------

    def record_contact_transition(self, listing_id: str, to_state: str, user,
                                  source: str, note: str = None) -> Dict:
        """Move a lead to `to_state`, attributed to `user`.

        The whole read-validate-write cycle happens INSIDE the lock. Two
        people pressing "mark contacted" on the same lead at the same
        moment is the expected case, not an edge case, and validating
        against a listing read before the lock would let both succeed —
        producing two CONTACTED entries and an attribution trail that
        names two different people as first contact.

        Returns the history entry that was appended. Raises
        contact_status.InvalidTransition if the move is not allowed,
        naming who got there first.
        """
        import contact_status

        with self._lock():
            listings = self._read_listings()
            idx = self._find_index(listings, listing_id)
            if idx is None:
                raise contact_status.InvalidTransition(
                    f"No listing {listing_id!r} in the store.")
            listing = listings[idx]
            result = contact_status.apply_transition(
                listing, to_state, user, source, note)
            listing["contact_status"] = result["contact_status"]
            listing["contact_history"] = result["contact_history"]
            self._write_listings(listings)
            return result["entry"]

    def contact_state(self, listing_id: str) -> str:
        import contact_status

        return contact_status.current_state(self.get_listing(listing_id) or {})

    def is_actioned(self, listing_id: str) -> bool:
        """True once anyone has moved this lead off NEW.

        Consulted by every outreach path so a contacted listing cannot
        resurface for anybody — see contact_status.is_actioned.
        """
        import contact_status

        return contact_status.is_actioned(self.get_listing(listing_id) or {})

    def get_workable_listings(self) -> List[Dict]:
        """Active listings nobody has acted on yet.

        The list the team works from. A lead leaves it permanently the
        moment anyone marks it, and there is no transition back to NEW
        that could return it.
        """
        import contact_status

        return [l for l in self.get_all_listings(active_only=True)
                if not contact_status.is_actioned(l)]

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