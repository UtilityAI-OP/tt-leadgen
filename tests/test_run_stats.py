"""
Per-run yield numbers must survive the run that produced them.

They are the client's economics: the provider bills per record FETCHED,
but only IN-MARKET records are usable. Measured on 2026-07-28, two live
25-record scans returned 19 and 22 in-market — so roughly 12-24% of spend
buys nothing. That is only visible if the counts are persisted.
"""
import json

import pytest

import main
import run_stats
from run_stats import record_run_stats, record_run_error, last_run, recent_runs

STATS = {
    "fetched": 25, "in_market": 22, "out_of_state": 2,
    "unparseable_location": 1, "rejected_states": {"IA": 1, "KS": 1},
    "provider_calls": 1, "kept_after_content_filters": 2, "processed": 2,
}


def test_the_four_counts_round_trip(tmp_path):
    record_run_stats(STATS, data_dir=str(tmp_path))
    got = last_run(data_dir=str(tmp_path))
    assert got["fetched"] == 25
    assert got["in_market"] == 22
    assert got["out_of_state"] == 2
    assert got["unparseable_location"] == 1
    assert got["rejected_states"] == {"IA": 1, "KS": 1}
    assert got["error"] is None
    assert got["timestamp"]


def test_a_failed_run_is_recorded_distinctly(tmp_path):
    """A scan that never fetched and a scan that fetched nothing must not
    look alike in the UI."""
    record_run_error("Bright Data timed out", data_dir=str(tmp_path))
    got = last_run(data_dir=str(tmp_path))
    assert got["error"] == "Bright Data timed out"
    assert got["fetched"] == 0


def test_history_is_bounded(tmp_path):
    for i in range(run_stats.MAX_RUNS_KEPT + 10):
        record_run_stats({"fetched": i}, data_dir=str(tmp_path))
    history = json.load(open(tmp_path / "run_stats.json"))
    assert len(history) == run_stats.MAX_RUNS_KEPT
    assert history[-1]["fetched"] == run_stats.MAX_RUNS_KEPT + 9


def test_recent_runs_is_newest_first(tmp_path):
    for i in range(3):
        record_run_stats({"fetched": i}, data_dir=str(tmp_path))
    assert [r["fetched"] for r in recent_runs(limit=3, data_dir=str(tmp_path))] == [2, 1, 0]


def test_no_history_is_not_an_error(tmp_path):
    assert last_run(data_dir=str(tmp_path)) is None
    assert recent_runs(data_dir=str(tmp_path)) == []


def test_corrupt_history_does_not_take_down_a_scan(tmp_path):
    """A broken stats file must not stop the scan that is trying to
    append to it."""
    (tmp_path / "run_stats.json").write_text("{not json")
    record_run_stats(STATS, data_dir=str(tmp_path))
    assert last_run(data_dir=str(tmp_path))["fetched"] == 25


def test_run_scan_persists_its_stats(monkeypatch, configured_credentials, stub_odoo):
    """The CLI entry point must actually call the recorder — the counts
    are useless if only an ad-hoc harness writes them."""
    from search_config import SearchConfig
    recorded = []

    cfg = SearchConfig.validated({
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "excluded_keywords": [], "price_min": 5000, "price_max": 70000,
        "score_threshold": 65, "limit_per_input": 5,
        "run_frequency": "daily", "enabled": True,
    })
    monkeypatch.setattr(main, "load_config", lambda: cfg)
    monkeypatch.setattr(main, "OdooClient", stub_odoo)
    monkeypatch.setattr(main, "ListingProvider", lambda *a, **k: None)
    monkeypatch.setattr(main, "Store", lambda *a, **k: None)
    monkeypatch.setattr(main, "TelegramClient",
                        lambda *a, **k: type("T", (), {"is_configured": True})())
    monkeypatch.setattr(main, "run_fetch_and_score", lambda *a, **k: dict(STATS))
    monkeypatch.setattr(main, "record_run_stats", lambda s: recorded.append(s))

    stats = main.run_scan()
    assert recorded and recorded[0]["in_market"] == 22
    assert stats["fetched"] == 25
