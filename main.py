import argparse
import json
import sys
import time
from odoo_client import OdooClient
from datetime import datetime
from typing import Dict, List, Optional

from listing_provider import ListingProvider
from store import Store
from scoring import compute_score, has_recent_price_drop
from parsing import parse_tractor_data
from ironvalue_client import IronValueClient
from telegram_client import TelegramClient
from pipeline import process_listing, record_absences, age_out_stale
from config import SEARCH_KEYWORD, MAX_LISTINGS, SEARCH_CITY, MIN_PRICE, MAX_PRICE, SCORE_THRESHOLD, STALE_AFTER_DAYS, build_search_filters, in_price_band, matches_category

# ============================================================
# MOCK SERVICES — replace these with real API calls later
# ============================================================

class MockOpenAI:
    """Mock OpenAI client — generates a draft based on listing details."""
    def generate_draft(self, listing: Dict, score: int, reasons: List[str], valuation: Dict) -> str:
        title = listing.get("title", "tractor")
        price = listing.get("price", 0)
        has_valuation = bool(valuation and valuation.get("value"))
        iron_value = valuation.get("value") if has_valuation else None

        import random
        if has_valuation:
            templates = [
                f"Hi! I saw your {title} listed for ${price:,.0f}. IronValue estimates it at ${iron_value:,.0f} — that's a great deal. We handle the listing and calls, you pay only when it sells. Let's talk!",
                f"Interested in your {title}. Current asking ${price:,.0f} vs market ${iron_value:,.0f}. We consign tractors at 5% — we handle everything, you get the check. Want to discuss?",
                f"Your {title} caught my eye. At ${price:,.0f}, it's well below the ${iron_value:,.0f} valuation. We specialize in selling tractors fast. No upfront cost — only 5% when it sells. Ready to chat?"
            ]
        else:
            # No reliable valuation for this one (brand couldn't be
            # detected) — don't quote a made-up market value.
            templates = [
                f"Hi! I saw your {title} listed for ${price:,.0f}. We specialize in selling tractors fast — we handle the listing and calls, you pay only when it sells. Let's talk!",
                f"Interested in your {title} at ${price:,.0f}. We consign tractors at 5% — we handle everything, you get the check. Want to discuss?",
            ]
        draft = random.choice(templates)

        # Only claim a price drop when the listing's price ACTUALLY dropped.
        # This used to test `any("drop" in r.lower() for r in reasons)`,
        # which matched the routine reason string "No price history for
        # age/drop analysis" — so listings with no price history at all
        # were told "I noticed the price recently dropped". That is a
        # false claim in a message to a real seller. Never infer a factual
        # claim about a listing from the prose of a score reason.
        if has_recent_price_drop(listing):
            draft += " I noticed the price recently dropped — that usually means you're motivated to sell, and I can help."

        return draft

def print_alert(listing: Dict, score: int, reasons: List[str], draft: str, valuation: Dict) -> None:
    """Console summary of an alert. The real Telegram notification is sent
    inside pipeline.process_listing via TelegramClient — this is just the
    CLI's human-readable log of the qualified lead + generated draft."""
    print("\n" + "="*60)
    print(f"🚨 ALERT! Score: {score}/100")
    print("="*60)
    print(f"📌 Title: {listing.get('title')}")
    print(f"💰 Asking: ${listing.get('price', 0):,.0f}")
    if valuation and valuation.get("value"):
        print(f"📊 IronValue: ${valuation['value']:,.0f}")
        print(f"💵 Est. Commission (5%): ${valuation['value'] * 0.05:,.0f}")
    print(f"📝 Reasons: {'; '.join(reasons)}")
    print(f"🔗 URL: {listing.get('url')}")
    print("\n📨 DRAFT MESSAGE:")
    print("-"*40)
    print(draft)
    print("-"*40)
    print("="*60 + "\n")

# ============================================================
# MAIN SCANNER
# ============================================================

