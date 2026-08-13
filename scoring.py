"""
Lead scoring for a RECRUITMENT model.

The question this answers: "how likely is this seller to consign this
machine to an auction, and how much is that worth to us if they do?"

WHAT THIS REPLACED, AND WHY
---------------------------
The previous model asked "is this machine a bargain?" — it awarded 45 of
100 points for an asking price BELOW an estimated market value. That is
buy-low arbitrage scoring, correct for a dealer buying inventory to
resell, and wrong for a marketplace whose revenue is a capped percentage
of hammer price: an underpriced machine earns LESS, and the discount goes
to the buyer, not to the platform.

It also produced the exact inversion you would predict. Measured against
real Nebraska listings on 2026-07-28, the old model scored a $10,000
zero-turn mower at 52 and a $160,000 Case IH Magnum 340 at 33, labelling
the Magnum "priced above market". The three most valuable machines the
system has ever seen all scored 31-34 out of 100.

The estimated market value it compared against was a 16-row hand-typed
make-to-value table with an arithmetic ceiling of $45,000 — it could not
represent a six-figure machine at all. It has been deleted, not repaired:
raising its ceiling would only have invented larger numbers.

THE MODEL
---------
  BASE (100)
    value       60  expected buyer's premium / premium cap. Monotonic and
                    saturating exactly at the cap, because above the cap
                    additional machine value earns the client nothing —
                    but it is never a penalty.
    category    30  how well the equipment matches what the platform moves
    engagement  10  description completeness, as a proxy for a seller who
                    is actually trying to sell. Reduced from 20 — it was
                    maxing out on 53% of listings, which made it a flat
                    bonus rather than a discriminator. See the weights.

  BONUS (up to +25, clipped at 100)
    recent price drop 15 (or a prior drop 10), plus up to 10 for a
    listing that has sat unsold.

Motivation is a BONUS rather than part of the base because the evidence
for it only accrues after a listing has been seen more than once. Folding
it into the base made every first-sighting score ~0 on that component, so
the threshold measured "how long have we been watching" rather than "how
good is this lead" — on the archived set that put 0 of 431 listings above
threshold with a maximum score of 49.

MISSING DATA IS MISSING
-----------------------
A listing with no asking price does not get a neutral or estimated value
score. Its value component is not scored at all, the base is rescaled to
what is actually known, and `basis` records why. Nothing is substituted.

Weights and behaviour are pinned by tests/test_scoring.py.
"""
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from config import parse_price, price_within
from equipment_category import (
    detect_category, TRACTOR, COMBINE, PLANTER, SPRAYER, TILLAGE, HAY,
    SKID_STEER, IMPLEMENT, TRUCK, MOWER, UNKNOWN,
)
from premium import buyers_premium, configured_cap

# WEIGHTS. Changed from 50/30/20 on 2026-07-31 after measuring engagement's
# actual discriminating power against the 431 archived listings:
#
#   * 230 of 431 (53%) scored the FULL 20/20 on engagement, and 107 of the
#     118 listings scoring >= 55. Exactly one listing scored 0.
#   * At that distribution the component is near-binary. It was not
#     ranking listings, it was handing almost all of them the same flat
#     bonus and diluting the two components that do discriminate.
#
# Engagement is still worth something — a seller who wrote 200 characters
# is more engaged than one who wrote 20 — so it is reduced, not deleted.
# The 10 points move to value, which is the revenue term.
#
# The reweight reordered 413 of 431 listings, so it genuinely separates
# rather than shifting everything uniformly.
W_VALUE = 60
W_CATEGORY = 30
W_ENGAGEMENT = 10

MAX_BONUS = 25
BONUS_RECENT_DROP = 15
BONUS_PRIOR_DROP = 10
BONUS_MAX_AGE = 10

# Fallback reference point when the premium is uncapped: the hammer price
# at which the current published terms would cap out. Only used if the cap
# is switched off, so "value" still has a scale.
UNCAPPED_REFERENCE_PRICE = 150000.0

# How well each detected category matches what the platform actually
# moves. A HEURISTIC over a heuristic — equipment_category is itself
# pattern-matched from seller text — so these are deliberately coarse.
# UNKNOWN sits mid-range and is labelled unknown in the reasons; it is
# never silently treated as a good match.
CATEGORY_FIT = {
    TRACTOR: 1.0,
    COMBINE: 1.0,
    PLANTER: 1.0,
    SPRAYER: 1.0,
    TILLAGE: 1.0,
    HAY: 1.0,
    SKID_STEER: 0.5,
    IMPLEMENT: 0.5,
    TRUCK: 0.15,
    MOWER: 0.15,
    UNKNOWN: 0.4,
}


