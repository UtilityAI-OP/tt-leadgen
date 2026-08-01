"""
In-market enforcement.

This is the component that actually keeps out-of-state inventory out. The
provider cannot: seeding city="Grand Island" returned 10/18 Nebraska, and
radius=25 around the same city still returned Brainerd, Minnesota. Both
measured 2026-07-28 against dataset gd_lvt9iwuh6fbcwmx1a.
"""
import pytest

from in_market import (
    parse_state, classify, filter_to_market,
    IN_MARKET, OUT_OF_STATE, UNPARSEABLE,
)


def L(location, listing_id="x"):
    return {"id": listing_id, "location": location}


# --- the required cases ------------------------------------------------

def test_admits_an_in_state_listing():
    verdict, state = classify(L("Alda, NE"), ["NE"])
    assert verdict == IN_MARKET
    assert state == "NE"


def test_rejects_an_out_of_state_listing():
    """Brainerd, Minnesota was returned by a scan seeded at Grand Island
    with radius=25 — roughly 600 miles away."""
    verdict, state = classify(L("Brainerd, MN"), ["NE"])
    assert verdict == OUT_OF_STATE
    assert state == "MN"


@pytest.mark.parametrize(
    "location",
    [None, "", "   ", "Nebraska-ish", "somewhere", "12345", "Grand Island"],
    ids=["none", "empty", "blank", "prose", "word", "digits", "no-state-suffix"],
)
def test_rejects_an_unparseable_location(location):
    """A location we cannot read is REJECTED, not admitted. Admitting it
    would let exactly the inventory this filter exists to exclude back in
    through the one path nobody is watching."""
    verdict, state = classify(L(location), ["NE"])
    assert verdict == UNPARSEABLE
    assert state is None


# --- parsing ------------------------------------------------------------

@pytest.mark.parametrize("location,expected", [
    ("Alda, NE", "NE"),
    ("Wood River, NE", "NE"),
    ("Grand Island, NE 68801", "NE"),
    ("St Paul, NE", "NE"),
    ("Lake City, IA", "IA"),
    ("Raleigh, NC", "NC"),
    ("Excelsior Springs, MO", "MO"),
    ("Wood River, Nebraska", "NE"),
    ("Des Moines, Iowa", "IA"),
    ("  Kearney,   NE  ", "NE"),
    ("Alda, ne", "NE"),
])
def test_parse_state_reads_real_provider_values(location, expected):
    """Every value here is either a literal location returned by Bright
    Data in the 2026-07-28 measurement runs, or a whitespace/case variant
    of one."""
    assert parse_state(location) == expected


def test_parse_state_rejects_a_two_letter_word_that_is_not_a_state():
    assert parse_state("Somewhere, ZZ") is None


# --- counting -----------------------------------------------------------

def test_counts_are_separated_by_rejection_reason():
    """out-of-state and unparseable are counted apart so a location-format
    regression shows up as its own rising number instead of hiding inside
    the out-of-state total."""
    listings = [
        L("Alda, NE", "1"), L("Wood River, NE", "2"),
        L("Brainerd, MN", "3"), L("Raleigh, NC", "4"), L("Lake City, IA", "5"),
        L(None, "6"), L("nonsense", "7"),
    ]
    result = filter_to_market(listings, ["NE"])
    assert result.fetched == 7
    assert result.in_market == 2
    assert result.out_of_state == 3
    assert result.unparseable_location == 2
    assert result.in_market + result.out_of_state + result.unparseable_location == result.fetched
    assert [l["id"] for l in result.kept] == ["1", "2"]


def test_rejected_states_are_broken_out():
    listings = [L("Brainerd, MN", "1"), L("Ottawa, KS", "2"), L("Topeka, KS", "3")]
    result = filter_to_market(listings, ["NE"])
    assert result.rejected_states == {"KS": 2, "MN": 1}


def test_multiple_allowed_states():
    """Seeding from Grand Island while accepting Iowa is a legitimate
    setup — allowed_states is editable independently of the seed cities."""
    listings = [L("Alda, NE", "1"), L("Lake City, IA", "2"), L("Brainerd, MN", "3")]
    result = filter_to_market(listings, ["NE", "IA"])
    assert result.in_market == 2
    assert result.out_of_state == 1


def test_allowed_states_is_case_insensitive():
    result = filter_to_market([L("Alda, NE")], ["ne"])
    assert result.in_market == 1


def test_verdict_trail_is_recorded_on_request():
    """The verification run needs to show out-of-state records being
    fetched and then rejected — evidence the filter is doing the work,
    rather than them never being fetched."""
    result = filter_to_market(
        [L("Alda, NE", "1"), L("Raleigh, NC", "2")], ["NE"], record_verdicts=True
    )
    assert result.verdicts == [
        {"id": "1", "location": "Alda, NE", "state": "NE", "verdict": IN_MARKET},
        {"id": "2", "location": "Raleigh, NC", "state": "NC", "verdict": OUT_OF_STATE},
    ]


def test_empty_batch_is_not_a_division_by_zero():
    result = filter_to_market([], ["NE"])
    assert result.fetched == 0
    assert "fetched 0" in result.summary_line()


def test_the_measured_grand_island_distribution_would_be_filtered():
    """Reproduces the actual 18-record result from the 2026-07-28 scan
    seeded at city="Grand Island": 10 Nebraska, 8 not. The provider gave
    56% in-market; this filter must take it to 100%."""
    observed = (["NE"] * 10) + ["KS", "KS", "IA", "NC", "NY", "OK", "CA", "SD"]
    listings = [L(f"Town, {s}", str(i)) for i, s in enumerate(observed)]
    result = filter_to_market(listings, ["NE"])
    assert result.fetched == 18
    assert result.in_market == 10
    assert result.out_of_state == 8
    assert all(parse_state(l["location"]) == "NE" for l in result.kept)
