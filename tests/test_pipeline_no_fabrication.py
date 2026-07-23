"""End-to-end regression: no brand -> stored valuation is None (never a
fabricated price*1.2), and the listing still gets a neutral score.
(audit claim 1 + 2c). Uses tmp_path — never touches the real data/ store."""
from store import Store
from ironvalue_client import IronValueClient
from pipeline import process_listing


def test_unbranded_listing_stores_none_valuation(tmp_path):
    store = Store(data_dir=str(tmp_path))
    valuer = IronValueClient()
    raw = {
        "id": "nobrand1",
        "title": "Mystery machine, runs good",  # no recognizable brand
        "description": "selling as-is",
        "price": "$12,000",
    }

    result = process_listing(raw, store, valuer, telegram=None)
    assert result is not None
    listing, _ = result

    # The core fix: no brand -> no fabricated number.
    assert listing["valuation"] is None
    # But it still scored (neutrally), not skipped.
    assert listing["score"] is not None
    assert "Valuation unavailable" in " ".join(listing["score_reasons"])


def test_branded_listing_gets_real_valuation(tmp_path):
    store = Store(data_dir=str(tmp_path))
    valuer = IronValueClient()
    raw = {
        "id": "jd1",
        "title": "John Deere 4450 tractor 1985",
        "description": "4200 hours, runs great",
        "price": "$18,500",
    }

    listing, _ = process_listing(raw, store, valuer, telegram=None)
    assert listing["valuation"] is not None
    assert listing["valuation"]["make"] == "John Deere"
    assert listing["valuation"]["value"] > 0
