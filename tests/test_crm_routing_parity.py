"""
Both scan entry points must reach the CRM identically.

The defect: the Odoo push existed only in main.py's run_scan. The
dashboard's background refresh and its "Run now" button both go through
pipeline.run_fetch_and_score, which sent Telegram alerts and pushed
nothing. The client uses the dashboard — so in practice nothing reached
their CRM at all, while the CLI path looked fine in testing.

These tests pin the parity so the paths cannot drift apart again.
"""
import json

import pytest

import config
from store import Store
from pipeline import process_listing, run_fetch_and_score
from crm_routing import handle_qualified_listing
from search_config import SearchConfig


def make_config():
    """Targeting is explicit here, as it now must be everywhere — the
    pipeline has no hardcoded search values left to fall back on."""
    return SearchConfig.validated({
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"],
        "keywords": ["tractor"],
        "excluded_keywords": [],
        "price_min": 5000, "price_max": None,
        "score_threshold": 65, "limit_per_input": 10,
        "run_frequency": "daily", "enabled": True,
    })


class RecordingOdoo:
    """Captures push_lead calls instead of talking to Odoo."""

    def __init__(self):
        self.calls = []

    def push_lead(self, listing, score, draft, outreach_status=None, origin=None):
        self.calls.append({
            "listing_id": listing.get("id"),
            "score": score,
            "draft": draft,
            "outreach_status": outreach_status,
            "origin": origin,
        })
        return 4242 + len(self.calls)


class FixedDrafter:
    """Deterministic stand-in for Drafter — draft text is not what
    these tests are about, routing is."""

    def generate_draft(self, listing, score, reasons):
        return f"draft for {listing.get('id')}"


class FakeProvider:
    def __init__(self, records):
        self.records = records

    def fetch_listings(self, keyword, limit=10, extra_input=None, stop_check=None):
        return list(self.records)


def qualifying_listing(listing_id="parity1"):
    """A record that clears SCORE_THRESHOLD once scored.

    Under the recruitment model a lead qualifies on the premium it would
    earn, so this is a six-figure machine rather than the $18k tractor it
    used to be — that one now scores 56, correctly, because it would earn
    about $900.
    """
    return {
        "id": listing_id,
        "title": "Case IH Magnum 340 tractor",
        "price": "$140000",
        "description": "2012 Magnum 340, 4463 hours, duals, luxury cab. " + "x" * 150,
        "url": f"https://facebook.com/marketplace/item/{listing_id}",
        "location": "Grand Island, NE",
        "image_url": "",
        "posted_time": "2026-07-20T14:30:00",
        "category": None,
    }


def _run_pipeline_path(tmp_path, records):
    store = Store(data_dir=str(tmp_path))
    odoo = RecordingOdoo()
    run_fetch_and_score(
        FakeProvider(records), store, None,
        telegram=None, odoo=odoo, drafter=FixedDrafter(),
        config=make_config(),
    )
    return store, odoo


def _run_cli_path(tmp_path, records):
    """Mirrors main.run_scan's per-listing handling without its I/O."""
    store = Store(data_dir=str(tmp_path))
    odoo = RecordingOdoo()
    drafter = FixedDrafter()
    for raw in records:
        result = process_listing(raw, store, None, None)
        listing, _ = result
        score = listing.get("score")
        if score >= config.SCORE_THRESHOLD:
            handle_qualified_listing(
                listing, score, listing.get("score_reasons", []),
                store, odoo, drafter, entry_point="main.run_scan",
            )
    return store, odoo


def test_listing_qualifies(tmp_path):
    """Guard the fixture: if this stops clearing threshold, the parity
    tests below would pass vacuously with zero pushes on both sides."""
    store = Store(data_dir=str(tmp_path))
    listing, _ = process_listing(qualifying_listing(), store, None, None)
    assert listing["score"] >= config.SCORE_THRESHOLD


def test_pipeline_path_pushes_to_crm(tmp_path):
    """The core defect: this used to be zero."""
    store, odoo = _run_pipeline_path(tmp_path, [qualifying_listing()])
    assert len(odoo.calls) == 1
    assert odoo.calls[0]["listing_id"] == "parity1"
    assert store.is_crm_pushed("parity1") is True


