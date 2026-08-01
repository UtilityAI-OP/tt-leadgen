"""
Multi-state operation must work cleanly.

The client is a NATIONAL online marketplace, not a regional dealer.
Outreach is a message, so there is no driving radius and no reason a
seller two states away is worth less than a local one. Nebraska-only was
an artefact of an earlier misreading of the business, and nothing in the
code may assume it.
"""
import inspect

import pytest

from in_market import filter_to_market, classify, IN_MARKET, OUT_OF_STATE
from run_stats import record_run_stats, last_run
from search_config import SearchConfig


def L(location, listing_id="x"):
    return {"id": listing_id, "location": location}


def cfg(**over):
    raw = {
        "search_cities": [{"city": "Hastings", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "score_threshold": 65, "limit_per_input": 10,
        "run_frequency": "daily", "enabled": True,
    }
    raw.update(over)
    return SearchConfig.validated(raw)


# --- the filter ---------------------------------------------------------

def test_many_states_are_all_admitted():
    states = ["NE", "IA", "KS", "MO", "SD", "MN", "WI", "IL", "CO", "WY"]
    listings = [L(f"Town, {s}", s) for s in states] + [L("Raleigh, NC", "nc")]
    result = filter_to_market(listings, states)
    assert result.in_market == len(states)
    assert result.out_of_state == 1
    assert {l["id"] for l in result.kept} == set(states)


def test_a_nationwide_list_admits_everything_parseable():
    from search_config import US_STATES
    listings = [L("Raleigh, NC", "1"), L("Fresno, CA", "2"), L("Alda, NE", "3"),
                L("", "4")]
    result = filter_to_market(listings, list(US_STATES.keys()))
    assert result.in_market == 3
    assert result.out_of_state == 0
    # An unreadable location is still rejected, even nationwide — it is
    # not evidence of anything.
    assert result.unparseable_location == 1


def test_seed_state_and_allowed_states_are_independent():
    """Seed from one state, accept several. This is the shape a national
    marketplace actually wants."""
    config = cfg(search_cities=[{"city": "Hastings", "state": "NE"}],
                 allowed_states=["NE", "IA", "KS", "MO"])
    assert config.allowed_states == ["NE", "IA", "KS", "MO"]
    # The seed city's state is NOT forced into the payload.
    for record in config.input_records():
        assert set(record) == {"keyword", "city"}


def test_cities_across_several_states():
    # allowed_states OMITTED so the default derivation runs.
    config = SearchConfig.validated({
        "search_cities": [
            {"city": "Hastings", "state": "NE"},
            {"city": "Des Moines", "state": "IA"},
            {"city": "Topeka", "state": "KS"},
        ],
        "keywords": ["tractor"], "score_threshold": 65,
        "limit_per_input": 10, "run_frequency": "daily", "enabled": True,
    })
    assert set(config.allowed_states) == {"NE", "IA", "KS"}
    assert len(config.input_records()) == 3


def test_a_seed_state_outside_allowed_states_is_reported():
    """A real footgun: seeding Des Moines while allowing only NE fetches
    Iowa listings and then discards every one of them — paying for records
    that cannot survive the filter.

    It is not an error (seeding across a border to catch listings just
    inside your market is legitimate), so this surfaces it rather than
    rejecting it.
    """
    config = cfg(
        search_cities=[{"city": "Hastings", "state": "NE"},
                       {"city": "Des Moines", "state": "IA"}],
        allowed_states=["NE"],
    )
    assert config.seed_states_outside_market() == ["IA"]

    ok = cfg(search_cities=[{"city": "Hastings", "state": "NE"}],
             allowed_states=["NE", "IA"])
    assert ok.seed_states_outside_market() == []


def test_duplicate_states_are_collapsed():
    config = cfg(allowed_states=["NE", "ne", "NE", "IA"])
    assert config.allowed_states == ["NE", "IA"]


# --- run stats ----------------------------------------------------------

def test_rejected_states_breaks_out_every_state(tmp_path):
    listings = [L("Oto, IA", "1"), L("Ellis, KS", "2"), L("Brainerd, MN", "3"),
                L("Tulsa, OK", "4"), L("Ottawa, KS", "5")]
    result = filter_to_market(listings, ["NE"])
    assert result.rejected_states == {"KS": 2, "IA": 1, "MN": 1, "OK": 1}

    record_run_stats(result.counts(), data_dir=str(tmp_path))
    stored = last_run(data_dir=str(tmp_path))
    assert stored["rejected_states"] == {"KS": 2, "IA": 1, "MN": 1, "OK": 1}


def test_counts_stay_consistent_with_a_wide_allowed_list():
    listings = [L("Alda, NE", "1"), L("Oto, IA", "2"), L("Ellis, KS", "3"),
                L("", "4"), L("Raleigh, NC", "5")]
    result = filter_to_market(listings, ["NE", "IA", "KS"])
    assert result.in_market == 3
    assert result.out_of_state == 1
    assert result.unparseable_location == 1
    assert (result.in_market + result.out_of_state
            + result.unparseable_location) == result.fetched


# --- no single-state assumptions ---------------------------------------

def test_the_settings_ui_does_not_preselect_a_state():
    """A pre-filled state would be an assumption about where this install
    operates. The blank option makes an unset state fail validation
    loudly instead of silently seeding somewhere."""
    import settings_page
    html = settings_page.SETTINGS_HTML
    assert "state || 'NE'" not in html
    assert "addCity('', 'NE')" not in html


def test_no_module_hardcodes_a_single_operating_state():
    """Comments and code in the scan path must not presume one state.
    Documented measurements that happen to name Nebraska are fine; a
    behavioural assumption is not."""
    import in_market
    import pipeline
    import yield_measure

    for mod in (in_market, pipeline, yield_measure):
        src = inspect.getsource(mod)
        assert '"NE"' not in src, f"{mod.__name__} hardcodes a state"
        assert "'NE'" not in src, f"{mod.__name__} hardcodes a state"
