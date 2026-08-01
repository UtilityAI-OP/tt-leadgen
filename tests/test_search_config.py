"""
Search configuration: validation at the boundary.

The provider validates almost nothing. Measured 2026-07-28 against
dataset gd_lvt9iwuh6fbcwmx1a, the trigger endpoint returned HTTP 200 for
city="Nebraska" AND for city="zzzz not a real place zzzz". So a bad value
does not fail — it produces a plausible-looking scan of the wrong market.
Every guard the operator gets lives in search_config.py, and these tests
are what hold it there.
"""
import json

import pytest

from search_config import (
    SearchConfig, InvalidSearchConfigError, load_config, save_config,
    looks_like_a_state, RUNS_PER_DAY, DEFAULT_COST_PER_RECORD,
)

VALID = {
    "search_cities": [{"city": "Grand Island", "state": "NE"}],
    "allowed_states": ["NE"],
    "keywords": ["tractor"],
    "excluded_keywords": ["toy"],
    "price_min": 5000,
    "price_max": 70000,
    "year_min": None,
    "year_max": None,
    "score_threshold": 65,
    "limit_per_input": 50,
    "run_frequency": "daily",
    "enabled": True,
}


def cfg(**overrides):
    raw = dict(VALID)
    raw.update(overrides)
    return raw


# --- THE defect: a state in a city field -------------------------------

@pytest.mark.parametrize(
    "bad_city",
    ["Nebraska", "nebraska", "NEBRASKA", "NE", "ne", "Texas", "TX", " Nebraska "],
    ids=["name", "lower", "upper", "code", "code-lower", "other-name", "other-code", "padded"],
)
def test_a_state_in_the_city_field_is_rejected(bad_city):
    """SEARCH_CITY = "Nebraska" ran for the life of the project and
    returned 0 Nebraska listings out of 431 (315 were Texas). The
    provider accepted it silently, so this must be caught here."""
    with pytest.raises(InvalidSearchConfigError) as e:
        SearchConfig.validated(cfg(search_cities=[{"city": bad_city, "state": "NE"}]))
    assert "state" in str(e.value).lower()


def test_the_rejection_message_explains_the_consequence():
    """A bare 'invalid city' would not tell a non-technical operator why
    it matters. The message must carry the evidence."""
    with pytest.raises(InvalidSearchConfigError) as e:
        SearchConfig.validated(cfg(search_cities=[{"city": "Nebraska", "state": "NE"}]))
    msg = str(e.value)
    assert "0 Nebraska listings out of 431" in msg


def test_looks_like_a_state_does_not_reject_real_cities():
    """Guard against over-blocking: these are real place names that must
    remain usable."""
    for city in ["Grand Island", "Kearney", "Lincoln", "Omaha", "York",
                 "Columbus", "Norfolk", "Hastings", "North Platte"]:
        assert looks_like_a_state(city) is False, city


def test_a_real_city_is_accepted():
    c = SearchConfig.validated(cfg())
    assert c.search_cities == [{"city": "Grand Island", "state": "NE"}]


# --- other required guards ---------------------------------------------

@pytest.mark.parametrize("empty", [[], None], ids=["empty", "missing"])
def test_empty_search_cities_rejected(empty):
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(search_cities=empty))


@pytest.mark.parametrize("empty", [[], None], ids=["empty", "missing"])
def test_empty_keywords_rejected(empty):
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(keywords=empty))


def test_empty_allowed_states_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(allowed_states=[]))


def test_bad_state_code_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(allowed_states=["ZZ"]))


def test_inverted_price_range_rejected():
    with pytest.raises(InvalidSearchConfigError) as e:
        SearchConfig.validated(cfg(price_min=70000, price_max=5000))
    assert "inverted" in str(e.value)


def test_inverted_year_range_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(year_min=2010, year_max=1990))


@pytest.mark.parametrize("bad", [-1, 101, 1000])
def test_threshold_outside_0_100_rejected(bad):
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(score_threshold=bad))


@pytest.mark.parametrize("good", [0, 50, 100])
def test_threshold_bounds_are_inclusive(good):
    assert SearchConfig.validated(cfg(score_threshold=good)).score_threshold == good


