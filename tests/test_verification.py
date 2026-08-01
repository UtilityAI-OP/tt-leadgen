"""
The queued verification runs, exercised offline.

None of these experiments has been executed against a live account. That
makes it especially important that they are tested: the first time they
run, they will be spending the client's money, and an argument-order bug
discovered at that point costs a real invoice.

Everything here uses a fake provider. Nothing contacts Bright Data.
"""
import json

import pytest

import verification
from search_config import SearchConfig


class FakeProvider:
    """Serves scripted records and records how it was called."""

    def __init__(self, by_city):
        self.by_city = by_city
        self.calls = []

    def fetch_listings(self, keyword, limit=10, extra_input=None,
                       stop_check=None, run_id=None, reuse=False):
        city = (extra_input or {})["city"]
        self.calls.append({"keyword": keyword, "city": city, "limit": limit,
                           "run_id": run_id, "reuse": reuse})
        return [{"id": f"{city}-{i}", "title": "tractor", "price": 20000.0,
                 "location": loc, "description": "x" * 200}
                for i, loc in enumerate(self.by_city[city])]


def cfg(**kw):
    base = {
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "excluded_keywords": [], "price_min": 5000, "price_max": 70000,
        "score_threshold": 65, "limit_per_input": 5,
        "run_frequency": "daily", "enabled": True,
    }
    base.update(kw)
    return SearchConfig.validated(base)


# --- planning spends nothing -------------------------------------------

def test_every_plan_is_pure():
    """--dry-run must be genuinely free. A plan that fetched would be a
    plan nobody could safely run first."""
    plan = verification.plan_ab()
    assert plan["requests"] == 2
    assert plan["max_records"] == 2 * verification.AB_LIMIT
    assert "5.2" in plan["decides"]


def test_yield_plan_reports_the_cell_count(tmp_path):
    config = cfg(keywords=["tractor", "combine"],
                 search_cities=[{"city": "Grand Island", "state": "NE"},
                                {"city": "Kearney", "state": "NE"}])
    plan = verification.plan_yield(config)
    assert plan["input_records"] == 4
    assert len(plan["cells"]) == 4
    assert plan["resumable"] is True


# --- the cost note is honest about whose rate it is --------------------

def test_cost_note_flags_an_unconfirmed_rate():
    note = verification.cost_note(cfg(), 1000)
    assert "UNCONFIRMED" in note
    assert "published list price" in note
    assert "BRIGHT_DATA_API_KEY" in note


def test_cost_note_stops_hedging_once_the_rate_is_confirmed():
    note = verification.cost_note(cfg(cost_rate_confirmed=True), 1000)
    assert "UNCONFIRMED" not in note
    assert "confirmed" in note


# --- the A/B changes exactly one variable ------------------------------

def test_ab_runs_both_arms_with_only_the_qualifier_differing(tmp_path):
    provider = FakeProvider({
        "Hastings": ["Seattle, WA"] * 8 + ["Hastings, NE"] * 2,
        "Hastings, NE": ["Hastings, NE"] * 9 + ["Sioux Falls, SD"],
    })
    verification.run_ab(provider=provider, limit=10, data_dir=str(tmp_path))

    assert len(provider.calls) == 2
    keywords = {c["keyword"] for c in provider.calls}
    limits = {c["limit"] for c in provider.calls}
    assert len(keywords) == 1 and len(limits) == 1, (
        "the arms must differ ONLY in the seed's state qualifier"
    )
    assert {c["city"] for c in provider.calls} == {"Hastings", "Hastings, NE"}


def test_ab_reports_the_state_distribution(tmp_path):
    provider = FakeProvider({
        "Hastings": ["Seattle, WA"] * 8 + ["Hastings, NE"] * 2,
        "Hastings, NE": ["Hastings, NE"] * 9 + ["Sioux Falls, SD"],
    })
    result = verification.run_ab(provider=provider, limit=10,
                                 data_dir=str(tmp_path))
    assert result["arms"]["bare"]["target_share"] == 0.2
    assert result["arms"]["qualified"]["target_share"] == 0.9
    assert result["arms"]["bare"]["by_state"]["WA"] == 8
    assert result["verdict"]["conclusive"] is True
    assert "materially improves" in result["verdict"]["finding"]


def test_ab_refuses_to_conclude_from_a_small_difference(tmp_path):
    """A move smaller than the provider's own run-to-run variation is not
    evidence. Reporting a direction anyway is how an unverified claim
    becomes a 'measured' one in a document."""
    provider = FakeProvider({
        "Hastings": ["Hastings, NE"] * 5 + ["Seattle, WA"] * 5,
        "Hastings, NE": ["Hastings, NE"] * 6 + ["Seattle, WA"] * 4,
    })
    result = verification.run_ab(provider=provider, limit=10,
                                 data_dir=str(tmp_path))
    assert result["verdict"]["conclusive"] is False
    assert "does NOT settle" in result["verdict"]["finding"]


