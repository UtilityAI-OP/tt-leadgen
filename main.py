import argparse
import json
import sys
import time
from odoo_client import OdooClient, OdooStageError
from datetime import datetime
from typing import Dict, List, Optional

from listing_provider import ListingProvider
from store import Store
from scoring import compute_score, has_recent_price_drop
from parsing import parse_tractor_data
from telegram_client import TelegramClient
from ironvalue_client import IronValueClient
from pipeline import (process_listing, record_absences, age_out_stale,
                      run_fetch_and_score)
from crm_routing import handle_qualified_listing
# Re-exported so `main.Drafter` keeps working for existing callers.
# This replaced MockOpenAI, a stub that made no model call at all.
from drafting import Drafter
from config import (SCORE_THRESHOLD, STALE_AFTER_DAYS,
                    price_within, matches_category)
from search_config import load_config, InvalidSearchConfigError
from equipment_category import tag_listing
from premium import buyers_premium, cap_reached, describe
from run_stats import record_run_stats
import credentials
from credentials import MissingCredentialsError

def print_alert(listing: Dict, score: int, reasons: List[str], draft: str) -> None:
    """Console summary of an alert. The real Telegram notification is sent
    inside pipeline.process_listing via TelegramClient — this is just the
    CLI's human-readable log of the qualified lead + generated draft."""
    print("\n" + "="*60)
    print(f"🚨 ALERT! Score: {score}/100")
    print("="*60)
    print(f"📌 Title: {listing.get('title')}")
    print(f"💰 Asking: ${listing.get('price', 0):,.0f}")
    # Premium on the SELLER'S asking price, capped. Previously an
    # uncapped 5% of an internally-invented market value — wrong basis and
    # wrong arithmetic. See premium.py.
    prem = buyers_premium(listing.get("price"))
    if prem is not None:
        capped = " (at cap)" if cap_reached(listing.get("price")) else ""
        print(f"💵 Est. buyer's premium [{describe()}]: ${prem:,.0f}{capped}")
    else:
        print("💵 Est. buyer's premium: unknown (no asking price)")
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

def run_scan(record_verdicts: bool = False):
    """Full scan: fetch → in-market filter → store → valuate → score → alert.

    Targeting comes entirely from the persisted search config. There are
    no hardcoded search values left in this path, and no fallback: an
    absent or invalid config aborts the run with a logged error rather
    than scanning something arbitrary.
    """
    print("🔄 Starting full scan...", datetime.now().isoformat())

    # CREDENTIAL GATE, FIRST. Before the search config, before any client
    # is constructed, and before a single billable request. A scan that
    # discovers halfway through that the CRM was never configured has
    # already spent the money and already produced a partial result.
    # Raises MissingCredentialsError naming every offending key.
    credentials.enforce("CLI scan")

    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        print(f"❌ Search configuration invalid — aborting scan: {e}")
        return None

    if not config.enabled:
        print("⏸️  Search is disabled in the configuration — nothing to do.")
        return None

    odoo = OdooClient()
    # STAGE GATE. The credential gate above proved ODOO_STAGE_ID is set;
    # this proves the id actually exists on the instance it points at.
    # Stage ids are per-database and can be renamed or deleted at any
    # time, so "it was right last month" is not evidence. Raises
    # OdooStageError, which main() reports without a traceback.
    stage = odoo.assert_stage_ok()
    print(f"   {stage['message']}")

    # Initialize components
    provider = ListingProvider()
    store = Store()
    drafter = Drafter()
    telegram = TelegramClient()
    if not telegram.is_configured:
        print("   ⚠️ TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set in .env — Telegram alerts will be skipped.")

    ironvalue = IronValueClient()
    if not ironvalue.is_configured:
        print("   ⚠️ IronValue is not configured — listings will have no valuation shown.")

    cities = ", ".join(f"{c['city']}, {c['state']}" for c in config.search_cities)
    est = config.cost_estimate()
    print(f"📥 Seeding from: {cities}")
    print(f"   Keywords: {', '.join(config.keywords)}")
    print(f"   In-market states (hard filter): {', '.join(config.allowed_states)}")
    print(f"   {est['input_records']} input record(s) x {est['limit_per_input']} "
          f"= up to {est['records_per_scan']} records "
          f"(~${est['cost_per_scan']:.2f} at ${est['cost_per_record']}/record"
          f"{'' if est['cost_rate_confirmed'] else ', UNVERIFIED rate'})")

    # Fetch + in-market enforcement + content filters + scoring + routing
    # all run through the SAME pipeline the dashboard uses.
    try:
        stats = run_fetch_and_score(
            provider, store, ironvalue,
            telegram=telegram, odoo=odoo, drafter=drafter,
            config=config, on_alert=print_alert,
            record_verdicts=record_verdicts,
        )
    except Exception as e:
        # A fetch failure (network, rate-limit, bad response) aborts this
        # scan cleanly instead of crashing with a traceback. Next scheduled
        # run will retry.
        print(f"❌ Scan failed — aborting: {e}")
        return None

    record_run_stats(stats)

    print(f"\n✅ Scan complete.")
    print(f"   fetched {stats['fetched']} | in-market {stats['in_market']} | "
          f"out-of-state {stats['out_of_state']} | "
          f"unparseable-location {stats['unparseable_location']}")
    if stats["rejected_states"]:
        print(f"   rejected by state: {stats['rejected_states']}")
    print(f"   {stats['kept_after_content_filters']} passed content filters, "
          f"{stats['processed']} processed.")
    print(f"📁 Data stored in ./data/")
    return stats

