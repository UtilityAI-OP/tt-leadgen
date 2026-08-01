"""
Listing lifecycle: how a listing becomes inactive.

Deactivation happens ONLY on an authoritative signal:
  * Bright Data reports is_sold=True  -> immediate
  * not seen for STALE_AFTER_DAYS     -> time-based aging

absent_count is explicitly NOT a deactivation trigger. The fetch is a
capped discovery slice, so "missing from this scan" is dominated by
sampling, not delisting — at the observed re-match rate a 3-miss rule
would falsely mark ~79% of live listings sold.
"""
import json
from datetime import datetime, timedelta

import pytest

import config
import pipeline
from brightdata_client import BrightDataClient
from pipeline import process_listing, record_absences, age_out_stale
from store import Store


class FakeValuer:
    def valuate(self, make, model, hours, year):
        return {"value": 20000.0, "approx": False}


def raw(listing_id, price="$15000", **kw):
    r = {"id": listing_id, "title": "John Deere 5075E", "price": price,
         "location": "Omaha, NE", "description": "x" * 150, "url": f"u/{listing_id}",
         "image_url": "", "posted_time": "", "category": None}
    r.update(kw)
    return r


# --- normalize_record carries the fields through ---------------------

def test_normalize_record_preserves_is_sold_and_previously_dropped_fields():
    out = BrightDataClient.normalize_record({
        "product_id": "abc", "title": "T", "final_price": 100,
        "location": "Omaha, NE", "url": "u", "is_sold": True,
        "condition": "Used - good", "brand": "John Deere",
        "currency": "USD", "timestamp": "2026-07-24T00:00:00Z",
    })
    assert out["is_sold"] is True
    assert out["condition"] == "Used - good"
    assert out["brand"] == "John Deere"
    assert out["currency"] == "USD"
    assert out["source_timestamp"] == "2026-07-24T00:00:00Z"


def test_normalize_record_missing_is_sold_is_none_not_false():
    """None means 'not reported', which is NOT evidence of a sale."""
    out = BrightDataClient.normalize_record({"product_id": "a", "url": "u"})
    assert out["is_sold"] is None


# --- is_sold deactivates; live does not ------------------------------

def test_sold_listing_is_deactivated(tmp_path, capsys):
    store = Store(data_dir=str(tmp_path))
    result = process_listing(raw("sold1", is_sold=True), store, FakeValuer())
    assert result is not None
    listing, is_new_or_changed = result
    assert store.get_listing("sold1")["active"] is False
    assert is_new_or_changed is False, "a sold listing must not be scored/alerted"
    assert "reported sold" in capsys.readouterr().out


def test_live_listing_is_not_deactivated(tmp_path):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("live1", is_sold=False), store, FakeValuer())
    assert store.get_listing("live1")["active"] is True


def test_unreported_is_sold_does_not_deactivate(tmp_path):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("unknown1"), store, FakeValuer())  # is_sold absent
    assert store.get_listing("unknown1")["active"] is True


def test_listing_sold_later_at_the_same_price_is_still_detected(tmp_path):
    """A sale normally leaves the price unchanged, so it arrives down
    save_listing's 'unchanged' branch. is_sold must be refreshed there."""
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("s2", is_sold=False), store, FakeValuer())
    assert store.get_listing("s2")["active"] is True

    # Same price, now sold.
    process_listing(raw("s2", is_sold=True), store, FakeValuer())
    assert store.get_listing("s2")["is_sold"] is True
    assert store.get_listing("s2")["active"] is False


# --- seen_ids come from the PRE-filter fetch -------------------------