def run_scan():
    """Full scan: fetch → store → valuate → score → alert."""
    print("🔄 Starting full scan...", datetime.now().isoformat())
    odoo = OdooClient()
    # Initialize components
    provider = ListingProvider()
    store = Store()
    valuer = IronValueClient()
    drafter = MockOpenAI()
    telegram = TelegramClient()
    if not telegram.is_configured:
        print("   ⚠️ TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set in .env — Telegram alerts will be skipped.")

    # Configuration (from PRD)

    # 1. Fetch listings
    print(f"📥 Fetching up to {MAX_LISTINGS} listings in {SEARCH_CITY} (price band applied after fetch: ${MIN_PRICE:,.0f}-${MAX_PRICE:,.0f})...")
    try:
        raw_listings = provider.fetch_listings(SEARCH_KEYWORD, limit=MAX_LISTINGS, extra_input=build_search_filters())
    except Exception as e:
        # A fetch failure (network, rate-limit, bad response) aborts this
        # scan cleanly instead of crashing with a traceback. Next scheduled
        # run will retry.
        print(f"❌ Bright Data fetch failed — aborting this scan: {e}")
        return
    print(f"✅ Fetched {len(raw_listings)} listings.")
    record_count = len(raw_listings)
    print(f"📊 BRIGHT DATA RECORDS: {record_count} listings fetched (${record_count * 0.0025:.2f} estimated cost)")

    # Absence accounting must use the PRE-filter fetch: a listing repriced
    # out of the band or retagged into an excluded category is still
    # present, and must never read as a delisting. Runs before the list is
    # narrowed below. This only increments a staleness counter — it does
    # not deactivate anything (see config.STALE_AFTER_DAYS).
    absent = record_absences(store, raw_listings)
    aged = age_out_stale(store)
    print(f"   🕒 {absent} known listings absent from this fetch (staleness only, not deactivated).")
    if aged:
        print(f"   📉 {aged} listings aged out after {STALE_AFTER_DAYS} days unseen.")

    raw_listings = [
        raw for raw in raw_listings
        if in_price_band(raw.get("price")) and matches_category(raw.get("category"))
    ]
    print(f"🧹 {len(raw_listings)} listings remain after price band (${MIN_PRICE:,.0f}-${MAX_PRICE:,.0f}) and category filtering.")
    
    # 2. Process each listing
    new_alert_count = 0
    for raw in raw_listings:
      try:
        result = process_listing(raw, store, valuer, telegram)
        if result is None:
            print("⚠️ Skipping listing with no ID")
            continue

        listing, is_new_or_changed = result
        listing_id = listing["id"]
        if not is_new_or_changed:
            print(f"⏭️  Listing {listing_id} unchanged, skipping further processing.")
            continue

        print(f"📋 Processing: {listing.get('title')} (ID: {listing_id})")
        valuation = listing.get("valuation")
        score = listing.get("score")
        reasons = listing.get("score_reasons", [])
        print(f"   ✅ Score: {score}/100")
        
        # 6. Check if alert is needed
        if score >= SCORE_THRESHOLD:
            draft = listing.get("draft_at_alert")

            if not store.is_alerted(listing_id):

                print("   🔔 Threshold met! Generating draft...")
                # 7. Generate draft
                draft = drafter.generate_draft(listing, score, reasons, valuation)
                # 8. Console log (the real Telegram alert already fired in
                # process_listing)
                print_alert(listing, score, reasons, draft, valuation)
                # 9. Record alert
                store.mark_alerted(listing_id, score, draft)
                new_alert_count += 1
            else:
                # Check if this is a price drop follow‑up
                if has_recent_price_drop(listing) and not store.is_followup_alerted(listing_id):
                    print("   📉 Price drop detected — sending follow‑up alert!")
                    draft = f"FOLLOW‑UP: Price dropped! {drafter.generate_draft(listing, score, reasons, valuation)}"
                    print_alert(listing, score, reasons, draft, valuation)
                    store.mark_followup_alerted(listing_id)
                else:
                    print("   ⏳ Already alerted — skipping.")

            # 10. CRM push — deliberately NOT gated on the alert flag.
            # alerted_at and crm_pushed_at track two different things, so
            # a push that failed on an earlier scan retries here without
            # re-alerting a seller we have already contacted. Only a real
            # Odoo record id (not the JSON-export fallback) sets the flag.
            # Legacy imported records are stamped crm_push_suppressed so
            # they cannot retroactively create CRM opportunities. The
            # alerted flag alone would not stop this: alerting and the CRM
            # push are deliberately independent, so suppression needs its
            # own stamp.
            if listing.get("crm_push_suppressed"):
                print(f"   🚫 CRM push suppressed ({listing['crm_push_suppressed']}).")
            elif not store.is_crm_pushed(listing_id):
                if draft is None:
                    draft = drafter.generate_draft(listing, score, reasons, valuation)
                crm_record_id = odoo.push_lead(
                    listing, score, draft, outreach_status="contacted"
                )
                if crm_record_id:
                    store.mark_crm_pushed(listing_id, crm_record_id)
        else:
            print(f"   ⏸️ Score {score} below threshold {SCORE_THRESHOLD} — no alert.")
      except Exception as e:
        # Never let one bad record abort the whole scan.
        print(f"   ⚠️ Skipping listing {raw.get('id')} after error: {e}")
        continue

    print(f"\n✅ Scan complete. {new_alert_count} new alerts sent.")
    print(f"📁 Data stored in ./data/")

