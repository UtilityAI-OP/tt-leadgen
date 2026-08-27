"""
THE RULE: no data-source failure renders as a blank field.

The defect these tests pin was not that valuations and photos were
missing — it was that four different reasons for a missing valuation,
and four different reasons for a missing photo, all reached the operator
as the same empty cell. Nobody could tell an unset API key from a
machine IronValue has never seen, or an expired photo URL from a listing
that never had a photo.

Every test here asserts the same shape: given a listing in some
particular broken state, the UI layer produces a NAMED state and a
sentence, never a null and never an empty string.

Also pinned here: image_cache never fabricates, and the valuation layer
never invents a number in any branch. A previous version of
ironvalue_client generated market values from a hand-typed brand table
and quoted them to sellers under IronValue's trademark; 19 leads were
one step from going out with invented figures.
"""
import os

import pytest

import image_cache
import ironvalue_client
from store import Store


# --- valuations -------------------------------------------------------

def test_no_api_key_says_not_configured_not_blank():
    listing = {"make": "John Deere", "model": "4450", "year": 1985}
    state = ironvalue_client.listing_valuation_state(listing, configured=False)
    assert state["state"] == ironvalue_client.NOT_CONFIGURED
    assert state["estimate"] is None
    assert "not configured" in state["message"].lower()


def test_missing_facts_says_which_facts_are_missing():
    listing = {"make": "Kubota"}  # no model, no year
    state = ironvalue_client.listing_valuation_state(listing, configured=True)
    assert state["state"] == ironvalue_client.INSUFFICIENT_DATA
    assert "model" in state["message"] and "year" in state["message"]


def test_a_failed_lookup_is_distinguishable_from_no_comparables():
    base = {"make": "Fendt", "model": "930", "year": 2012}
    failed = ironvalue_client.listing_valuation_state(
        dict(base, ironvalue_status=ironvalue_client.LOOKUP_FAILED),
        configured=True)
    none_found = ironvalue_client.listing_valuation_state(
        dict(base, ironvalue_status=ironvalue_client.NO_COMPARABLES),
        configured=True)

    assert failed["state"] != none_found["state"]
    assert failed["message"] != none_found["message"]
    # A fault must read as a fault, not as an absence of data.
    assert "fault" in failed["message"].lower()


def test_a_real_estimate_is_passed_through_untouched():
    listing = {"make": "Case IH", "model": "MX240", "year": 2001,
               "ironvalue": {"estimate": 41250.0, "low": 38000, "high": 44000}}
    state = ironvalue_client.listing_valuation_state(listing, configured=True)
    assert state["state"] == ironvalue_client.OK
    assert state["estimate"] == 41250.0


@pytest.mark.parametrize("listing", [
    {},
    {"make": "John Deere"},
    {"make": "John Deere", "model": "4450", "year": 1985},
    {"make": "X", "model": "Y", "year": 1, "ironvalue": None},
    {"make": "X", "model": "Y", "year": 1, "ironvalue": {}},
    {"make": "X", "model": "Y", "year": 1, "ironvalue": {"estimate": None}},
    {"ironvalue_status": ironvalue_client.LOOKUP_FAILED},
    {"ironvalue_status": ironvalue_client.NO_COMPARABLES},
])
def test_no_branch_ever_invents_a_number(listing):
    """The one rule that matters most in this module. Whatever the
    input, a listing without a real IronValue estimate comes back with
    estimate=None — never a default, a fallback, or anything derived
    from price, brand or age."""
    for configured in (True, False):
        state = ironvalue_client.listing_valuation_state(
            dict(listing), configured=configured)
        if state["state"] != ironvalue_client.OK:
            assert state["estimate"] is None
            assert state["message"], "a missing valuation must explain itself"


def test_every_valuation_state_has_a_nonempty_message():
    """A state with no sentence attached is a blank cell with extra
    steps."""
    cases = [
        ({"make": "A", "model": "B", "year": 1}, False),
        ({}, True),
        ({"ironvalue_status": ironvalue_client.LOOKUP_FAILED}, True),
        ({"ironvalue_status": ironvalue_client.NO_COMPARABLES}, True),
        ({"make": "A", "model": "B", "year": 1}, True),
    ]
    for listing, configured in cases:
        state = ironvalue_client.listing_valuation_state(listing, configured)
        assert state["message"].strip(), state


# --- the outcome plumbing --------------------------------------------

def test_outcome_reports_not_configured_without_calling_out(monkeypatch):
    monkeypatch.setattr(ironvalue_client.settings, "get", lambda k: None)

    def explode(*a, **kw):  # pragma: no cover - must not be reached
        raise AssertionError("no HTTP call may be made when unconfigured")

    monkeypatch.setattr(ironvalue_client.requests, "post", explode)
    outcome = ironvalue_client.IronValueClient().get_valuation_outcome(
        {"make": "A", "model": "B", "year": 2000})
    assert outcome["status"] == ironvalue_client.NOT_CONFIGURED
    assert outcome["response"] is None


def test_outcome_reports_insufficient_data_without_calling_out(monkeypatch):
    monkeypatch.setattr(ironvalue_client.settings, "get", lambda k: "set")

    def explode(*a, **kw):  # pragma: no cover - must not be reached
        raise AssertionError("no HTTP call may be made with nothing to ask")

    monkeypatch.setattr(ironvalue_client.requests, "post", explode)
    outcome = ironvalue_client.IronValueClient().get_valuation_outcome(
        {"make": "A"})
    assert outcome["status"] == ironvalue_client.INSUFFICIENT_DATA


