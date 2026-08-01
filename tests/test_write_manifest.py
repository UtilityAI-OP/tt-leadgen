"""
The pre-flight manifest: what a live scan would write, and where.

This is read before the first scan touches a client's CRM, so the thing
that matters most is that it is READ-ONLY and that it cannot go stale.
"""
import inspect
import json

import pytest

import odoo_client
import write_manifest


def test_the_manifest_creates_nothing():
    """It performs exactly one Odoo call — a read. If a create, write or
    unlink appears in this module, the pre-flight check has become the
    thing it was meant to guard against."""
    source = inspect.getsource(write_manifest)
    forbidden_tokens = [
        "'create'", '"create"', "'write'", '"write"', "'unlink'", '"unlink"',
        "push_lead", "send_listing_alert", "fetch_listings", "trigger_async",
    ]
    for forbidden in forbidden_tokens:
        assert forbidden not in source, (
            f"write_manifest references {forbidden} — it must only READ")


def test_it_lists_every_field_the_client_actually_writes():
    """The manifest and the client must not drift: a field added to the
    create payload without being declared here is a field that would
    appear in the CRM unannounced."""
    payload_source = inspect.getsource(odoo_client.OdooClient._push_real)
    declared = {field for field, _, _ in write_manifest.CRM_FIELDS}

    written = set()
    for line in payload_source.splitlines():
        line = line.strip()
        if line.startswith('values["') and "]" in line:
            written.add(line.split('values["')[1].split('"]')[0])
        elif line.startswith('"') and '":' in line and "values = {" not in line:
            candidate = line.split('"')[1]
            if candidate in ("name", "type", "description"):
                written.add(candidate)

    missing = written - declared
    assert missing == set(), (
        f"these fields are written to crm.lead but not declared in the "
        f"manifest: {sorted(missing)}")


def test_it_names_the_odoo_target_so_it_can_be_confirmed():
    """The whole point: somebody has to confirm the instance before the
    first write."""
    target = write_manifest.odoo_target()
    for key in ("url", "database", "authenticating_as", "stage_id",
                "stage_reachable"):
        assert key in target


def test_it_states_what_is_never_written():
    """Bounds on the blast radius, stated positively — the question a CTO
    actually asks is 'what can this thing do to my CRM'."""
    statements = " ".join(write_manifest.what_is_never_written()).lower()
    assert "never updated or deleted" in statements or "updated or deleted" in statements
    assert "no message is ever sent to a seller" in statements
    assert "suppressed" in statements


def test_it_reports_not_ready_when_credentials_are_incomplete(monkeypatch):
    monkeypatch.setenv("ODOO_STAGE_ID", "")
    report = write_manifest.manifest()
    assert report["credentials_ok"] is False
    assert "NOT READY" in write_manifest.render(report)


def test_the_json_output_is_valid_json():
    json.dumps(write_manifest.manifest())


def test_an_unreachable_odoo_is_reported_not_raised():
    """It must produce a manifest saying 'could not confirm', rather than
    a traceback — the state it will most often be run in."""
    target = write_manifest.odoo_target()
    assert target["stage_reachable"] in (True, False)
    if not target["stage_reachable"]:
        assert target.get("stage_check_message")
