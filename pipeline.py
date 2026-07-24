"""
Shared fetch->store->valuate->score pipeline.

Both main.py (CLI --scan) and dashboard.py (background refresh /
/data/refresh) call `process_listing` so they write the exact same schema
to data/listings.json instead of two different writers stepping on each
other (the original bug: the dashboard had its own separate normalizer
that wrote unscored records over whatever main.py had produced).
"""
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from store import Store
from scoring import compute_score
from parsing import parse_tractor_data
from ironvalue_client import IronValueClient
from telegram_client import TelegramClient
from exceptions import ScanAborted
from config import (build_search_filters, in_price_band, matches_category,
                    SCORE_THRESHOLD, STALE_AFTER_DAYS, ENABLE_STALE_AGING)


def process_listing(raw: Dict, store: Store, valuer: IronValueClient, telegram: Optional[TelegramClient] = None) -> Optional[Tuple[Dict, bool]]:
    """
    Save one raw listing to the store, and if it's new or its price
    changed, valuate + score it.

    Returns (listing, is_new_or_changed), or None if the raw record has
    no 'id'.
    """
    listing_id = raw.get("id")
    if not listing_id:
        return None

    is_new_or_changed = store.save_listing(raw)
    listing = store.get_listing(listing_id)
    if not listing:
        return None

    # Authoritative delisting signal, read directly rather than inferred
    # from absence. Only an explicit True counts: None means Bright Data
    # did not report the field, which is not evidence of a sale.
    if listing.get("is_sold") is True:
        store.mark_inactive(listing_id)
        print(f"   🏷️  Listing {listing_id} reported sold — marked inactive.")
        return store.get_listing(listing_id), False

    if is_new_or_changed:
        text = listing.get("title", "") + " " + listing.get("description", "")
        parsed = parse_tractor_data(text)
        make, model, hours, year = (
            parsed.get("make"),
            parsed.get("model"),
            parsed.get("hours"),
            parsed.get("year"),
        )

        if make:
            # `model` isn't used in IronValueClient's valuation math today
            # (it's only carried through for display), so a make alone is
            # enough for a real, brand/age/hours-based estimate — no need
            # to wait on the fragile model regex too.
            valuation = valuer.valuate(make, model or "Unknown", hours or 0, year)
        else:
            # No brand could be detected at all — be honest about it
            # instead of fabricating a number. compute_score() treats a
            # missing valuation as a neutral, lower-confidence signal
            # rather than a fake "20% under market" deal.
            valuation = None
        store.update_valuation(listing_id, valuation)

        score, reasons = compute_score(listing, valuation)
        store.update_score(listing_id, score, reasons)

        listing = store.get_listing(listing_id)  # re-fetch with updated fields

        if (
            telegram is not None
            and score >= SCORE_THRESHOLD
            and not store.is_telegram_alerted(listing_id)
        ):
            if telegram.send_listing_alert(listing, score):
                store.mark_telegram_alerted(listing_id)

    return listing, is_new_or_changed


def record_absences(store: Store, raw_listings) -> int:
    """Increment absent_count for known-active listings not in this fetch.

    `raw_listings` MUST be the PRE-filter fetch. If the post-filter list
    were used, a listing repriced out of the $5k-$70k band or retagged
    into an excluded category would look identical to a delisting — it is
    right there in the fetch, just not in the filtered subset.

    This ONLY increments a counter. It never deactivates: see
    config.STALE_AFTER_DAYS for why absence is not evidence of a sale.
    Returns the number of listings whose count was incremented.
    """
    seen_ids = {r.get("id") for r in raw_listings if r.get("id")}
    absent = 0
    for listing in store.get_all_listings(active_only=True):
        if listing.get("id") not in seen_ids:
            store.increment_absent(listing["id"])
            absent += 1
    return absent


def age_out_stale(store: Store, stale_after_days: int = None) -> int:
    """Deactivate listings not seen for `stale_after_days`.

    Time-based rather than miss-based: a listing that genuinely vanished
    ages out on a predictable schedule, while one merely missing from a
    few sampled batches keeps its clock reset by any single sighting.
    That degrades gracefully under a noisy fetch in a way that counting
    consecutive misses does not.

    Gated on config.ENABLE_STALE_AGING — a no-op while geo-targeting is
    wrong. Returns the number deactivated.
    """
    if not ENABLE_STALE_AGING:
        return 0
    days = stale_after_days if stale_after_days is not None else STALE_AFTER_DAYS
    cutoff = datetime.now() - timedelta(days=days)
    deactivated = 0
    for listing in store.get_all_listings(active_only=True):
        last_seen = listing.get("last_seen")
        if not last_seen:
            continue
        try:
            seen_at = datetime.fromisoformat(last_seen)
        except (ValueError, TypeError):
            continue  # unparseable timestamp is not evidence of anything
        if seen_at < cutoff:
            store.mark_inactive(listing["id"])
            deactivated += 1
    return deactivated


def run_fetch_and_score(
    provider,
    store: Store,
    valuer: IronValueClient,
    keyword: str,
    limit: int,
    telegram: Optional[TelegramClient] = None,
    stop_check: Optional[callable] = None,
) -> int:
    """Fetch listings from `provider`, filter by configured price band and
    category, and run each through process_listing.

    `stop_check`, if given, is called before each listing is processed;
    if it returns True the loop stops immediately (used by the dashboard
    so hitting Pause interrupts a fetch already in progress, instead of
    only preventing the next scheduled refresh from starting).

    Returns the number of raw records actually processed (may be less
    than the number kept after filtering, if stopped early).

    Raises ScanAborted if the pause/stop fires during the (potentially
    multi-minute) Bright Data poll, so the caller can distinguish a clean
    pause from a real failure.
    """
    raw_listings = provider.fetch_listings(
        keyword, limit=limit, extra_input=build_search_filters(), stop_check=stop_check
    )
    filtered_listings = [
        raw for raw in raw_listings
        if in_price_band(raw.get("price")) and matches_category(raw.get("category"))
    ]
    # Absence accounting uses the PRE-filter fetch (see record_absences).
    record_absences(store, raw_listings)
    age_out_stale(store)

    processed = 0
    for raw in filtered_listings:
        if stop_check is not None and stop_check():
            break
        try:
            process_listing(raw, store, valuer, telegram)
        except ScanAborted:
            raise
        except Exception as e:
            # One bad record (valuation/store/telegram hiccup) must not kill
            # the whole scan — log, skip it, keep going.
            print(f"   ⚠️ Skipping listing {raw.get('id')} after error: {e}")
            continue
        processed += 1
    return processed
