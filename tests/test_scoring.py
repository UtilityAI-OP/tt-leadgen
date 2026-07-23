"""Regression tests for scoring (audit claims 2c no-fabrication, 2d approx)."""
from scoring import compute_score


def _base_listing(price):
    """A listing stripped of the other scoring signals so we can isolate the
    valuation-gap component: no price history, no first_seen, empty
    description, no brand in the text."""
    return {
        "id": "x",
        "title": "Yanmar mystery machine",  # not a known brand
        "description": "",
        "price": price,
        "price_history": [],
    }


# --- (c) no brand -> valuation None -> neutral score, never fabricated ---

def test_no_valuation_scores_neutral_not_fabricated():
    listing = _base_listing(10000)
    score, reasons = compute_score(listing, valuation=None)
    joined = " ".join(reasons)
    assert "Valuation unavailable" in joined
    # Must not invent an "under IronValue" deal from a fabricated number.
    assert "under IronValue" not in joined
    # Neutral valuation contributes a small fixed amount, nowhere near the
    # 45-pt max a real gap could give.
    assert score < 30


# --- (d) approx=True cuts the valuation-gap contribution to 0.6 ---

def test_approx_downweights_gap_to_60_percent():
    asking = 10000
    value = 20000  # 50% gap -> gap_score caps at 45
    exact_score, exact_reasons = compute_score(
        _base_listing(asking), valuation={"value": value, "approx": False}
    )
    approx_score, approx_reasons = compute_score(
        _base_listing(asking), valuation={"value": value, "approx": True}
    )

    # gap_pct = 0.5, capped -> full 45 pts exact; 45*0.6 = 27 approx.
    # Only the gap component differs, so the total delta is 45 - 27 = 18.
    assert exact_score - approx_score == 18
    assert "approx" in " ".join(approx_reasons).lower()
    assert "approx" not in " ".join(exact_reasons).lower()


def test_over_market_listing_gets_no_gap_points():
    # Asking above valuation -> gap_score 0, and flagged as over market.
    score, reasons = compute_score(
        _base_listing(25000), valuation={"value": 20000, "approx": False}
    )
    assert "OVER IronValue" in " ".join(reasons)