def inspect_mode():
    """FR-3: Fetch one record and pretty‑print it."""
    print("🔍 INSPECT MODE: Fetching one live listing from provider...")
    provider = ListingProvider()
    listings = provider.fetch_listings(SEARCH_KEYWORD, limit=1, extra_input=build_search_filters())
    if listings:
        print(json.dumps(listings[0], indent=2))
        print("✅ Inspect finished.")
    else:
        print("❌ No listings returned.")

def dry_run_mode():
    """Rescore existing store without network calls. Also re-derives each
    listing's valuation from its already-stored title/description using
    the current parser + IronValueClient, so previously-fabricated
    (price*1.2) or missing valuations get backfilled with honest,
    brand/age/hours-based numbers wherever a brand can now be parsed —
    no re-fetch or API calls needed, since the listing text is already
    on disk."""
    print("🧪 DRY RUN: Re-valuing and rescoring all existing listings...")
    store = Store()
    valuer = IronValueClient()
    listings = store.get_all_listings(active_only=True)
    print(f"📋 Found {len(listings)} active listings.")

    backfilled = 0
    for listing in listings:
        listing_id = listing.get("id")
        text = (listing.get("title") or "") + " " + (listing.get("description") or "")
        parsed = parse_tractor_data(text)
        make, model, hours, year = parsed.get("make"), parsed.get("model"), parsed.get("hours"), parsed.get("year")

        if make:
            valuation = valuer.valuate(make, model or "Unknown", hours or 0, year)
            backfilled += 1
        else:
            valuation = None  # honest: no brand detected, don't fabricate a number

        store.update_valuation(listing_id, valuation)
        score, reasons = compute_score(listing, valuation)
        store.update_score(listing_id, score, reasons)
        print(f"   {listing.get('title')[:30]}... → {score}/100")
    print(f"✅ Dry run complete. {backfilled}/{len(listings)} listings got a real brand-based valuation.")

def clean_dataset_mode():
    """Remove already-stored listings that fall outside the configured
    price band (config.MIN_PRICE/MAX_PRICE) or are in an excluded
    (e.g. toy) category. This cleans up data collected before those
    filters existed — new scans are filtered automatically."""
    store = Store()
    before = len(store.get_all_listings(active_only=False))
    removed = store.remove_where(
        lambda l: not in_price_band(l.get("price")) or not matches_category(l.get("category"))
    )
    after = before - removed
    print(f"🧹 Removed {removed} listings outside the ${MIN_PRICE:,.0f}-${MAX_PRICE:,.0f} price band or excluded categories.")
    print(f"📊 {after} listings remain (was {before}).")

def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--dashboard", action="store_true", help="Launch the FastAPI dashboard server")

    parser.add_argument("--inspect", action="store_true", help="Fetch one record and exit")
    parser.add_argument("--dry-run", action="store_true", help="Rescore existing store without network")
    parser.add_argument("--clean", action="store_true", help="Remove stored listings outside the price band/category filters")
    parser.add_argument("--scan", action="store_true", help="Run a full scan (default if no flags)")
    args = parser.parse_args()
    if args.dashboard:
        from dashboard import start_server
        start_server()
        return
    if args.inspect:
        inspect_mode()
    elif args.dry_run:
        dry_run_mode()
    elif args.clean:
        clean_dataset_mode()
    elif args.scan:
        run_scan()
    else:
        # Default with no flags: a normal `python main.py` run (dev/testing)
        # still runs a one-off scan, same as before. But a double-clicked
        # .exe can't be given flags at all, and someone double-clicking an
        # app icon expects the app to open — so the frozen build defaults
        # to the dashboard instead.
        if getattr(sys, "frozen", False):
            from dashboard import start_server
            start_server()
        else:
            run_scan()

if __name__ == "__main__":
    main()
    