def test_bad_run_frequency_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(run_frequency="weekly"))


def test_zero_limit_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(limit_per_input=0))


def test_nullable_ranges_may_be_omitted():
    c = SearchConfig.validated(cfg(price_min=None, price_max=None,
                                   year_min=None, year_max=None))
    assert c.price_min is None and c.year_max is None


def test_allowed_states_defaults_to_the_seed_states_but_is_editable():
    raw = cfg(search_cities=[{"city": "Grand Island", "state": "NE"},
                             {"city": "Des Moines", "state": "IA"}])
    raw.pop("allowed_states")
    assert set(SearchConfig.validated(raw).allowed_states) == {"NE", "IA"}

    # Independently editable: seed from Nebraska, also accept Iowa.
    widened = cfg(search_cities=[{"city": "Grand Island", "state": "NE"}],
                  allowed_states=["NE", "IA"])
    assert set(SearchConfig.validated(widened).allowed_states) == {"NE", "IA"}


# --- radius is deliberately absent -------------------------------------

def test_radius_is_not_part_of_the_config():
    """radius IS in the provider's input schema and IS accepted, but it
    does not filter: radius=25 around Grand Island returned Brainerd,
    Minnesota, and the Nebraska share was unchanged (56% -> 57%).
    Measured 2026-07-28. A field that looks like it constrains geography
    while doing nothing is worse than no field."""
    c = SearchConfig.validated(cfg())
    assert not hasattr(c, "radius_miles")
    assert "radius" not in c.to_dict()
    for record in c.input_records():
        assert "radius" not in record


def test_state_is_never_sent_to_the_provider():
    """The provider rejects a `state` field outright:
    "This input should not contain a state field" (measured 2026-07-28).
    The state lives in our config for local enforcement only."""
    c = SearchConfig.validated(cfg())
    for record in c.input_records():
        assert set(record.keys()) == {"keyword", "city"}


# --- provider payload shape --------------------------------------------

def test_input_records_are_one_keyword_per_city():
    """One keyword per record is a provider constraint, not a choice:
    {"keyword": ["tractor","combine"]} is rejected with
    ["keyword","This field must be a valid text"] (measured 2026-07-28).
    """
    c = SearchConfig.validated(cfg(
        keywords=["tractor", "combine"],
        search_cities=[{"city": "Grand Island", "state": "NE"},
                       {"city": "Kearney", "state": "NE"}],
    ))
    records = c.input_records()
    assert len(records) == 4
    for r in records:
        assert isinstance(r["keyword"], str)
    assert {(r["keyword"], r["city"]) for r in records} == {
        ("tractor", "Grand Island, NE"), ("tractor", "Kearney, NE"),
        ("combine", "Grand Island, NE"), ("combine", "Kearney, NE"),
    }


def test_search_cities_is_documented_as_a_seed():
    """The field's own documentation must state that it biases rather
    than filters — that misunderstanding is what produced 431 listings
    with zero in the target state."""
    import search_config
    doc = search_config.__doc__
    assert "seed" in doc.lower()
    assert "not a filter" in doc.lower()
    assert "10/18" in doc


# --- cost estimate ------------------------------------------------------

def test_cost_scales_with_keywords_times_cities():
    c = SearchConfig.validated(cfg(
        keywords=["tractor", "combine"],
        search_cities=[{"city": "Grand Island", "state": "NE"},
                       {"city": "Kearney", "state": "NE"}],
        limit_per_input=50,
    ))
    est = c.cost_estimate()
    assert est["input_records"] == 4
    assert est["records_per_scan"] == 200
    assert est["cost_per_scan"] == pytest.approx(200 * DEFAULT_COST_PER_RECORD)


def test_frequency_drives_monthly_projection():
    daily = SearchConfig.validated(cfg(run_frequency="daily")).cost_estimate()
    hourly = SearchConfig.validated(cfg(run_frequency="hourly")).cost_estimate()
    assert hourly["cost_per_month"] == pytest.approx(daily["cost_per_month"] * 24, rel=1e-3)
    assert RUNS_PER_DAY["every_6h"] == 4


