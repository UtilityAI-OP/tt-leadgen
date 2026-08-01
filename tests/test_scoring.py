"""
Recruitment-model scoring.

The question the score answers: "how likely is this seller to consign,
and what is it worth to us if they do?" — NOT "is this machine a
bargain?", which is what it asked before and which is backwards for a
marketplace earning a capped percentage of hammer price.

Fixtures with real titles and prices are drawn from listings the provider
actually returned for Nebraska on 2026-07-28.
"""
import pytest

from scoring import (
    compute_score, score_breakdown, value_component,
    has_any_price_drop, has_recent_price_drop,
    W_VALUE, W_CATEGORY, W_ENGAGEMENT, MAX_BONUS,
)


def listing(**kw):
    base = {
        "id": "x", "title": "John Deere 7260R tractor", "price": 112000,
        "description": "x" * 200, "price_history": [],
    }
    base.update(kw)
    return base


def hist(*prices):
    out = [{"old_price": None, "new_price": prices[0], "timestamp": "t0"}]
    prev = prices[0]
    for p in prices[1:]:
        out.append({"old_price": prev, "new_price": p, "timestamp": "t"})
        prev = p
    return out


# --- weights are as approved -------------------------------------------

def test_weights_sum_to_100_with_a_bonus_on_top():
    assert W_VALUE + W_CATEGORY + W_ENGAGEMENT == 100
    # Reweighted from 50/30/20 on 2026-07-31. Engagement maxed out on 53%
    # of the 431 archived listings (and 107 of the 118 scoring >= 55), so
    # it was a near-flat bonus diluting the two components that actually
    # discriminate. The 10 points moved to value, the revenue term.
    assert (W_VALUE, W_CATEGORY, W_ENGAGEMENT) == (60, 30, 10)
    assert MAX_BONUS == 25


# --- value: monotonic, saturating at the cap ---------------------------

def test_value_rises_with_price_up_to_the_cap():
    points = [value_component(listing(price=p))[0]
              for p in (20000, 50000, 100000, 150000)]
    assert points == sorted(points), "value must be monotonic in price"
    assert points[-1] == pytest.approx(W_VALUE)


def test_above_the_cap_value_is_flat_never_penalised():
    """THE reframe. The old model scored a $160k machine at 33 and called
    it 'priced above market'. Above the cap, extra value earns the client
    nothing more — but it is never worse."""
    at_cap = value_component(listing(price=150000))[0]
    for price in (160000, 300000, 1000000):
        assert value_component(listing(price=price))[0] == pytest.approx(at_cap)


def test_a_six_figure_machine_beats_a_cheap_one():
    """The inversion the old model produced, now the right way round: it
    scored a $10,000 zero-turn mower at 52 and a $160,000 Case IH Magnum
    340 at 33."""
    big = compute_score(listing(title="Case IH Magnum 340 tractor", price=160000))[0]
    small = compute_score(listing(title="John Deere Z915E zero turn mower",
                                  price=10000))[0]
    assert big > small
    assert big >= 65, "a $160k tractor must clear the threshold"
    assert small < 40, "a $10k mower must not look like a strong lead"


# --- missing data is missing, never substituted ------------------------

@pytest.mark.parametrize("bad_price", [None, 0, "", "not a price"])
def test_missing_asking_price_is_not_scored_as_zero_or_average(bad_price):
    parts = score_breakdown(listing(price=bad_price))
    assert parts["value"] is None
    assert "no asking price" in parts["basis"]
    assert any("Asking price unknown" in r for r in parts["reasons"])


def test_a_missing_price_cannot_outrank_a_known_good_lead():
    """Missing data must never be an ADVANTAGE.

    An earlier draft of this model rescaled the score over the components
    it could evaluate, so an unpriced listing with a good category and a
    full description scored 100 — the maximum, precisely because we knew
    least about it. The value component now simply contributes nothing.
    """
    unpriced = score_breakdown(listing(price=None))
    priced = score_breakdown(listing(price=150000))

    assert unpriced["value"] is None
    assert priced["value"] is not None
    assert unpriced["score"] < priced["score"]
    # Capped by the components we could actually evaluate.
    assert unpriced["score"] <= W_CATEGORY + W_ENGAGEMENT
    # ...and the reason it is capped is recorded, so "could not assess"
    # stays distinguishable from "assessed and weak".
    assert "no asking price" in unpriced["basis"]


def test_no_valuation_term_exists_anywhere():
    """The 45-point valuation gap is gone. compute_score still ACCEPTS a
    valuation argument for call compatibility but must ignore it."""
    assert (compute_score(listing())[0]
            == compute_score(listing(), {"value": 999999.0, "approx": False})[0])


# --- category fit -------------------------------------------------------

@pytest.mark.parametrize("title", [
    "John Deere 7260R tractor", "John Deere S680 combine",
    "16 row planter", "self propelled sprayer", "disk ripper", "round baler",
])
def test_core_farm_machinery_scores_full_category_points(title):
    assert score_breakdown(listing(title=title))["category_points"] == pytest.approx(W_CATEGORY)


@pytest.mark.parametrize("title", ["2006 International Box Truck", "zero turn mower"])
def test_off_platform_equipment_scores_low_category_points(title):
    assert score_breakdown(listing(title=title))["category_points"] < W_CATEGORY * 0.25


def test_unknown_category_is_labelled_not_silently_average():
    parts = score_breakdown(listing(title="Tons of football cards", description="cards"))
    assert parts["category"] == "unknown"
    assert any("could not be identified" in r for r in parts["reasons"])


# --- motivation is a bonus, not part of the base ------------------------

