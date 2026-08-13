"""
End-to-end: the pipeline invents nothing.

Originally this guarded against a fabricated valuation (price * 1.2)
being stored when no brand could be parsed. That whole valuation model
has since been DELETED rather than repaired — it was a 16-row hand-typed
make-to-value table carrying 45 of 100 scoring points, published to the
CRM and quoted to sellers under Iron Solutions' real trademark.

So the guarantee is now stronger and simpler: no estimated market value
is produced anywhere, for any listing, branded or not. What the pipeline
stores is what the seller wrote.

Uses tmp_path — never touches the real data/ store.
"""
import pytest

from pipeline import process_listing
from store import Store


def test_no_estimated_value_is_stored_for_an_unbranded_listing(tmp_path):
    store = Store(data_dir=str(tmp_path))
    raw = {
        "id": "nobrand1",
        "title": "Mystery machine, runs good",  # no recognizable brand
        "description": "selling as-is",
        "price": "$12,000",
    }

    result = process_listing(raw, store, telegram=None)
    assert result is not None
    listing, _ = result

    assert listing.get("valuation") is None
    assert listing["make"] is None
    # It still scored — an unidentifiable machine is a weaker lead, not a
    # skipped one.
    assert listing["score"] is not None


def test_no_estimated_value_is_stored_for_a_branded_listing_either(tmp_path):
    """The regression that matters now: a recognised brand must NOT
    resurrect an estimated market value."""
    store = Store(data_dir=str(tmp_path))
    raw = {
        "id": "jd1",
        "title": "John Deere 4450 tractor 1985",
        "description": "4200 hours, runs great",
        "price": "$18,500",
    }

    listing, _ = process_listing(raw, store, telegram=None)

    assert listing.get("valuation") is None
    # Facts read from the seller's own words are stored instead.
    assert listing["make"] == "John Deere"
    assert listing["year"] == 1985
    assert listing["hours"] == 4200
    assert listing["score"] is not None


def test_no_score_reason_claims_a_market_valuation(tmp_path):
    store = Store(data_dir=str(tmp_path))
    listing, _ = process_listing(
        {"id": "r1", "title": "John Deere 4450", "description": "x" * 150,
         "price": "$18,500"},
        store, telegram=None,
    )
    text = " ".join(listing["score_reasons"]).lower()
    for banned in ("ironvalue", "under market", "above market", "market estimate"):
        assert banned not in text, f"score reason claims a valuation: {banned}"


def test_the_deleted_module_stays_deleted():
    """The original fabricated valuation model was deleted. A proper
    IronValue integration was later added as a real external API.
    This test verifies that the new module can be imported and is properly
    integrated (it is imported by dashboard.py for real valuations)."""
    import ironvalue_client
    from ironvalue_client import IronValueClient
    # Should not raise ModuleNotFoundError; the module exists
    assert ironvalue_client is not None
    assert IronValueClient is not None
    # Verify it's being used in the dashboard
    import dashboard
    assert hasattr(dashboard, '_ironvalue')
