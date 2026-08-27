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

import image_cache
import ironvalue_client
from store import Store
from crm_routing import handle_qualified_listing
from scoring import compute_score
from parsing import parse_tractor_data
from telegram_client import TelegramClient
from exceptions import ScanAborted
from config import (price_within, matches_category, active_score_threshold,
                    SCORE_THRESHOLD, STALE_AFTER_DAYS, ENABLE_STALE_AGING)
from in_market import filter_to_market
from equipment_category import tag_listing, is_enabled, summarize as summarize_categories
from parsing import parse_tractor_data as _parse_for_year
from search_config import load_config
from contact_status import (is_actioned, current_state as current_contact_state,
                            contacted_entry)


def _valuation_outcome(valuer, listing) -> Dict:
    """Ask a valuer for its result AND the reason for it.

    `valuer` is duck-typed here — the real IronValueClient, and a good
    number of test doubles that predate get_valuation_outcome and
    implement only get_valuation. Falling back keeps every one of those
    working rather than requiring each to grow a second method, and a
    double that returns a bare response still yields a correct status.
    """
    if hasattr(valuer, "get_valuation_outcome"):
        return valuer.get_valuation_outcome(listing)
    response = valuer.get_valuation(listing)
    return {"response": response,
            "status": (ironvalue_client.OK if response
                       else ironvalue_client.NO_COMPARABLES),
            "detail": None}


def _who_actioned(listing) -> str:
    """Name the person who took this lead out of play, for the log.

    An operator seeing 'suppressed' in scan output needs to know who and
    when, or they will assume it is a bug and go looking for one.
    """
    entry = contacted_entry(listing) or (listing.get("contact_history") or [None])[-1]
    if not entry:
        return "an unrecorded actor"
    return (f"{entry.get('display_name') or entry.get('username')} "
            f"at {entry.get('at')} via {entry.get('source')}")