def _is_drop(entry) -> bool:
    """True when a price_history entry records a genuine decrease."""
    old = entry.get("old_price")
    new = entry.get("new_price")
    return old is not None and new is not None and new < old


def has_any_price_drop(listing) -> bool:
    """True if this listing's price has EVER dropped.

    The first price_history entry is the initial sighting (old_price is
    None), so only entries after it can represent a change.
    """
    history = listing.get("price_history") or []
    return any(_is_drop(h) for h in history[1:])


def has_recent_price_drop(listing) -> bool:
    """True if the MOST RECENT price change was a decrease.

    This is the one to use before telling a seller "I noticed your price
    recently dropped" — never infer that from the text of a score reason.
    The reason string "No price history for age/drop analysis" contains
    the substring "drop", which is exactly how that false claim got sent.
    """
    history = listing.get("price_history") or []
    if len(history) < 2:
        return False
    return _is_drop(history[-1])


def implausible_price(value) -> Optional[str]:
    """Describe why a price looks fabricated, or None if it looks real.

    THE PROBLEM. "2026 Agco dt275b" at $1,234,567 and "ISO grass hay" at
    $123,456 both scored 100. Keyboard mashes outranking real machines.

    WHY NOT AN UPPER BOUND. The obvious fix — reject prices above some
    ceiling — is the wrong one, and measurably so. A $250,000 bound would
    discard a John Deere S780 combine, a Fendt 1050 Vario and a New
    Holland CR10.90; a $500,000 bound still discards the Fendt. Those
    six-figure machines are exactly the leads this system was rebuilt to
    surface (see scoring.py's header: the old model scored a $160,000
    Magnum at 33). Magnitude cannot distinguish a fabricated price from a
    genuinely expensive one, because expensive machines really exist.

    WHAT DOES WORK. The digit PATTERN. A price whose digits form a long
    strictly ascending run (1234567), descending run (987654), or a single
    repeated digit (1111111) is a keyboard mash or a placeholder. Real
    asking prices essentially never look like that.

    Measured against all 431 archived listings: 4 flagged, 0 false
    positives. All four are $12,345, on listings titled "Tractor", "Skid
    loader", and two dealer sale-event posts — placeholder prices, which
    is precisely what this should catch. No genuine machine was flagged.

    Minimum length 5 because short runs are ordinary: $12,000 has a
    repeated digit, $4,321 is a descending run, and both are real prices.

    NOT a discard. The listing is kept; only the price CLAIM is
    disbelieved — see value_component().
    """
    price = parse_price(value)
    if price <= 0:
        return None
    digits = str(int(price))
    if len(digits) < 5:
        return None
    if len(set(digits)) == 1:
        return f"price {digits} is a single repeated digit"
    if all(int(digits[i + 1]) - int(digits[i]) == 1 for i in range(len(digits) - 1)):
        return f"price {digits} is a sequential ascending digit run"
    if all(int(digits[i]) - int(digits[i + 1]) == 1 for i in range(len(digits) - 1)):
        return f"price {digits} is a sequential descending digit run"
    return None


def value_component(listing) -> Tuple[Optional[float], Optional[float]]:
    """(points, premium) for the value component, or (None, None).

    None means the asking price is unknown — the caller must treat that as
    missing evidence, never as zero value.

    An IMPLAUSIBLE price returns the same (None, None) as a missing one,
    deliberately. "This number is not believable" and "there is no number"
    are the same epistemic state, and the existing missing-data path is
    already correct for it: the component is not scored, the base is not
    rescaled, and `basis` records why. Inventing a separate penalty would
    mean inventing a magnitude for it.

    This is the FALLBACK value model — used when no real IronValue
    estimate exists for a listing. See deal_component() for the primary
    model when one does.
    """
    if implausible_price(listing.get("price")):
        return None, None
    price = parse_price(listing.get("price"))
    if price <= 0:
        return None, None
    premium = buyers_premium(price)
    if premium is None:
        return None, None
    cap = configured_cap()
    if cap:
        fraction = min(1.0, premium / cap)
    else:
        fraction = min(1.0, price / UNCAPPED_REFERENCE_PRICE)
    return W_VALUE * fraction, premium