def inspect_mode():
    """FR-3: Fetch one record and pretty‑print it.

    Uses the saved config's first keyword/city like every other scrape
    path — this was the fourth call site still reading the hardcoded
    SEARCH_CITY, and it would have kept issuing untargeted lookups after
    the rest was fixed.
    """
    print("🔍 INSPECT MODE: Fetching one live listing from provider...")
    credentials.enforce("CLI inspect")
    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        print(f"❌ Search configuration invalid — cannot inspect: {e}")
        return
    record = config.input_records()[0]
    print(f"   Using keyword={record['keyword']!r} city={record['city']!r}")
    provider = ListingProvider()
    listings = provider.fetch_listings(
        record["keyword"], limit=1, extra_input={"city": record["city"]}
    )
    if listings:
        print(json.dumps(listings[0], indent=2))
        print("✅ Inspect finished.")
    else:
        print("❌ No listings returned.")

def dry_run_mode():
    """Rescore existing store without network calls. Also re-derives each
    listing's valuation from its already-stored title/description using
    the current parser, so make/model/hours/year are refreshed from the
    listing text already on disk. No re-fetch and no API calls. No market
    value is estimated — that model has been deleted (see scoring.py)."""
    print("🧪 DRY RUN: Re-valuing and rescoring all existing listings...")
    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        print(f"❌ Search configuration invalid — cannot rescore: {e}")
        return
    store = Store()
    listings = store.get_all_listings(active_only=True)
    print(f"📋 Found {len(listings)} active listings.")

    identified = 0
    categorized = 0
    for listing in listings:
        listing_id = listing.get("id")
        text = (listing.get("title") or "") + " " + (listing.get("description") or "")
        parsed = parse_tractor_data(text)
        if parsed.get("make"):
            identified += 1

        # Facts read from the seller's own words — make/model/hours/year.
        # NOT a valuation: this path used to call a `valuer` object that
        # no longer exists (the estimated-market-value model was deleted,
        # see scoring.py), so --dry-run raised NameError on the first
        # listing with a recognisable brand. Nothing is substituted for
        # the deleted estimate; the parsed facts are simply refreshed.
        store.update_parsed(listing_id, parsed)

        # Backfill/refresh equipment_category from the title/description
        # already on disk — no re-scrape needed. tag_listing() mutates a
        # dict in place, so pass a throwaway copy of just the text fields
        # rather than the stored listing itself.
        category = tag_listing({"title": listing.get("title"),
                                 "description": listing.get("description")})
        store.update_equipment_category(listing_id, category)
        if category != "unknown":
            categorized += 1

        score, reasons = compute_score(
            listing,
            price_min=config.price_min, price_max=config.price_max,
        )
        store.update_score(listing_id, score, reasons)
        print(f"   {listing.get('title')[:30]}... → {score}/100 [{category}]")
    print(f"✅ Dry run complete. {identified}/{len(listings)} listings had a "
          f"recognisable make parsed from their own text. "
          f"{categorized}/{len(listings)} tagged with a known equipment category.")

def clean_dataset_mode():
    """Remove already-stored listings outside the ACTIVE CONFIG's price
    band or in an excluded category.

    Reads the same band as the scrape filter and the scoring model —
    there is no separate constant left to drift against.
    """
    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        print(f"❌ Search configuration invalid — cannot clean: {e}")
        return
    store = Store()
    before = len(store.get_all_listings(active_only=False))
    removed = store.remove_where(
        lambda l: not price_within(l.get("price"), config.price_min, config.price_max)
        or not matches_category(l.get("category"))
    )
    after = before - removed
    lo = f"${config.price_min:,.0f}" if config.price_min is not None else "no minimum"
    hi = f"${config.price_max:,.0f}" if config.price_max is not None else "no maximum"
    print(f"🧹 Removed {removed} listings outside the {lo}-{hi} price band or excluded categories.")
    print(f"📊 {after} listings remain (was {before}).")