def process_listing(
    raw: Dict,
    store: Store,
    valuer=None,
    telegram: Optional[TelegramClient] = None,
    odoo=None,
    drafter=None,
    on_alert=None,
    config=None,
) -> Optional[Tuple[Dict, bool]]:
    """
    Save one raw listing to the store, and if it's new or its price
    changed, valuate + score it.

    `odoo` and `drafter`, when supplied, route a listing that clears
    SCORE_THRESHOLD through crm_routing.handle_qualified_listing — the
    same function main.py's CLI scan uses. They default to None so the
    many existing callers that only exercise scoring/lifecycle keep
    working unchanged, but every real scan entry point passes them.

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
        # Facts parsed from the seller's own text. No estimated market
        # value is computed or stored: the model that produced one was a
        # hand-typed table presented under a third party's trademark, and
        # it has been deleted rather than renamed. See scoring.py.
        text = listing.get("title", "") + " " + listing.get("description", "")
        parsed = parse_tractor_data(text)
        store.update_parsed(listing_id, parsed)

        # Real IronValue valuation. As of 2026-08-08 this IS an input to
        # compute_score below (deal_component in scoring.py) — an
        # explicit business decision overriding this module's original
        # value model. See store.update_ironvalue and scoring.py for the
        # full reasoning. `valuer` was an accepted-but-unused parameter
        # until 2026-08-08; this is its first real use.
        if valuer is not None:
            listing = store.get_listing(listing_id)  # has make/model/year now
            outcome = _valuation_outcome(valuer, listing)
            store.update_ironvalue(listing_id, outcome["response"],
                                   status=outcome["status"])

        # Copy the photos NOW, while the signed source URLs are still
        # valid. Bright Data hands back fbcdn URLs that expire in about
        # four days; every stored listing checked on 2026-08-20 had an
        # expired one. Copying at scan time is the only moment the bytes
        # are reachable. See image_cache.py.
        listing = store.get_listing(listing_id)
        image_result = image_cache.prefetch_listing(listing)
        store.update_images(listing_id, image_result["cached_images"],
                            image_result["image_status"])

        score, reasons = compute_score(
            listing,
            price_min=getattr(config, "price_min", None),
            price_max=getattr(config, "price_max", None),
        )
        store.update_score(listing_id, score, reasons)

        listing = store.get_listing(listing_id)  # re-fetch with updated fields

        # SUPPRESSION GATE. A lead anyone has already acted on never
        # re-enters the outreach path — not for the person who marked it,
        # not for anyone else. Checked here, above BOTH the Telegram alert
        # and the CRM routing, so there is one gate rather than one per
        # downstream action. See contact_status.is_actioned.
        #
        # This is deliberately separate from the alerted/pushed flags:
        # those track what the SYSTEM has done, and reset semantics
        # differ. This tracks what a PERSON has done, and never resets.
        # ONE threshold, read live so an admin's change takes effect on
        # the next scan rather than at the next restart.
        threshold = active_score_threshold()
        if score >= threshold and is_actioned(listing):
            print(f"   🔒 Listing {listing_id} is "
                  f"{current_contact_state(listing)} — already worked by "
                  f"{_who_actioned(listing)}. Not re-alerting or re-routing.")
        elif score >= threshold:
            if (
                telegram is not None
                and not store.is_telegram_alerted(listing_id)
            ):
                if telegram.send_listing_alert(listing, score):
                    store.mark_telegram_alerted(listing_id)

            # CRM push is deliberately NOT automatic here. A scan still
            # drafts and alerts (so a reviewer can see what would be
            # sent), but never pushes to Odoo on its own — `odoo=None`
            # regardless of what the caller passed in. Sending to the
            # CRM is a manual, human decision made from the dashboard
            # (see dashboard.py's push_crm endpoint), on ANY listing the
            # operator picks, not gated by score. This was changed from
            # automatic score-gated pushing on 2026-08-08.
            if drafter is not None:
                handle_qualified_listing(
                    listing, score, reasons,
                    store, odoo, drafter, on_alert=on_alert,
                    entry_point="pipeline.process_listing",
                )
                listing = store.get_listing(listing_id)
    else:
        # BACKFILL. Everything above hangs off is_new_or_changed, which
        # is only true for a brand-new listing or a price change. A
        # listing that was stored before valuations/photo-copying
        # existed is neither, so it would never be valued and never have
        # its photos copied — it would sit blank forever while the scan
        # reported success. That is exactly the state the delivered
        # store was found in: 431 listings, 0 with a valuation, 0 with a
        # cached photo.
        #
        # Deliberately narrow: each backfill runs only if that listing
        # has never had the thing done at all, so a re-seen listing
        # costs no extra API calls once it is filled in.
        text = listing.get("title", "") + " " + listing.get("description", "")
        if not listing.get("make") and not listing.get("model"):
            store.update_parsed(listing_id, parse_tractor_data(text))
            listing = store.get_listing(listing_id)

        if valuer is not None and not listing.get("ironvalue_checked_at"):
            outcome = _valuation_outcome(valuer, listing)
            store.update_ironvalue(listing_id, outcome["response"],
                                   status=outcome["status"])

        if not listing.get("cached_images"):
            image_result = image_cache.prefetch_listing(listing)
            store.update_images(listing_id, image_result["cached_images"],
                                image_result["image_status"])

        listing = store.get_listing(listing_id)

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


def matches_keywords(listing: Dict, keywords, excluded_keywords) -> bool:
    """Apply the EXCLUSION list only. `keywords` is intentionally unused.

    `keywords` drives provider-side discovery — every record in the batch
    was already found by searching for one of them. Re-applying them
    locally as a requirement discards genuine leads, because real tractor
    listings are titled by make and model rather than the word "tractor".

    Measured against snapshot sd_ms5crxb4u76uz4c0v (2026-07-28): requiring
    "tractor" in the text dropped 13 of 19 in-market listings, including
    every single one that cleared the price band — among them
    "2012 John Deere 4940" at $50,000, "Case IH Magnum 340", and
    "2014 Massey Ferguson 1840". Yield was zero.

    Exclusions ARE enforced here, because the provider has no exclusion
    mechanism at all — that is the half of the keyword rules it genuinely
    cannot do. See tests/test_content_filters.py.

    The `keywords` parameter is kept in the signature so the call site
    reads honestly about what is configured, and so a future change that
    needs it does not have to re-thread it.
    """
    text = ((listing.get("title") or "") + " " + (listing.get("description") or "")).lower()
    for bad in excluded_keywords or []:
        if bad.lower() in text:
            return False
    return True


def within_year_range(listing: Dict, year_min, year_max) -> bool:
    """True when the listing's parsed year falls in the configured range.

    A listing whose year cannot be parsed is KEPT — unlike an unparseable
    location, which is rejected. The difference is deliberate: an
    unparseable location could hide out-of-state inventory, which is the
    defect being fixed, whereas an unparseable year is common in real
    listings and dropping those would discard genuine leads. Both bounds
    None means no year constraint at all.
    """
    if year_min is None and year_max is None:
        return True
    text = (listing.get("title") or "") + " " + (listing.get("description") or "")
    year = _parse_for_year(text).get("year")
    if year is None:
        return True
    if year_min is not None and year < year_min:
        return False
    if year_max is not None and year > year_max:
        return False
    return True


def fetch_for_config(provider, config, stop_check=None) -> Tuple[list, Dict]:
    """Run every (keyword, city) input record and return raw listings.

    One provider call per input record: the API takes exactly one keyword
    per record and requires a city on each, so N keywords x M cities is
    N*M calls. Verified 2026-07-28 — see search_config.input_records().
    """
    seen_ids = set()
    raw_listings = []
    calls = 0
    for record in config.input_records():
        if stop_check is not None and stop_check():
            break
        calls += 1
        batch = provider.fetch_listings(
            record["keyword"],
            limit=config.limit_per_input,
            extra_input={"city": record["city"]},
            stop_check=stop_check,
        )
        for item in batch:
            item_id = item.get("id")
            if item_id and item_id in seen_ids:
                continue  # same listing surfaced by two seeds
            if item_id:
                seen_ids.add(item_id)
            raw_listings.append(item)
    return raw_listings, {"provider_calls": calls}


def run_fetch_and_score(
    provider,
    store: Store,
    valuer=None,
    keyword: str = None,
    limit: int = None,
    telegram: Optional[TelegramClient] = None,
    stop_check: Optional[callable] = None,
    odoo=None,
    drafter=None,
    config=None,
    record_verdicts: bool = False,
    on_alert=None,
) -> Dict:
    """Fetch per the active search config, enforce in-market, then score.

    `keyword` and `limit` are accepted for signature compatibility and
    IGNORED — targeting comes from the config record, never from a
    caller-supplied default. That is the point: no hardcoded search value
    may survive anywhere in the scrape path.

    Raises InvalidSearchConfigError if there is no valid config. The run
    aborts rather than falling back to anything.

    Returns a dict of run stats including the four yield counts.
    """
    if config is None:
        config = load_config()

    raw_listings, fetch_stats = fetch_for_config(provider, config, stop_check=stop_check)

    # GEOGRAPHIC ENFORCEMENT. The provider's city seed is a bias, not a
    # filter (10/18 in-market at best), so this is what actually keeps
    # out-of-state inventory out. See in_market.py.
    market = filter_to_market(
        raw_listings, config.allowed_states, record_verdicts=record_verdicts
    )

    # Tag EVERY in-market listing with a detected equipment category,
    # whether or not enforcement is on. Tagging is always visible; the
    # client should be able to see what the system found before deciding
    # what to exclude. See equipment_category.py.
    for raw in market.kept:
        tag_listing(raw)
    category_counts = summarize_categories(market.kept)

    rejected_by_category = 0
    filtered_listings = []
    for raw in market.kept:
        if not is_enabled(raw["equipment_category"], config.equipment_categories,
                          config.require_known_category):
            rejected_by_category += 1
            continue
        if (price_within(raw.get("price"), config.price_min, config.price_max)
                and matches_category(raw.get("category"))
                and matches_keywords(raw, config.keywords, config.excluded_keywords)
                and within_year_range(raw, config.year_min, config.year_max)):
            filtered_listings.append(raw)

    # Absence accounting uses the IN-MARKET pre-content-filter set. Using
    # the raw fetch would mark every known in-market listing absent on any
    # scan whose seeds happened to surface mostly out-of-market records.
    record_absences(store, market.kept)
    age_out_stale(store)

    processed = 0
    for raw in filtered_listings:
        if stop_check is not None and stop_check():
            break
        try:
            process_listing(
                raw, store, valuer, telegram,
                odoo=odoo, drafter=drafter, on_alert=on_alert, config=config,
            )
        except ScanAborted:
            raise
        except Exception as e:
            # One bad record (valuation/store/telegram hiccup) must not kill
            # the whole scan — log, skip it, keep going.
            print(f"   ⚠️ Skipping listing {raw.get('id')} after error: {e}")
            continue
        processed += 1

    stats = market.counts()
    stats.update({
        "provider_calls": fetch_stats["provider_calls"],
        "kept_after_content_filters": len(filtered_listings),
        "processed": processed,
        "equipment_categories": category_counts,
        "rejected_by_category": rejected_by_category,
        "category_enforcement": config.require_known_category,
        "verdicts": market.verdicts if record_verdicts else [],
    })
    print(f"   📍 {market.summary_line()}")
    return stats