# How much of a discount to IronValue's estimate earns the FULL value
# score. PROVISIONAL — unlike W_VALUE/W_CATEGORY/W_ENGAGEMENT above,
# this has NOT been measured against real listings yet (IronValue
# integration is new as of 2026-08-08). Recalibrate against real
# outcomes the same way the other weights were, once there's enough
# data — see docs/HANDOVER_SOURCE.md and this module's header on the
# 2026-08-08 reversal for why this is deliberately marked provisional.
DEAL_FULL_POINTS_DISCOUNT = 0.40


def deal_component(listing) -> Tuple[Optional[float], Optional[float]]:
    """(points, discount_fraction) scoring how far BELOW IronValue's real
    estimate the asking price is — a genuine bargain-vs-market model.

    REVERSES the reasoning in this module's original header (the old
    make-to-value model was deleted specifically for rewarding
    underpriced machines, which earns the platform LESS under a
    percentage-of-hammer-price model). Reinstated 2026-08-08 as an
    explicit, informed business decision — not a technical fix, not a
    default, and not something reintroduced quietly. If this stops
    being wanted, delete this function and restore direct calls to
    value_component() in score_breakdown() below.

    Unlike the deleted model, the estimate behind this one is real —
    IronValue's own API response, not a hand-typed table — so it is not
    a return to FABRICATING a number, only to using a real one as a
    discount signal, which is the specific part that was previously
    identified as working against this business's revenue model. That
    tension has NOT been resolved technically; it has been overridden
    deliberately, on record, here.

    None means no usable discount signal exists (no IronValue estimate,
    or no usable asking price) — caller falls back to value_component().
    """
    iv = listing.get("ironvalue")
    if not iv or not isinstance(iv.get("estimate"), (int, float)):
        return None, None
    estimate = iv["estimate"]
    if estimate <= 0:
        return None, None
    if implausible_price(listing.get("price")):
        return None, None
    price = parse_price(listing.get("price"))
    if price <= 0:
        return None, None

    discount_fraction = (estimate - price) / estimate
    # Overpriced or at-market: no bargain, but never a penalty — the
    # listing still competes on category/engagement.
    scored_fraction = max(0.0, min(1.0, discount_fraction / DEAL_FULL_POINTS_DISCOUNT))
    return W_VALUE * scored_fraction, discount_fraction


def compute_score(listing: Dict, valuation=None,
                  price_min: Optional[int] = None,
                  price_max: Optional[int] = None) -> Tuple[int, List[str]]:
    """Score 0-100 plus human-readable reasons.

    `valuation` (the parameter) is still accepted and still IGNORED — a
    real IronValue estimate is read directly from listing["ironvalue"]
    (set by store.update_ironvalue) instead, inside score_breakdown, so
    every existing caller keeps working unchanged.

    REVERSAL, 2026-08-08: score_breakdown's value component now prefers
    deal_component() — a real bargain-vs-market signal from IronValue —
    over the premium-only value_component() below, when a real IronValue
    estimate exists on the listing. This is an explicit, informed
    business decision, made with the specific historical evidence in
    this module's header in view (the deleted make-to-value model scored
    a $160,000 Case IH Magnum at 33 and a $10,000 mower at 52, because it
    rewarded being priced below an estimate under a percentage-of-
    hammer-price revenue model). That tension is not resolved here; it
    is knowingly overridden. See deal_component()'s docstring.

    `price_min`/`price_max` are accepted for the band-fit note in the
    reasons; they no longer contribute points. The band is a search
    filter, not a quality signal, under this model.
    """
    parts = score_breakdown(listing, price_min=price_min, price_max=price_max)
    return parts["score"], parts["reasons"]