def test_both_paths_produce_the_same_odoo_writes(tmp_path):
    records = [qualifying_listing()]
    _, cli_odoo = _run_cli_path(tmp_path / "cli", records)
    _, pipe_odoo = _run_pipeline_path(tmp_path / "pipe", records)

    def payload(calls):
        # `origin` is EXPECTED to differ — that is the point of it. The
        # lead content must not.
        return [{k: v for k, v in c.items() if k != "origin"} for c in calls]

    assert payload(cli_odoo.calls) == payload(pipe_odoo.calls)
    assert len(cli_odoo.calls) == 1
    # ...and both are attributable, to different entry points.
    assert "main.run_scan" in cli_odoo.calls[0]["origin"]
    assert "pipeline.process_listing" in pipe_odoo.calls[0]["origin"]


def test_both_paths_agree_on_a_below_threshold_listing(tmp_path):
    """Parity must hold for the negative case too — neither path may push
    a listing that did not clear the gate."""
    weak = qualifying_listing("weak1")
    weak["title"] = "used tractor seat"
    weak["description"] = "small"
    weak["price"] = "$300"

    cli_store, cli_odoo = _run_cli_path(tmp_path / "cli", [weak])
    pipe_store, pipe_odoo = _run_pipeline_path(tmp_path / "pipe", [weak])

    scored = cli_store.get_listing("weak1")
    assert scored["score"] < config.SCORE_THRESHOLD
    assert cli_odoo.calls == pipe_odoo.calls == []


def test_pipeline_path_does_not_push_twice(tmp_path):
    """A second scan over the same listing must not create a duplicate
    opportunity — the crm_pushed stamp gates it on both paths."""
    records = [qualifying_listing()]
    store = Store(data_dir=str(tmp_path))
    odoo = RecordingOdoo()
    for _ in range(2):
        run_fetch_and_score(
            FakeProvider(records), store, None,
            telegram=None, odoo=odoo, drafter=FixedDrafter(),
            config=make_config(),
        )
    assert len(odoo.calls) == 1


def test_new_records_are_not_stamped_contacted(tmp_path):
    """No caller may assert an outreach event that has not happened."""
    _, odoo = _run_pipeline_path(tmp_path, [qualifying_listing()])
    assert odoo.calls[0]["outreach_status"] != "contacted"


def test_odoo_client_default_status_is_not_contacted():
    """The default itself, at the source. push_lead used to default to
    'contacted', stamping every record at creation."""
    import inspect
    from odoo_client import OdooClient

    assert OdooClient.INITIAL_OUTREACH_STATUS != "contacted"
    sig = inspect.signature(OdooClient.push_lead)
    assert sig.parameters["outreach_status"].default is None


# --- provenance: every CRM write is attributable -----------------------

def test_every_crm_write_records_what_made_it(tmp_path):
    """An ad-hoc script created Odoo record 33902 on 2026-07-24 by calling
    push_lead directly. Nothing on the record said where it came from, and
    recovering that took a filesystem-wide search. Every write now carries
    an origin."""
    _, odoo = _run_pipeline_path(tmp_path, [qualifying_listing()])
    origin = odoo.calls[0]["origin"]
    assert origin, "CRM write has no provenance"
    assert "crm_routing.push_to_crm" in origin
    assert "pipeline.process_listing" in origin


def test_a_direct_push_is_flagged_unattributed(tmp_path, capsys):
    """A direct call still works — a maintenance script may legitimately
    need one — but it can never again be anonymous."""
    from odoo_client import OdooClient, UNATTRIBUTED_ORIGIN

    client = OdooClient(odoo_url="", db="", username="", api_key="")
    client.export_file = str(tmp_path / "export.json")
    client.push_lead({"id": "direct1", "title": "x", "price": 1000}, 70, "draft")

    out = capsys.readouterr().out
    assert "no origin" in out
    exported = json.load(open(client.export_file))
    assert exported[-1]["origin"] == UNATTRIBUTED_ORIGIN
    assert exported[-1]["written_at"]