def test_absence_uses_prefilter_fetch_so_repricing_is_not_a_delisting(tmp_path):
    """A listing repriced out of the $5k-$70k band is still in the fetch.
    It must NOT be counted absent."""
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("r1", price="$15000"), store, FakeValuer())

    # Next scan: still present, but now priced above the configured max.
    prefilter = [raw("r1", price="$95000")]
    postfilter = [r for r in prefilter
                  if config.price_within(r["price"], 5000, 70000)]
    assert postfilter == [], "fixture must actually be filtered out"

    assert record_absences(store, prefilter) == 0, "present in fetch -> not absent"
    assert store.get_listing("r1")["absent_count"] == 0

    # Using the post-filter list would wrongly count it absent — the bug.
    assert record_absences(store, postfilter) == 1


def test_absence_increments_only_for_genuinely_missing_listings(tmp_path):
    store = Store(data_dir=str(tmp_path))
    for i in ("a", "b", "c"):
        process_listing(raw(i), store, FakeValuer())

    assert record_absences(store, [raw("a")]) == 2
    assert store.get_listing("a")["absent_count"] == 0
    assert store.get_listing("b")["absent_count"] == 1
    assert store.get_listing("c")["absent_count"] == 1


def test_a_sighting_resets_the_absent_counter(tmp_path):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("z"), store, FakeValuer())
    record_absences(store, [])
    record_absences(store, [])
    assert store.get_listing("z")["absent_count"] == 2

    process_listing(raw("z"), store, FakeValuer())  # seen again
    assert store.get_listing("z")["absent_count"] == 0


# --- absent_count NEVER deactivates ----------------------------------

@pytest.mark.parametrize("misses", [1, 3, 10, 50])
def test_absent_count_never_deactivates_however_high(tmp_path, misses):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("survivor"), store, FakeValuer())
    for _ in range(misses):
        record_absences(store, [])

    listing = store.get_listing("survivor")
    assert listing["absent_count"] == misses
    assert listing["active"] is True, "absence must never imply sold"


# --- time-based aging -------------------------------------------------

def test_aging_is_off_while_geo_targeting_is_unresolved():
    assert config.ENABLE_STALE_AGING is False
    assert config.STALE_AFTER_DAYS == 60


def test_aging_is_a_noop_when_disabled(tmp_path, monkeypatch):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("old"), store, FakeValuer())
    _backdate(store, "old", days=999)

    monkeypatch.setattr(pipeline, "ENABLE_STALE_AGING", False)
    assert age_out_stale(store) == 0
    assert store.get_listing("old")["active"] is True


def test_aging_deactivates_only_listings_past_the_cutoff(tmp_path, monkeypatch):
    store = Store(data_dir=str(tmp_path))
    for i in ("fresh", "stale"):
        process_listing(raw(i), store, FakeValuer())
    _backdate(store, "stale", days=90)
    _backdate(store, "fresh", days=10)

    monkeypatch.setattr(pipeline, "ENABLE_STALE_AGING", True)
    assert age_out_stale(store, stale_after_days=60) == 1
    assert store.get_listing("stale")["active"] is False
    assert store.get_listing("fresh")["active"] is True


def test_aging_ignores_missing_or_unparseable_last_seen(tmp_path, monkeypatch):
    store = Store(data_dir=str(tmp_path))
    process_listing(raw("bad"), store, FakeValuer())
    _set(store, "bad", "last_seen", "not-a-date")
    process_listing(raw("none"), store, FakeValuer())
    _set(store, "none", "last_seen", None)

    monkeypatch.setattr(pipeline, "ENABLE_STALE_AGING", True)
    assert age_out_stale(store, stale_after_days=1) == 0
    assert store.get_listing("bad")["active"] is True
    assert store.get_listing("none")["active"] is True


# --- helpers ----------------------------------------------------------

def _set(store, listing_id, key, value):
    path = store.listings_file if hasattr(store, "listings_file") else None
    data = store._read_listings()
    for r in data:
        if r["id"] == listing_id:
            r[key] = value
    store._write_listings(data)


def _backdate(store, listing_id, days):
    _set(store, listing_id, "last_seen",
         (datetime.now() - timedelta(days=days)).isoformat())