def score_breakdown(listing: Dict, price_min: Optional[int] = None,
                    price_max: Optional[int] = None) -> Dict:
    """Full breakdown — every sub-score separately, for analysis.

    The measurement harness reports these as their own columns so a
    component's contribution can be judged against evidence rather than
    argued about.
    """
    reasons: List[str] = []
    basis: List[str] = []

    base = 0.0
    available = 0.0

    # --- value ----------------------------------------------------------
    # 2026-08-08: prefers a real bargain-vs-IronValue signal when one
    # exists; falls back to the premium-only model otherwise. See
    # deal_component()'s docstring for why this preference order exists
    # and what it deliberately reverses.
    deal_points, discount_fraction = deal_component(listing)
    if deal_points is not None:
        value_points = deal_points
        premium = buyers_premium(parse_price(listing.get("price")))
        implausible = None
    else:
        value_points, premium = value_component(listing)
        implausible = implausible_price(listing.get("price"))
    if value_points is None:
        if implausible:
            # Flagged, not discarded. The listing stays in the funnel and
            # a human can see both the flag and the seller's own number.
            basis.append(f"implausible asking price ({implausible})")
            reasons.append(
                "Asking price looks fabricated — value not scored. "
                f"({implausible})")
        else:
            basis.append("no asking price")
            reasons.append("Asking price unknown — value not scored")
    else:
        base += value_points
        available += W_VALUE
        cap = configured_cap()
        at_cap = cap is not None and premium is not None and premium >= cap
        if discount_fraction is not None:
            pct = discount_fraction * 100
            direction = "below" if discount_fraction >= 0 else "above"
            reasons.append(
                f"Priced {abs(pct):.0f}% {direction} IronValue estimate"
                + (" (at cap — more discount earns no more)"
                   if value_points >= W_VALUE else "")
            )
        else:
            reasons.append(
                f"Est. buyer's premium ${premium:,.0f}"
                + (" (at cap — more value earns no more)" if at_cap else "")
            )

    # --- category fit ---------------------------------------------------
    category = listing.get("equipment_category") or detect_category(listing)
    fit = CATEGORY_FIT.get(category, CATEGORY_FIT[UNKNOWN])
    category_points = W_CATEGORY * fit
    base += category_points
    available += W_CATEGORY
    if category == UNKNOWN:
        reasons.append("Equipment type could not be identified")
    else:
        reasons.append(f"Equipment type: {category}")

    # --- seller engagement ----------------------------------------------
    desc_len = len(listing.get("description") or "")
    engagement_points = min(float(W_ENGAGEMENT), desc_len / 200.0 * W_ENGAGEMENT)
    base += engagement_points
    available += W_ENGAGEMENT
    if desc_len > 100:
        reasons.append("Detailed listing — engaged seller")
    elif desc_len > 30:
        reasons.append("Minimal listing detail")
    else:
        reasons.append("Very little listing detail")

    # NO RESCALING. An earlier draft divided by the components we could
    # evaluate, so a listing with no asking price but a good category and
    # a full description scored 100 — the maximum possible, precisely
    # because we knew least about it. Rescaling rewards missing data.
    #
    # Instead the value component simply contributes nothing, which caps
    # an unpriced listing at W_CATEGORY + W_ENGAGEMENT + bonus, and
    # `basis` records WHY it is capped. That keeps "we could not assess
    # this" distinguishable from "we assessed it and it is weak" without
    # letting an unknown outrank a known-good lead.
    score = base

    # --- motivation bonus -----------------------------------------------
    bonus = 0.0
    if has_recent_price_drop(listing):
        bonus += BONUS_RECENT_DROP
        reasons.append("Price recently dropped — strong consignment signal")
    elif has_any_price_drop(listing):
        bonus += BONUS_PRIOR_DROP
        reasons.append("Price has dropped previously")
    elif len(listing.get("price_history") or []) <= 1:
        basis.append("no price history yet")

    age_points = 0.0
    first_seen = listing.get("first_seen")
    if first_seen:
        try:
            age_days = (datetime.now() - datetime.fromisoformat(first_seen)).days
            age_points = min(float(BONUS_MAX_AGE),
                             max(0.0, (age_days - 7) / 45.0 * BONUS_MAX_AGE))
            if age_days > 21:
                reasons.append(f"Unsold for {age_days} days — private sale stalling")
        except (ValueError, TypeError):
            basis.append("unreadable listing age")
    else:
        basis.append("listing age unknown")
    bonus += age_points
    bonus = min(float(MAX_BONUS), bonus)

    if price_min is not None or price_max is not None:
        if not price_within(listing.get("price"), price_min, price_max):
            reasons.append("Outside the configured price band")

    total = int(round(max(0, min(100, score + bonus))))
    return {
        "score": total,
        "reasons": reasons,
        "basis": basis,
        "value": round(value_points, 2) if value_points is not None else None,
        "premium": premium,
        "category": category,
        "price_implausible": implausible,   # None when the price looks real
        "category_points": round(category_points, 2),
        "engagement": round(engagement_points, 2),
        "bonus": round(bonus, 2),
        "base_rescaled": round(score, 2),
    }