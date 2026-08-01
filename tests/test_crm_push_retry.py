"""
The alerted_at / crm_pushed_at split.

One boolean used to cover two unrelated facts — "we alerted a human about
this" and "we pushed this to the CRM". That conflation meant a failed Odoo
push either blocked the alert or, on retry, re-pinged a seller we had
already contacted. These tests pin the two flags apart:

  - a failed push leaves crm_pushed_at unset, so the next scan retries it
  - the retry does NOT re-alert (alerted_at is already set and untouched)
  - only a real Odoo record id sets crm_pushed_at; the JSON-export
    fallback does not count as a successful push
"""
import xmlrpc.client

from odoo_client import OdooClient
from store import Store

from test_odoo_client import FakeTransport, LISTING


def make_store(tmp_path):
    return Store(data_dir=str(tmp_path))


def make_client(tmp_path, responder):
    client = OdooClient(
        odoo_url="https://odoo.invalid", db="testdb", username="tester",
        api_key="test-key-not-a-real-secret", timeout=5,
        stage_id=1,   # required: see OdooClient.assert_stage_ok
    )
    client.export_file = str(tmp_path / "odoo_export.json")
    client._transport_for = lambda url: FakeTransport(responder)
    return client


def test_flags_are_independent(tmp_path):
    store = make_store(tmp_path)
    store.save_listing(dict(LISTING))
    lid = LISTING["id"]

    assert store.is_alerted(lid) is False
    assert store.is_crm_pushed(lid) is False

    store.mark_alerted(lid, 88, "draft text")
    assert store.is_alerted(lid) is True
    # Alerting must NOT imply a CRM push.
    assert store.is_crm_pushed(lid) is False

    store.mark_crm_pushed(lid, 4242)
    assert store.is_crm_pushed(lid) is True
    rec = store.get_listing(lid)
    assert rec["crm_record_id"] == 4242
    assert rec["crm_pushed_at"] and rec["alerted_at"]


def test_failed_push_retries_next_scan_without_realerting(tmp_path):
    """The core regression: push fails on scan 1, succeeds on scan 2, and
    the seller is alerted exactly once."""
    store = make_store(tmp_path)
    store.save_listing(dict(LISTING))
    lid = LISTING["id"]

    alerts_sent = []

    def scan(client):
        """Mirrors main.py's alert/push branch."""
        if not store.is_alerted(lid):
            alerts_sent.append(lid)
            store.mark_alerted(lid, 88, "draft text")
        if not store.is_crm_pushed(lid):
            record_id = client.push_lead(store.get_listing(lid), 88, "draft text")
            if record_id:
                store.mark_crm_pushed(lid, record_id)

    # --- scan 1: Odoo rejects the create ---
    def rejecting(handler, method, params):
        if method == "authenticate":
            return 7
        raise xmlrpc.client.Fault(2, "ValidationError: nope")

    scan(make_client(tmp_path, rejecting))
    assert alerts_sent == [lid]                    # alerted once
    assert store.is_alerted(lid) is True
    assert store.is_crm_pushed(lid) is False       # NOT marked pushed
    alerted_at_after_scan1 = store.get_listing(lid)["alerted_at"]

    # --- scan 2: Odoo accepts ---
    def accepting(handler, method, params):
        return 7 if method == "authenticate" else 9001

    scan(make_client(tmp_path, accepting))
    assert alerts_sent == [lid]                    # STILL once — no re-alert
    assert store.is_crm_pushed(lid) is True
    rec = store.get_listing(lid)
    assert rec["crm_record_id"] == 9001
    assert rec["alerted_at"] == alerted_at_after_scan1  # untouched

    # --- scan 3: already pushed, so no further Odoo call at all ---
    def exploding(handler, method, params):
        raise AssertionError("must not call Odoo again once pushed")

    scan(make_client(tmp_path, exploding))
    assert alerts_sent == [lid]


def test_json_fallback_does_not_count_as_a_push(tmp_path):
    """The export fallback preserves the lead but is not a CRM push —
    crm_pushed_at must stay unset so the retry still happens."""
    store = make_store(tmp_path)
    store.save_listing(dict(LISTING))
    lid = LISTING["id"]

    def auth_fails(handler, method, params):
        return False

    client = make_client(tmp_path, auth_fails)
    record_id = client.push_lead(store.get_listing(lid), 88, "d")

    assert record_id is None
    assert (tmp_path / "odoo_export.json").exists()   # lead preserved
    assert store.is_crm_pushed(lid) is False          # but not marked pushed