def test_a_200_with_no_estimate_is_no_comparables_not_a_number(monkeypatch):
    """IronValue answering without an estimate means it has nothing. It
    does not license us to supply one."""
    monkeypatch.setattr(ironvalue_client.settings, "get", lambda k: "https://x")

    class Resp:
        status_code = 200
        ok = True
        text = "{}"

        def json(self):
            return {"note": "no comps"}

    monkeypatch.setattr(ironvalue_client.requests, "post", lambda *a, **kw: Resp())
    outcome = ironvalue_client.IronValueClient().get_valuation_outcome(
        {"make": "A", "model": "B", "year": 2000})
    assert outcome["status"] == ironvalue_client.NO_COMPARABLES


def test_get_valuation_still_collapses_everything_to_none(monkeypatch):
    """scoring.py's entry point is unchanged: it does not care why."""
    monkeypatch.setattr(ironvalue_client.settings, "get", lambda k: None)
    assert ironvalue_client.IronValueClient().get_valuation({}) is None


# --- photos -----------------------------------------------------------

def test_a_listing_with_no_photo_says_so():
    state = image_cache.listing_image_state({"image_urls": [], "image_url": ""})
    assert state["state"] == image_cache.NO_SOURCE
    assert state["ids"] == []
    assert "without photos" in state["message"]


def test_an_expired_photo_says_expired_not_nothing():
    state = image_cache.listing_image_state({
        "image_url": "https://scontent.fcix4-2.fna.fbcdn.net/v/t39/x.jpg?oe=68A0",
        "image_status": image_cache.SOURCE_GONE,
    })
    assert state["state"] == image_cache.SOURCE_GONE
    assert "expired" in state["message"].lower()


def test_a_pre_cache_listing_says_it_has_not_been_copied_yet():
    """The 431 listings in the delivered store are all in this state:
    they hold an fbcdn URL and no copy, because photo caching did not
    exist when they were stored."""
    state = image_cache.listing_image_state({
        "image_url": "https://scontent.xx.fbcdn.net/v/t39/x.jpg?oe=68A0"})
    assert state["state"] == image_cache.NOT_FETCHED
    assert "next scan" in state["message"]


def test_every_photo_state_without_an_image_carries_a_message():
    cases = [
        {},
        {"image_url": "https://x/y.jpg"},
        {"image_url": "https://x/y.jpg", "image_status": image_cache.SOURCE_GONE},
        {"image_url": "https://x/y.jpg", "image_status": image_cache.FETCH_FAILED},
        {"image_url": "https://x/y.jpg", "image_status": image_cache.NOT_AN_IMAGE},
        {"image_urls": [], "image_status": image_cache.NO_SOURCE},
    ]
    for listing in cases:
        state = image_cache.listing_image_state(listing)
        assert state["ids"] == []
        assert state["message"].strip(), listing


def test_cache_key_ignores_the_expiry_signature():
    """Facebook re-signs the same photo on every scrape. Keying on the
    full URL would re-download identical bytes every scan and never hit
    cache."""
    base = "https://scontent.xx.fbcdn.net/v/t39.84726-6/746729905_n.jpg"
    assert (image_cache.cache_key(base + "?oh=aaa&oe=68A5F1C0&ccb=1-7")
            == image_cache.cache_key(base + "?oh=zzz&oe=68C13340&ccb=1-9"))


def test_a_cache_id_from_a_url_cannot_escape_the_image_directory():
    """`cache_id` arrives off an HTTP route."""
    for hostile in ("../../.env", "..%2f.env", "/etc/passwd", "abc.jpg",
                    "", None, "a" * 40 + ".exe"):
        assert image_cache.path_for_id(hostile) is None


def test_a_wellformed_cache_id_resolves_inside_the_image_directory():
    cache_id = "a" * 40 + ".jpg"
    path = image_cache.path_for_id(cache_id)
    assert path is not None
    assert os.path.dirname(os.path.abspath(path)) == os.path.abspath(
        image_cache.IMAGE_DIR)


def test_more_than_one_photo_is_kept(tmp_path):
    """Capture used to discard everything but images[0], throwing away
    ~4.5 photos per listing."""
    store = Store(data_dir=str(tmp_path))
    urls = [f"https://scontent.xx.fbcdn.net/v/t39/{i}.jpg" for i in range(4)]
    store.save_listing({"id": "L1", "title": "t", "price": "$10000",
                        "image_url": urls[0], "image_urls": urls})
    assert store.get_listing("L1")["image_urls"] == urls
    assert image_cache.source_urls(store.get_listing("L1")) == urls


def test_a_rescrape_does_not_wipe_photos_we_already_copied(tmp_path):
    """`cached_images` is ours, not the provider's. A re-save brings
    fresh signed source URLs; it must not blank the copies we hold."""
    store = Store(data_dir=str(tmp_path))
    store.save_listing({"id": "L1", "title": "t", "price": "$10000",
                        "image_url": "https://x/a.jpg"})
    store.update_images("L1", ["b" * 40 + ".jpg"], image_cache.CACHED)

    store.save_listing({"id": "L1", "title": "t", "price": "$11000",
                        "image_url": "https://x/a-resigned.jpg"})
    after = store.get_listing("L1")
    assert after["cached_images"] == ["b" * 40 + ".jpg"]
    assert after["image_status"] == image_cache.CACHED


def test_prefetch_records_a_reason_when_nothing_could_be_copied(monkeypatch):
    """A photo we cannot copy must not abort the scan, and must not
    vanish silently either."""
    monkeypatch.setattr(image_cache, "fetch_and_store",
                        lambda url: (None, image_cache.SOURCE_GONE))
    result = image_cache.prefetch_listing(
        {"id": "L1", "image_urls": ["https://x/a.jpg", "https://x/b.jpg"]},
        logger=lambda msg: None)
    assert result["cached_images"] == []
    assert result["image_status"] == image_cache.SOURCE_GONE