def test_ab_does_not_conclude_from_empty_arms(tmp_path):
    provider = FakeProvider({"Hastings": [], "Hastings, NE": []})
    result = verification.run_ab(provider=provider, limit=10,
                                 data_dir=str(tmp_path))
    assert result["verdict"]["conclusive"] is False
    assert "snapshot ledger" in result["verdict"]["finding"]


def test_ab_records_a_wrong_direction_rather_than_hiding_it(tmp_path):
    """If qualifying the seed makes things WORSE, say so. The experiment
    exists to settle the question, not to confirm the fix."""
    provider = FakeProvider({
        "Hastings": ["Hastings, NE"] * 9 + ["Seattle, WA"],
        "Hastings, NE": ["Seattle, WA"] * 9 + ["Hastings, NE"],
    })
    result = verification.run_ab(provider=provider, limit=10,
                                 data_dir=str(tmp_path))
    assert result["verdict"]["conclusive"] is True
    assert "does NOT improve" in result["verdict"]["finding"]


# --- resumability ------------------------------------------------------

def test_every_yield_call_asks_the_ledger_before_spending(tmp_path, monkeypatch):
    """The whole point: a crash at request 9 must not re-buy requests 1-8."""
    monkeypatch.setattr(verification, "DATA_DIR", str(tmp_path))
    provider = FakeProvider({"Grand Island, NE": ["Grand Island, NE"] * 3})
    verification.run_yield(config=cfg(), provider=provider,
                           run_id="fixed-run", data_dir=str(tmp_path))
    assert provider.calls, "nothing was fetched"
    for call in provider.calls:
        assert call["reuse"] is True, "a cell was fetched without checking the ledger"
        assert call["run_id"] == "fixed-run"


def test_the_same_run_id_is_threaded_through_every_cell(tmp_path):
    provider = FakeProvider({
        "Grand Island, NE": ["Grand Island, NE"],
        "Kearney, NE": ["Kearney, NE"],
    })
    config = cfg(search_cities=[{"city": "Grand Island", "state": "NE"},
                                {"city": "Kearney", "state": "NE"}])
    verification.run_yield(config=config, provider=provider,
                           run_id="r1", data_dir=str(tmp_path))
    assert {c["run_id"] for c in provider.calls} == {"r1"}
    assert len(provider.calls) == 2


def test_ab_arms_get_distinct_run_ids(tmp_path):
    """The two arms must not resume from each other's snapshots — that
    would compare an arm against itself."""
    provider = FakeProvider({"Hastings": ["Hastings, NE"],
                             "Hastings, NE": ["Hastings, NE"]})
    verification.run_ab(provider=provider, limit=10, data_dir=str(tmp_path),
                        run_id="ab1")
    ids = [c["run_id"] for c in provider.calls]
    assert ids == ["ab1-bare", "ab1-qualified"]
    assert len(set(ids)) == 2


# --- the repeat run refuses to manufacture a rate ----------------------

def test_repeat_is_not_ready_without_a_baseline(tmp_path):
    plan = verification.plan_repeat(data_dir=str(tmp_path))
    assert plan["ready"] is False
    assert "No baseline" in plan["reason"]


def test_repeat_refuses_when_the_gap_is_too_short(tmp_path):
    verification.save_result(
        {"experiment": "full_yield", "run_id": "base",
         "timestamp": __import__("datetime").datetime.now().isoformat()},
        data_dir=str(tmp_path))
    plan = verification.plan_repeat(data_dir=str(tmp_path))
    assert plan["ready"] is False
    assert "noise dressed as a measurement" in plan["reason"]

    with pytest.raises(RuntimeError, match="noise"):
        verification.run_repeat(config=cfg(), provider=FakeProvider({}),
                                data_dir=str(tmp_path))


def test_repeat_is_ready_once_the_gap_has_elapsed(tmp_path):
    from datetime import datetime, timedelta
    old = (datetime.now() - timedelta(days=7)).isoformat()
    verification.save_result(
        {"experiment": "full_yield", "run_id": "base", "timestamp": old},
        data_dir=str(tmp_path))
    plan = verification.plan_repeat(data_dir=str(tmp_path))
    assert plan["ready"] is True
    assert plan["days_since_baseline"] >= 7


# --- results are never overwritten -------------------------------------

def test_results_append_and_never_overwrite(tmp_path):
    for i in range(3):
        verification.save_result({"experiment": "full_yield", "n": i},
                                 data_dir=str(tmp_path))
    assert [r["n"] for r in verification.load_results(str(tmp_path))] == [0, 1, 2]


def test_a_corrupt_results_file_does_not_lose_the_new_run(tmp_path):
    path = verification.results_path(str(tmp_path))
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("{ not json")
    verification.save_result({"experiment": "full_yield", "n": 9},
                             data_dir=str(tmp_path))
    assert verification.load_results(str(tmp_path))[-1]["n"] == 9


# --- nothing assumes whose account this is -----------------------------

def test_no_account_specific_assumption_in_the_module():
    import inspect
    source = inspect.getsource(verification)
    for banned in ("brightdata.com/customer", "gd_", "sales-qa", "tractorhq"):
        assert banned not in source
