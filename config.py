"""
Central search configuration for Bright Data discovery scrapes.

Both the CLI scan (main.py) and the dashboard's background/manual
refresh (dashboard.py, pipeline.py) build their `extra_input` payload
from SEARCH_FILTERS below, so a change here applies everywhere a scrape
is triggered instead of needing to be edited in four different files.

This dataset accepts `city` for discovery filtering, but price bounds
must be enforced locally after fetch because they are not supported as
Bright Data keyword-discovery fields for this schema.
"""

from typing import Any, Optional

SEARCH_KEYWORD = "tractor"
MAX_LISTINGS = 100

# THE alert threshold. One number gates every downstream action for a
# listing: the Telegram heads-up, the drafted outreach message, and the
# Odoo CRM push.
#
# There used to be two. main.py carried its own hardcoded THRESHOLD = 70
# for the draft/CRM path while this constant (65) gated Telegram, and the
# client briefing specified 65. The result was a silent 65-69 dead band:
# listings good enough to alert on but never drafted or pushed to CRM.
# Consolidated to a single constant at the briefed value.
SCORE_THRESHOLD = 65

# Deprecated alias — kept so any external caller importing the old name
# keeps working. Prefer SCORE_THRESHOLD; it is no longer Telegram-only.
TELEGRAM_SCORE_THRESHOLD = SCORE_THRESHOLD
REFRESH_INTERVAL_MINUTES = 60

# --- Listing lifecycle -----------------------------------------------
# A listing is deactivated ONLY on an authoritative signal:
#   * Bright Data reports is_sold=True, or
#   * it has not been seen for STALE_AFTER_DAYS (time-based aging).
#
# absent_count is deliberately NOT a deactivation trigger. The fetch is a
# capped discovery slice, not an enumeration of a stable result set, so
# "missing from this scan" is dominated by sampling rather than delisting.
# At the observed re-match rate a 3-miss rule would falsely mark ~79% of
# live listings sold. absent_count is kept purely as a staleness signal
# to surface in the dashboard.
STALE_AFTER_DAYS = 60

# Time-based aging stays OFF until geo-targeting is corrected. Today
# SEARCH_CITY resolves to the wrong market, so listings are never
# re-seen and the staleness clock would eventually deactivate live
# inventory for the same reason miss-counting would. Flip to True once
# scans actually cover the target market.
ENABLE_STALE_AGING = False

# Location: restrict discovery to Nebraska instead of "all" cities.
SEARCH_CITY = "Nebraska"

# Price band: only surface listings priced between these bounds.
MIN_PRICE = 5000
MAX_PRICE = 70000

# Category/breadcrumb filter.
#
# IMPORTANT: Bright Data's Facebook Marketplace "discover by keyword" API
# (the one this project calls) only accepts a `keyword` input field —
# there is no server-side "breadcrumb" or "category" parameter to set on
# the trigger request itself (confirmed against Bright Data's own API
# reference). What IS available is a `root_category`/`breadcrumbs` field
# on each returned record, so the filter below is enforced locally after
# fetch, the same way the price band above is.
#
# Only ~24% of records in a typical scan carry any category data at all —
# most real tractor listings simply aren't tagged with a breadcrumb by
# Facebook. Requiring an exact "Garden and outdoors" match would silently
# drop the other ~76% (including plenty of legitimate tractor listings),
# so instead this excludes known non-relevant categories (toys, clothing,
# etc.) and keeps anything else, including untagged listings.
CATEGORY_FILTER = "garden and outdoors"

EXCLUDED_CATEGORIES = {
    "toys & games", "toys and games", "toy vehicles", "toy vehicle",
    "push & pull toys", "baby toys", "baby & kids items",
    "kids' clothing", "boys' clothing", "girls' shoes", "men's",
    "men's clothing", "men's tank top", "clothing", "apparel", "shoes",
    "jewellery & accessories", "jewelry & accessories", "hats",
}


def matches_category(category: Optional[str]) -> bool:
    """True unless the listing's category is a known excluded (non-garden,
    e.g. toy) category. Untagged listings (no category at all) are kept."""
    if not category:
        return True
    return category.strip().lower() not in EXCLUDED_CATEGORIES


def parse_price(value: Any) -> float:
    """Coerce a raw listing price into a float for downstream filtering."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.replace("$", "").replace(",", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return 0.0
    return 0.0


def in_price_band(value: Any) -> bool:
    """Return True when a listing price falls within the configured band."""
    price = parse_price(value)
    return MIN_PRICE <= price <= MAX_PRICE


def build_search_filters() -> dict:
    """Return the `extra_input` dict to pass to fetch_listings()/trigger_*()."""
    return {
        "city": SEARCH_CITY,
    }
