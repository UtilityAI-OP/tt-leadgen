"""Seller exclusion must apply to what the OPERATOR SEES.

The client asked to "exclude certain users from the search results". The
filter was implemented on GET /api/listings/workable — an endpoint the
dashboard never calls. loadData() fetches /data/listings.json, which had
no filter, so an admin could exclude a seller and keep seeing every
listing they had posted on every 15-second poll.

The matching itself was also wrong: a bidirectional substring test
against the DESCRIPTION meant excluding "Kyle" dropped every listing
whose prose mentioned "kyle".
"""
import json
import os

import pytest

import admin_config
import dashboard


@pytest.fixture
def api(tmp_path, monkeypatch):
    """A logged-in admin against a store of three known listings."""
    rows = [
        {"id": "L1", "title": "JD 4450", "active": True,
         "seller_name": "Bob's Equipment LLC",
         "description": "Great tractor. Ask for Kyle at the yard."},
        {"id": "L2", "title": "Kubota M7060", "active": True,
         "seller_name": "Honest Al",
         "description": "No connection to Bob's Equipment LLC whatsoever."},
        {"id": "L3", "title": "Case IH 7120", "active": True,
         "description": "Seller name not captured on this record."},
    ]
    listings_file = tmp_path / "listings.json"
    listings_file.write_text(json.dumps(rows))
    monkeypatch.setattr(dashboard, "DATA_FILE", str(listings_file))

    cfg = admin_config.AdminConfigStore(data_dir=str(tmp_path))
    monkeypatch.setattr(dashboard, "_admin_config", cfg)
    # set_store mutates module state; restore it below so this fixture
    # cannot leak an excluded-seller list into the rest of the suite.
    previous = admin_config.store()
    admin_config.set_store(cfg)

    from fastapi.testclient import TestClient
    users = dashboard._users
    if users.by_username("excladm") is None:
        users.create("excladm", "correct-horse-battery", role="admin")
    client = TestClient(dashboard.app, follow_redirects=False)
    client.post("/login", data={"username": "excladm",
                                "password": "correct-horse-battery"})
    yield client
    admin_config.set_store(previous)


def _ids(payload):
    return {row["id"] for row in payload}


def test_the_route_the_ui_loads_applies_the_exclusion(api):
    """THE REGRESSION. loadData() fetches /data/listings.json."""
    assert _ids(api.get("/data/listings.json").json()) == {"L1", "L2", "L3"}
    api.post("/api/excluded-sellers", json={"sellers": ["Bob's Equipment LLC"]})
    assert _ids(api.get("/data/listings.json").json()) == {"L2", "L3"}


def test_excluding_a_name_does_not_drop_listings_that_merely_mention_it(api):
    """Excluding "Kyle" must not nuke every listing whose prose says kyle.

    L1's description says "Ask for Kyle"; its seller is Bob's Equipment.
    Excluding Kyle must remove nothing.
    """
    api.post("/api/excluded-sellers", json={"sellers": ["Kyle"]})
    assert _ids(api.get("/data/listings.json").json()) == {"L1", "L2", "L3"}


def test_a_description_mentioning_the_excluded_seller_is_kept(api):
    """L2 names Bob's Equipment in prose but is posted by Honest Al."""
    api.post("/api/excluded-sellers", json={"sellers": ["Bob's Equipment LLC"]})
    assert "L2" in _ids(api.get("/data/listings.json").json())


def test_matching_is_whole_name_not_substring(api):
    """A short entry must not match a longer seller name."""
    api.post("/api/excluded-sellers", json={"sellers": ["Bob"]})
    assert _ids(api.get("/data/listings.json").json()) == {"L1", "L2", "L3"}


def test_matching_is_case_and_whitespace_insensitive(api):
    api.post("/api/excluded-sellers",
             json={"sellers": ["  bob's   equipment llc "]})
    assert _ids(api.get("/data/listings.json").json()) == {"L2", "L3"}


def test_a_record_with_no_seller_name_is_never_excluded(api):
    """seller_name is unpopulated on the delivered snapshot: exclude
    nothing there rather than guessing from prose."""
    api.post("/api/excluded-sellers", json={"sellers": ["", "   "]})
    assert _ids(api.get("/data/listings.json").json()) == {"L1", "L2", "L3"}


def test_workable_endpoint_still_applies_it_too(api):
    api.post("/api/excluded-sellers", json={"sellers": ["Bob's Equipment LLC"]})
    got = api.get("/api/listings/workable").json()
    assert "L1" not in {r["id"] for r in got["listings"]}


# --- the matcher itself ----------------------------------------------

def test_normalise_seller_folds_case_and_whitespace():
    assert dashboard.normalise_seller("  Bob's   Equipment ") == "bob's equipment"
    assert dashboard.normalise_seller(None) == ""
    assert dashboard.normalise_seller("") == ""


def test_is_seller_excluded_needs_a_whole_match():
    excluded = {"honest al"}
    assert dashboard._is_seller_excluded({"seller_name": "Honest Al"}, excluded)
    assert not dashboard._is_seller_excluded({"seller_name": "Honest Alan"}, excluded)
    assert not dashboard._is_seller_excluded({"seller_name": "Al"}, excluded)
    assert not dashboard._is_seller_excluded({"description": "honest al"}, excluded)
    assert not dashboard._is_seller_excluded({}, excluded)
