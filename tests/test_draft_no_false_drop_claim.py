"""
A draft must never claim a price drop that did not happen.

THE ORIGINAL BUG. main.py decided whether to append "I noticed the price
recently dropped" by testing `any("drop" in r.lower() for r in reasons)`.
The scorer emits the routine reason "No price history for age/drop
analysis" for every listing with no history — which contains the substring
"drop". So listings whose price had never changed, and in fact had no price
history at all, were sent outreach asserting a price drop.

WHY THIS FILE WAS REWRITTEN. The drafter is no longer a template stub whose
output could be asserted literally; it is a model call whose output is
arbitrary. "The string is absent from what the stub produced" would now
pass trivially whether or not the guard works — with no API key configured
the drafter returns the labelled template, which contains no such claim
either way. A test that passes for the wrong reason is worse than no test.

So these target the two things that actually hold the line:

  * `collect_facts()` — a price-change fact exists only when the listing's
    own history supports it. The exact condition, evaluated once.
  * `validate_draft()` — a draft asserting a change is REJECTED unless
    that fact is present, whatever produced the text.

Together the claim cannot reach a seller regardless of what the model
writes. Broader draft coverage is in tests/test_drafting.py.
"""
import pytest

from drafting import DraftRejected, collect_facts, validate_draft
from scoring import compute_score, has_any_price_drop, has_recent_price_drop

CLAIM = "I noticed the price recently dropped — are you open to moving it?"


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


def claim_is_allowed(listing) -> bool:
    """True when a draft asserting a recent price drop would pass
    validation for this listing."""
    try:
        validate_draft(CLAIM, collect_facts(listing))
        return True
    except DraftRejected:
        return False


# --- the regression itself -------------------------------------------

def test_no_price_history_never_permits_a_drop_claim():
    for history in ([], None, hist(15000.0)):
        listing = dict(BASE, price_history=history)
        assert claim_is_allowed(listing) is False


def test_the_substring_trap_cannot_return_by_any_route():
    """The original bug read a claim out of the SCORER'S PROSE. Assert
    both halves: no scorer reason for a no-drop listing mentions a drop at
    all, and the reasons are not an input to the decision anyway, so the
    claim is rejected regardless."""
    drop_reasons = set()
    fixtures = [
        dict(BASE, price_history=[]),                       # no history
        dict(BASE, price_history=hist(15000.0)),            # initial only
        dict(BASE, price_history=hist(15000.0, 16000.0)),   # a RISE
        dict(BASE, price_history=hist(15000.0, 16000.0, 17000.0)),
    ]
    for listing in fixtures:
        _, reasons = compute_score(listing)
        drop_reasons.update(r for r in reasons if "drop" in r.lower())
        assert claim_is_allowed(listing) is False, (
            f"drop claim permitted for history={listing['price_history']}"
        )

    # The recruitment model emits no drop-flavoured string at all for a
    # listing that never dropped — a stronger guarantee than the original
    # test enforced, so assert it directly.
    assert drop_reasons == set(), (
        f"a no-drop listing produced drop-flavoured reasons: {drop_reasons}"
    )


def test_score_reasons_are_not_an_input_to_the_claim():
    """Belt and braces: a listing with no history, validated directly. The
    claim is rejected because the history says so — the reason strings
    were never consulted by anything."""
    listing = dict(BASE, price_history=[])
    facts = collect_facts(listing)
    assert "price_recently_reduced" not in facts
    assert "price_reduced_previously" not in facts
    with pytest.raises(DraftRejected, match="price changed"):
        validate_draft(CLAIM, facts)


def test_a_price_rise_never_permits_a_drop_claim():
    assert claim_is_allowed(dict(BASE, price_history=hist(15000.0, 18000.0))) is False


# --- the claim IS permitted when it is true --------------------------

def test_a_genuine_recent_drop_permits_the_claim():
    """The guard must not simply ban the words. A real reduction is a
    legitimate and useful thing to say to a seller."""
    listing = dict(BASE, price_history=hist(18000.0, 15000.0))
    assert collect_facts(listing)["price_recently_reduced"] is True
    assert claim_is_allowed(listing) is True


def test_drop_then_rise_does_not_permit_a_recent_drop_claim():
    """Price fell, then rose again. It did drop historically, but saying
    'recently dropped' to the seller would now be wrong."""
    listing = dict(BASE, price_history=hist(18000.0, 15000.0, 17000.0))
    assert has_any_price_drop(listing) is True      # it did, once
    assert has_recent_price_drop(listing) is False  # but not most recently
    facts = collect_facts(listing)
    assert "price_recently_reduced" not in facts
    assert facts["price_reduced_previously"] is True
    assert claim_is_allowed(listing) is False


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