def add_user_mode(username: str, admin: bool) -> int:
    """Create an account from the terminal.

    THE BOOTSTRAP PATH. There is no public sign-up, so the first
    administrator cannot be created through the web UI — something has to
    make the first account, and a self-registration page that only works
    "the first time" is a page someone eventually re-enables.

    The password is read with getpass: never a command-line argument,
    because arguments land in shell history and in `ps` output for every
    other user on the machine.
    """
    import getpass

    from users import ROLE_ADMIN, ROLE_REP, UserError, UserStore

    store = UserStore()
    if store.count() == 0 and not admin:
        print("❌ The first account must be an administrator — nobody would "
              "be able to create any others. Re-run with --admin.")
        return 1

    password = getpass.getpass("Password (min 12 chars, not echoed): ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("❌ Passwords do not match. Nothing was created.")
        return 1

    try:
        user = store.create(username=username, password=password,
                            role=ROLE_ADMIN if admin else ROLE_REP)
    except UserError as e:
        print(f"❌ {e}")
        return 1

    print(f"✅ Created {user.role} {user.username!r} (id {user.id}).")
    print("   Start the dashboard (python main.py --dashboard) and sign in.")
    if admin:
        print("   Add the rest of the team from the dashboard's Users page.")
    return 0


def list_users_mode() -> int:
    """Print the account list. Never prints a hash or a token."""
    from users import UserStore

    users = UserStore().all()
    if not users:
        print("No accounts yet. Create the first administrator with:")
        print("   python main.py --add-user <name> --admin")
        return 1
    print(f"{'username':<20} {'role':<7} {'status':<12} {'telegram':<12} last login")
    for u in users:
        print(f"{u.username:<20} {u.role:<7} "
              f"{'active' if u.active else 'deactivated':<12} "
              f"{str(u.telegram_user_id or '-'):<12} {u.last_login_at or 'never'}")
    return 0


def check_mode() -> int:
    """Report credential status and exit. Names and states only — never a
    value, not even partially masked.

    This is the first thing to run on a fresh install: it answers "is this
    machine configured" without spending anything at the provider.
    Returns a process exit code.
    """
    for line in credentials.report_lines():
        print(line)
    snapshot = credentials.status()
    print()
    if snapshot["ok"]:
        print("✅ Every required credential is present.")
        print("   Next: save a search configuration on the dashboard's "
              "Settings page, then run `python main.py --scan`.")
        return 0
    print("❌ Not ready to run:")
    for problem in snapshot["problems"]:
        print(f"   * {problem['message']}")
    print("\nCopy .env.example to .env and fill in the keys named above.")
    return 1


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--dashboard", action="store_true", help="Launch the FastAPI dashboard server")

    parser.add_argument("--check", action="store_true", help="Report credential status and exit (no network calls)")
    parser.add_argument("--add-user", metavar="USERNAME", help="Create an account (password prompted, never echoed)")
    parser.add_argument("--admin", action="store_true", help="With --add-user: make the account an administrator")
    parser.add_argument("--list-users", action="store_true", help="List accounts (no hashes, no tokens)")
    parser.add_argument("--inspect", action="store_true", help="Fetch one record and exit")
    parser.add_argument("--dry-run", action="store_true", help="Rescore existing store without network")
    parser.add_argument("--clean", action="store_true", help="Remove stored listings outside the price band/category filters")
    parser.add_argument("--scan", action="store_true", help="Run a full scan (default if no flags)")
    args = parser.parse_args()
    if args.check:
        sys.exit(check_mode())
    if args.add_user:
        sys.exit(add_user_mode(args.add_user, args.admin))
    if args.list_users:
        sys.exit(list_users_mode())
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
    try:
        main()
    except MissingCredentialsError as e:
        # A configuration error, not a crash. Print the message — which
        # names every offending key and where to obtain it — and exit
        # non-zero, without a traceback that buries it.
        print(f"\n❌ {e}\n")
        sys.exit(2)
    except OdooStageError as e:
        # Same treatment: the message names the problem and lists every
        # stage on the instance, which is what the operator needs.
        print(f"\n❌ {e}\n")
        sys.exit(3)