def test_rate_defaults_to_the_public_price_and_is_flagged_unverified():
    """The $0.0025 that used to be inlined in main.py had no source. The
    replacement is the published list price AND is marked unconfirmed —
    /customer/balance returns 403 for this token, so the account's real
    rate could not be read."""
    c = SearchConfig.validated(cfg())
    assert c.cost_per_record == DEFAULT_COST_PER_RECORD == 0.0015
    assert c.cost_rate_confirmed is False
    assert c.cost_estimate()["cost_rate_confirmed"] is False


def test_rate_is_configurable():
    c = SearchConfig.validated(cfg(cost_per_record=0.0031, cost_rate_confirmed=True))
    assert c.cost_estimate()["cost_per_record"] == 0.0031
    assert c.cost_estimate()["cost_rate_confirmed"] is True


def test_negative_rate_rejected():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated(cfg(cost_per_record=0))


# --- persistence --------------------------------------------------------

def test_missing_config_raises_rather_than_defaulting(tmp_path):
    """No fallback. A run with no targeting must abort, never proceed on
    stale hardcoded values."""
    with pytest.raises(InvalidSearchConfigError) as e:
        load_config(data_dir=str(tmp_path))
    assert "No search configuration" in str(e.value)


def test_save_then_load_roundtrip(tmp_path):
    save_config(cfg(), data_dir=str(tmp_path))
    loaded = load_config(data_dir=str(tmp_path))
    assert loaded.search_cities == [{"city": "Grand Island", "state": "NE"}]
    assert loaded.keywords == ["tractor"]
    assert loaded.score_threshold == 65


def test_invalid_config_never_reaches_disk(tmp_path):
    with pytest.raises(InvalidSearchConfigError):
        save_config(cfg(search_cities=[{"city": "Nebraska", "state": "NE"}]),
                    data_dir=str(tmp_path))
    with pytest.raises(InvalidSearchConfigError):
        load_config(data_dir=str(tmp_path))  # nothing was written


def test_corrupt_config_file_raises(tmp_path):
    (tmp_path / "search_config.json").write_text("{not json")
    with pytest.raises(InvalidSearchConfigError):
        load_config(data_dir=str(tmp_path))


# --- city seeding must carry the state ---------------------------------

def test_provider_city_always_carries_the_state():
    """Seeding a bare city name is silently resolved by the provider to a
    city of its choosing. Measured 2026-07-29: "Hastings" returned 236 of
    300 listings from WASHINGTON STATE and 1 from Nebraska, while
    "Grand Island" returned 203 Nebraska. Same failure shape as a state
    name in the city field — accepted, plausible, wrong.

    NOT YET VERIFIED against the provider: the account is inactive, so the
    "Hastings" vs "Hastings, NE" A/B is queued as the first live test.
    """
    assert SearchConfig.provider_city("Hastings", "NE") == "Hastings, NE"
    assert SearchConfig.provider_city(" hastings ", "ne") == "hastings, NE"


def test_provider_city_cannot_be_built_without_a_state():
    for bad in (None, "", "   "):
        with pytest.raises(InvalidSearchConfigError) as e:
            SearchConfig.provider_city("Hastings", bad)
        assert "state" in str(e.value).lower()


def test_provider_city_rejects_a_bogus_state():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.provider_city("Hastings", "ZZ")


def test_a_city_field_containing_a_comma_is_rejected():
    """The state belongs in its own field; the provider string is
    assembled from both in one place."""
    with pytest.raises(InvalidSearchConfigError) as e:
        SearchConfig.validated(cfg(search_cities=[{"city": "Hastings, NE", "state": "NE"}]))
    assert "city name only" in str(e.value)


@pytest.mark.parametrize("city,state", [
    ("Hastings", "NE"), ("York", "NE"), ("Kearney", "NE"), ("Grand Island", "NE"),
])
def test_every_previously_seeded_city_is_qualified(city, state):
    """All four cities this project has seeded exist in several states
    (Hastings NE/MN/MI/NY, York NE/PA/SC, Kearney NE/MO, Grand Island
    NE/NY). "It worked for Grand Island" was luck, not correctness."""
    config = SearchConfig.validated(cfg(search_cities=[{"city": city, "state": state}]))
    for record in config.input_records():
        assert record["city"] == f"{city}, {state}"
        assert "," in record["city"]
