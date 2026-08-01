"""
Steady-state yield: a rate needs two runs separated in time.

A first scan drains months of accumulated inventory. Grand Island
returned 11 qualifying listings from 300 records on 2026-07-29, and that
number says nothing about how many NEW machines appear per week — which
is the thing the client is actually buying.

These tests exist so the code REFUSES to produce a rate it cannot
support, rather than leaving that to the caller's discipline.
"""
import pytest

from yield_measure import (
    new_since, qualifying_rate_per_week, signature, MIN_DAYS_FOR_A_RATE,
)


def run(timestamp, scored, threshold=65, fetched=300, all_ids=None):
    return {
        "timestamp": timestamp,
        "threshold": threshold,
        "scored": scored,
        "all_listing_ids": all_ids or [s["id"] for s in scored],
        "totals": {"fetched": fetched},
        "per_cell": [{"city": "Grand Island", "keyword": "tractor"}],
        "config": {"keywords": ["tractor"]},
    }


def s(listing_id, score):
    return {"id": listing_id, "score": score, "title": f"listing {listing_id}"}


# --- a single run cannot produce a rate --------------------------------

def test_one_run_is_not_a_rate():
    first = run("2026-07-29T00:00:00", [s("a", 80), s("b", 70)])
    result = qualifying_rate_per_week(first, None)
    assert result["available"] is False
    assert result["rate_per_week"] is None
    assert "two runs" in result["reason"]


def test_runs_too_close_together_are_refused():
    first = run("2026-07-29T00:00:00", [s("a", 80)])
    second = run("2026-07-30T00:00:00", [s("a", 80), s("b", 90)])
    result = qualifying_rate_per_week(second, first)
    assert result["available"] is False
    assert result["rate_per_week"] is None
    assert str(MIN_DAYS_FOR_A_RATE) in result["reason"]


# --- new vs repeat ------------------------------------------------------

def test_repeat_listings_are_not_counted_as_new():
    """The backlog must not be re-harvested every week."""
    first = run("2026-07-29T00:00:00", [s("a", 80), s("b", 70), s("c", 66)])
    second = run("2026-08-05T00:00:00", [s("a", 80), s("b", 70), s("d", 90)])

    delta = new_since(second, first)
    assert delta["comparable"] is True
    assert delta["new_scored"] == 1
    assert delta["new_qualifying"] == 1
    assert delta["repeat_scored"] == 2
    assert [x["id"] for x in delta["new_qualifying_listings"]] == ["d"]


def test_dedupe_uses_every_in_market_id_not_just_scored_ones():
    """A listing that failed the price filter in run 1 and passed in run 2
    is still not NEW — we saw it. Deduping only on scored listings would
    count it twice."""
    first = run("2026-07-29T00:00:00", [s("a", 80)], all_ids=["a", "cheap1"])
    second = run("2026-08-05T00:00:00", [s("a", 80), s("cheap1", 70)])

    delta = new_since(second, first)
    assert delta["new_scored"] == 0


def test_new_but_below_threshold_is_not_qualifying():
    first = run("2026-07-29T00:00:00", [s("a", 80)])
    second = run("2026-08-05T00:00:00", [s("a", 80), s("b", 40)])
    delta = new_since(second, first)
    assert delta["new_scored"] == 1
    assert delta["new_qualifying"] == 0


# --- a real rate, once it is earned ------------------------------------

def test_a_rate_is_produced_once_two_runs_are_far_enough_apart():
    first = run("2026-07-29T00:00:00", [s("a", 80), s("b", 70)])
    second = run("2026-08-05T00:00:00", [s("a", 80), s("c", 90), s("d", 75)])

    result = qualifying_rate_per_week(second, first)
    assert result["available"] is True
    assert result["elapsed_days"] == pytest.approx(7.0)
    assert result["new_qualifying"] == 2
    assert result["rate_per_week"] == pytest.approx(2.0)


def test_the_rate_always_carries_its_sample_size_and_window():
    """A bare number would be quoted onward without its caveats."""
    first = run("2026-07-29T00:00:00", [s("a", 80)])
    second = run("2026-08-05T00:00:00", [s("a", 80), s("b", 90)])
    result = qualifying_rate_per_week(second, first)

    note = result["sample_note"]
    assert "7.0 days" in note
    assert "300 records" in note
    assert "not a stable forecast" in note


# --- comparability ------------------------------------------------------

def test_different_targeting_is_not_comparable():
    """Comparing runs with different config would attribute a settings
    change to market movement."""
    a = {"keywords": ["tractor"], "search_cities": [{"city": "Hastings", "state": "NE"}]}
    b = {"keywords": ["tractor", "combine"], "search_cities": [{"city": "Hastings", "state": "NE"}]}
    assert signature(a) != signature(b)


def test_cost_rate_does_not_affect_comparability():
    a = {"keywords": ["tractor"], "cost_per_record": 0.0015}
    b = {"keywords": ["tractor"], "cost_per_record": 0.0025}
    assert signature(a) == signature(b)
