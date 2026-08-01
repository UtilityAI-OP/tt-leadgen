"""
Legacy imported records must never produce retroactive outreach.

369 records were bulk-loaded from a Bright Data snapshot and scored
directly, bypassing Store.save_listing. Once the missing schema keys were
backfilled and `active` set to True, they became eligible for the normal
alert path — and 16 of them score >= the threshold. Without suppression
the next scan would alert on all 16 and create 16 Odoo opportunities.

Two independent stamps are needed because alerting and the CRM push are
deliberately decoupled (a failed push retries without re-alerting), so
`alerted=True` alone does not gate the push.
"""
import json

import main
from store import Store

LEGACY = {
    "id": "legacy1", "title": "John Deere 5075E", "price": 15000.0,
    "description": "x" * 150, "score": 88, "score_reasons": [],
    "valuation": {"value": 20000.0}, "active": True,
    "alerted": True, "alert_suppressed": "legacy import",
    "crm_push_suppressed": "legacy import",
    "imported": True, "import_source": "bulk import from snapshot",
    "price_history": [{"old_price": None, "new_price": 15000.0,
                       "timestamp": "t0", "changed_from": None,
                       "backfilled": True}],
    "absent_count": 0, "followup_alerted": False, "telegram_alerted": False,
    "category": None, "first_seen": "2026-07-01T00:00:00",
    "last_seen": "2026-07-01T00:00:00", "url": "u", "image_url": "",
    "posted_time": "",
}


def test_suppressed_record_is_already_alerted(tmp_path):
    """The alert gate is `not store.is_alerted(id)`, so alerted=True is
    what stops a retroactive Telegram/draft alert."""
    store = Store(data_dir=str(tmp_path))
    path = tmp_path / "listings.json"
    json.dump([LEGACY], open(path, "w"))
    assert store.is_alerted("legacy1") is True


def test_suppression_stamp_is_independent_of_the_crm_flag(tmp_path):
    """The regression this guards: alerted=True does NOT imply the CRM
    push is blocked, because the two flags were split on purpose."""
    store = Store(data_dir=str(tmp_path))
    json.dump([LEGACY], open(tmp_path / "listings.json", "w"))

    listing = store.get_listing("legacy1")
    assert store.is_alerted("legacy1") is True
    # is_crm_pushed is still False — proving alerted alone is not enough...
    assert store.is_crm_pushed("legacy1") is False
    # ...so the separate stamp is what actually blocks the push.
    assert listing.get("crm_push_suppressed") == "legacy import"


def test_push_checks_the_suppression_stamp_before_pushing():
    """The CRM push must consult crm_push_suppressed, not just is_crm_pushed.

    This guard used to read main.run_scan's source, where the push was
    inlined. The push now lives in crm_routing.push_to_crm — shared by the
    CLI scan and the dashboard/pipeline path — so the ordering is asserted
    there instead. Same invariant, one location, and now it protects both
    entry points rather than only the CLI.
    """
    import inspect
    from crm_routing import push_to_crm

    src = inspect.getsource(push_to_crm)
    assert "crm_push_suppressed" in src
    idx_guard = src.index("crm_push_suppressed")
    idx_push = src.index("odoo.push_lead")
    assert idx_guard < idx_push, "suppression must be checked before pushing"


def test_suppression_blocks_the_push_from_both_entry_points(tmp_path):
    """Behavioural counterpart to the source check above: a suppressed
    legacy record must not reach Odoo, whichever path routes it."""
    from crm_routing import push_to_crm
    from store import Store

    store = Store(data_dir=str(tmp_path))
    json.dump([LEGACY], open(tmp_path / "listings.json", "w"))

    class ExplodingOdoo:
        def push_lead(self, *a, **kw):
            raise AssertionError("suppressed record reached Odoo")

    listing = store.get_listing("legacy1")
    assert push_to_crm(listing, 88, "draft", store, ExplodingOdoo()) == "suppressed"
    assert store.is_crm_pushed("legacy1") is False


def test_provenance_is_permanent_and_distinguishable():
    assert LEGACY["imported"] is True
    assert LEGACY["import_source"]
    # A pipeline-produced record carries neither stamp.
    pipeline_record = {"id": "real1", "alerted": False}
    assert not pipeline_record.get("imported")
    assert not pipeline_record.get("alert_suppressed")
    assert not pipeline_record.get("crm_push_suppressed")


def test_backfilled_history_entry_is_marked_and_is_not_a_drop():
    """The seeded initial entry records what the record already stated;
    it must be flagged as backfilled and must not read as a price drop."""
    from scoring import has_any_price_drop, has_recent_price_drop
    assert LEGACY["price_history"][0]["backfilled"] is True
    assert LEGACY["price_history"][0]["old_price"] is None
    assert has_any_price_drop(LEGACY) is False
    assert has_recent_price_drop(LEGACY) is False
    # ...and therefore cannot produce a false drop claim.
    draft = main.Drafter().generate_draft(LEGACY, 88, [])
    assert "price recently dropped" not in draft
