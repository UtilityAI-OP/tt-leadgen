"""
A draft must never claim a price drop that did not happen.

The original bug: main.py decided whether to append "I noticed the price
recently dropped" by testing `any("drop" in r.lower() for r in reasons)`.
The scorer emits the routine reason "No price history for age/drop
analysis" for every listing with no history — which contains the
substring "drop". So listings whose price had never changed, and in fact
had no price history at all, were sent outreach asserting a price drop.

These tests pin the claim to the actual condition, and guard against the
substring trap coming back via any reason string the scorer can produce.
"""
import main
from scoring import compute_score, has_any_price_drop, has_recent_price_drop

CLAIM = "price recently dropped"


def draft_for(listing, reasons=None, valuation=None):
    return main.MockOpenAI().generate_draft(
        listing, 80, reasons if reasons is not None else [],
        valuation if valuation is not None else {"value": 20000.0},
    )


def hist(*pairs):
    """Build a price_history: first entry is the initial sighting."""
    out = [{"old_price": None, "new_price": pairs[0], "timestamp": "t0"}]
    prev = pairs[0]
    for p in pairs[1:]:
        out.append({"old_price": prev, "new_price": p, "timestamp": "t"})
        prev = p
    return out


BASE = {"id": "1", "title": "John Deere 5075E", "price": 15000.0,
        "description": "x" * 150}


# --- the regression itself -------------------------------------------

def test_no_price_history_never_claims_a_drop():
    for history in ([], None, hist(15000.0)):
        listing = dict(BASE, price_history=history)
        # The exact reason list the scorer emits for this case.
        assert CLAIM not in draft_for(listing, ["No price history for age/drop analysis"])


def test_every_scorer_reason_containing_drop_is_safe():
    """Guard the substring trap generally: for any reason string the
    scorer can emit that contains 'drop', a listing with no actual drop
    must still not produce the claim."""
    drop_reasons = set()
    fixtures = [
        dict(BASE, price_history=[]),                       # no history
        dict(BASE, price_history=hist(15000.0)),            # initial only
        dict(BASE, price_history=hist(15000.0, 16000.0)),   # a RISE
        dict(BASE, price_history=hist(15000.0, 16000.0, 17000.0)),
    ]
    for listing in fixtures:
        _, reasons = compute_score(listing, {"value": 20000.0, "approx": False})
        drop_reasons.update(r for r in reasons if "drop" in r.lower())
        assert CLAIM not in draft_for(listing, reasons), (
            f"false drop claim for history={listing['price_history']} reasons={reasons}"
        )

    # Sanity: the trap strings really are produced, so this test has teeth.
    assert any("No price history for age/drop analysis" == r for r in drop_reasons)
    assert any("No price drops detected" == r for r in drop_reasons)


def test_a_price_rise_never_claims_a_drop():
    listing = dict(BASE, price_history=hist(15000.0, 18000.0))
    assert CLAIM not in draft_for(listing)


# --- the claim IS made when it is true -------------------------------

def test_genuine_recent_drop_does_claim_it():
    listing = dict(BASE, price_history=hist(18000.0, 15000.0))
    assert CLAIM in draft_for(listing)


def test_drop_then_rise_does_not_claim_a_recent_drop():
    """Price fell, then rose again. It did drop historically, but saying
    'recently dropped' to the seller would now be wrong."""
    listing = dict(BASE, price_history=hist(18000.0, 15000.0, 17000.0))
    assert has_any_price_drop(listing) is True      # it did, once
    assert has_recent_price_drop(listing) is False  # but not most recently
    assert CLAIM not in draft_for(listing)


# --- helper semantics ------------------------------------------------

def test_helper_edge_cases():
    assert has_recent_price_drop({}) is False
    assert has_recent_price_drop({"price_history": None}) is False
    assert has_any_price_drop({"price_history": []}) is False
    # A malformed entry must not raise or count as a drop.
    assert has_recent_price_drop(
        {"price_history": [{"old_price": None, "new_price": 1.0},
                           {"old_price": 5.0, "new_price": None}]}
    ) is False
    # An equal price is not a drop.
    assert has_recent_price_drop({"price_history": hist(100.0, 100.0)}) is False


def test_draft_without_valuation_still_never_false_claims():
    listing = dict(BASE, price_history=hist(15000.0))
    assert CLAIM not in draft_for(listing, ["No price history for age/drop analysis"],
                                  valuation=None)