def test_a_fresh_listing_is_not_punished_for_having_no_history():
    """The flaw that killed the first draft of this model: folding
    motivation into the base scored every first-sighting ~0 on it, so the
    threshold measured how long we had been watching rather than how good
    the lead is."""
    assert compute_score(listing(price=160000, price_history=[]))[0] >= 65


def test_a_recent_price_drop_lifts_the_score():
    without = compute_score(listing(price=60000, price_history=hist(60000)))[0]
    with_drop = compute_score(listing(price=60000, price_history=hist(70000, 60000)))[0]
    assert with_drop > without


def test_a_prior_drop_lifts_less_than_a_recent_one():
    recent = compute_score(listing(price=60000, price_history=hist(70000, 60000)))[0]
    prior = compute_score(listing(price=60000, price_history=hist(70000, 60000, 65000)))[0]
    assert recent > prior


def test_a_price_rise_is_not_a_drop():
    rise = listing(price_history=hist(15000, 18000))
    assert has_any_price_drop(rise) is False
    assert has_recent_price_drop(rise) is False


def test_the_bonus_is_capped():
    parts = score_breakdown(listing(
        price=160000, price_history=hist(200000, 160000),
        first_seen="2020-01-01T00:00:00",
    ))
    assert parts["bonus"] <= MAX_BONUS


def test_score_never_exceeds_100():
    assert compute_score(listing(
        price=500000, price_history=hist(600000, 500000),
        first_seen="2020-01-01T00:00:00", description="x" * 500,
    ))[0] <= 100


# --- engagement ---------------------------------------------------------

def test_engagement_rewards_a_fuller_listing():
    thin = score_breakdown(listing(description="runs"))["engagement"]
    full = score_breakdown(listing(description="x" * 300))["engagement"]
    assert full > thin
    assert full == pytest.approx(W_ENGAGEMENT)


def test_breakdown_exposes_every_component_separately():
    """The measurement harness reports these as columns so a component's
    weight can be judged against evidence rather than argued about."""
    parts = score_breakdown(listing())
    for key in ("value", "category_points", "engagement", "bonus", "premium",
                "category", "base_rescaled", "score", "basis", "reasons"):
        assert key in parts


# --- reasons must not assert things we did not measure ------------------

@pytest.mark.parametrize("price", [10000, 160000])
def test_reasons_never_claim_a_market_valuation(price):
    _, reasons = compute_score(listing(price=price))
    text = " ".join(reasons).lower()
    for banned in ("ironvalue", "under market", "above market",
                   "market value", "appraisal"):
        assert banned not in text


def test_premium_reason_flags_the_cap():
    _, reasons = compute_score(listing(price=300000))
    assert any("at cap" in r for r in reasons)


# --- implausible prices: flagged, never discarded --------------------

MASHES = [1234567, 123456, 12345, 1111111, 987654, 7654321]
REAL_PRICES = [215000, 160000, 612500, 499000, 69900, 12000, 4321, 25500, 18250]


@pytest.mark.parametrize("price", MASHES)
def test_keyboard_mash_prices_are_detected(price):
    from scoring import implausible_price
    assert implausible_price(price) is not None


@pytest.mark.parametrize("price", REAL_PRICES)
def test_genuine_prices_are_never_flagged(price):
    """Including the six-figure machines this rebuild exists to surface.
    A price bound would have rejected several of these; a digit-pattern
    test rejects none of them."""
    from scoring import implausible_price
    assert implausible_price(price) is None, f"${price:,} was wrongly flagged"


def test_short_repeated_or_sequential_prices_are_real_prices():
    """$12,000 has a repeated digit and $4,321 descends. Both are ordinary
    asking prices, which is why the minimum run length is 5."""
    from scoring import implausible_price
    for price in (12000, 4321, 1100, 3210, 999):
        assert implausible_price(price) is None


def test_an_implausible_price_is_not_scored_as_value():
    """Same treatment as a missing price: the component is not scored, the
    base is not rescaled, and `basis` records why. 'Not believable' and
    'not present' are the same epistemic state."""
    mash = score_breakdown(listing(price=1234567.0))
    assert mash["value"] is None
    assert mash["premium"] is None
    assert mash["price_implausible"] is not None
    assert any("implausible" in b for b in mash["basis"])


def test_an_implausible_price_cannot_outscore_a_real_machine():
    """The defect: '2026 Agco dt275b' at $1,234,567 scored 100, above real
    six-figure machines."""
    mash = score_breakdown(listing(title="2026 Agco dt275b", price=1234567.0))
    real = score_breakdown(listing(title="2015 John Deere 9570RX", price=215000.0))
    assert real["score"] > mash["score"]
    assert real["value"] == pytest.approx(W_VALUE), (
        "a genuine machine above the premium cap must still score full value"
    )


def test_a_flagged_listing_is_kept_not_discarded():
    """Flag, never drop. The listing stays in the funnel with the seller's
    own number visible and the reason attached, so a human can judge it."""
    result = score_breakdown(listing(price=1234567.0))
    assert result["score"] > 0
    assert any("fabricated" in r for r in result["reasons"])
    assert result["category_points"] > 0, "the rest of the listing still scores"


def test_a_flagged_price_is_withheld_from_outreach_drafts():
    """Quoting a keyboard mash back to a seller would be repeating their
    own garbage to them as if we had read the listing carefully."""
    from drafting import collect_facts, allowed_numbers
    facts = collect_facts(listing(price=1234567.0, title="2026 Agco dt275b"))
    assert "asking_price" not in facts
    assert "1234567" not in allowed_numbers(facts)
