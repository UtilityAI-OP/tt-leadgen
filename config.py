"""
Scoring and lifecycle constants.

SEARCH TARGETING NO LONGER LIVES HERE. It moved to search_config.py,
persisted per-install and editable from the dashboard's Settings page.
Nothing in the scrape path may read a search value from this module.

CORRECTION — this docstring previously claimed:

    "This dataset accepts `city` for discovery filtering"

That was false, and it was never verified against the provider. Measured
2026-07-28 against dataset gd_lvt9iwuh6fbcwmx1a:

  * `city` is REQUIRED but is a soft BIAS, not a filter. Seeding
    city="Grand Island" returned 10/18 Nebraska; the rest were Iowa,
    Kansas, South Dakota, Oklahoma, North Carolina, New York, California.
  * A STATE NAME in `city` is accepted silently and destroys the
    targeting: the 431 listings collected under city="Nebraska" contain
    ZERO Nebraska records (315 are Texas).
  * `city` performs no value validation at all — "Nebraska" and
    "zzzz not a real place zzzz" both return HTTP 200.
  * `radius` is in the schema and is accepted, but does not filter:
    radius=25 around Grand Island returned Brainerd, Minnesota.
  * `state` is explicitly rejected: "This input should not contain a
    state field".

Geographic enforcement is therefore local and post-fetch — see
in_market.py. Provider behaviour asserted above is pinned by
tests/test_search_config.py and tests/test_in_market.py.
"""

from typing import Any, Optional

# THE alert threshold. One number gates every downstream action for a
# listing: the Telegram heads-up, the drafted outreach message, and the
# Odoo CRM push.
#
# There used to be two. main.py carried its own hardcoded THRESHOLD = 70
# for the draft/CRM path while this constant gated Telegram at 65, and the
# client briefing specified 65. The result was a silent 65-69 dead band:
# listings good enough to alert on but never drafted or pushed to CRM.
# Consolidated to a single constant.
#
# ---------------------------------------------------------------------
# 58 IS PROVISIONAL. IT IS NOT A CALIBRATED NUMBER. RE-SET IT.
# ---------------------------------------------------------------------
# It moved from 65 on 2026-07-31, together with the scoring reweight to
# 60/30/10 (see scoring.py). The two changes are one change: on the same
# data, holding the threshold at 65 while reweighting would have cut the
# qualifying population from 12 listings to 1. 58 is the value that
# preserves exactly today's population — 12 — under the new weights.
#
# WHY THAT CALIBRATION CANNOT BE TRUSTED. It was computed against the 431
# ARCHIVED listings, which were collected under the broken geo-targeting.
# Every one of them is a sub-$25k machine and NOT ONE comes close to the
# buyer's premium cap: value fractions across the whole set run 0.03 to
# 0.47 of the cap, so the value component — now 60% of the base — is
# operating in the bottom half of its range for every observation the
# number was derived from.
#
# That is not the market this system will actually scan. A single live
# Grand Island run surfaced $215,000 and $185,000 machines, both of which
# saturate the premium cap and score the full 60. On real inventory the
# score distribution will shift upward and 58 will be too low.
#
# WHAT TO DO: after the first clean in-market yield run
# (python verification.py yield), look at the score distribution of real
# qualifying listings and re-set this deliberately. Record the run_id you
# calibrated against, right here, replacing this comment. See
# docs/HANDOVER_SOURCE.md section 13.3.
#
# Pinned by tests/test_score_threshold.py, which asserts this comment
# still says it is provisional — so the number cannot quietly harden into
# something nobody remembers choosing.
SCORE_THRESHOLD = 58


def active_score_threshold() -> int:
    """THE threshold the scan actually uses.

    Reads the admin config, where an admin may have changed it with a
    recorded reason. SCORE_THRESHOLD above is the documented default and
    the bootstrap seed — it is what this returns until someone saves a
    different value.

    Everything downstream calls THIS, so there is still exactly one
    threshold in the system; it simply now has a UI. The constant is kept
    (rather than deleted) because it carries the provisional warning
    above, and because it is the value the system falls back to if the
    settings file is unreadable.
    """
    try:
        import admin_config

        return admin_config.score_threshold()
    except Exception:
        return SCORE_THRESHOLD

# Deprecated alias — kept so any external caller importing the old name
# keeps working. Prefer SCORE_THRESHOLD; it is no longer Telegram-only.
TELEGRAM_SCORE_THRESHOLD = SCORE_THRESHOLD

# Fallback poll interval for the dashboard's background thread when no
# valid search config exists yet. The real cadence comes from the config
# record's run_frequency (search_config.RUNS_PER_DAY).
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

# Time-based aging stays OFF until geo-targeting is corrected and a few
# scans have run against the real market. Under the old targeting
# listings were never re-seen, so the staleness clock would have
# deactivated live inventory. The targeting defect is now fixed
# (search_config.py + in_market.py), but this stays False until real
# in-market scans confirm listings are re-seen across runs — flipping it
# on unverified would repeat the original mistake in the other direction.
ENABLE_STALE_AGING = False

# REMOVED: MIN_PRICE / MAX_PRICE.
#
# These were the scoring model's price band while the scrape path read
# the config record's price_min/price_max — two sources that agreed only
# by coincidence and would have diverged the first time an operator
# edited the band in Settings. Scoring now takes the band as a parameter
# from the active config (scoring.compute_score), so there is exactly one
# source and nothing to drift.
#
# in_price_band() is likewise gone; use config.price_within(value,
# price_min, price_max), where None on either end means genuinely
# unbounded rather than "fall back to a constant".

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


def price_within(value: Any, price_min: Optional[int], price_max: Optional[int]) -> bool:
    """True when a price falls within the CONFIGURED band.

    A None bound means genuinely unbounded on that end — distinct from
    "not supplied, fall back to a constant". The config record's
    price_min/price_max are nullable and this is what makes null mean
    what it says.
    """
    price = parse_price(value)
    if price_min is not None and price < price_min:
        return False
    if price_max is not None and price > price_max:
        return False
    return True
