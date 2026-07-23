"""Regression tests for brand parsing (audit claims 2a, 2b)."""
from parsing import parse_tractor_data


# --- (a) "affordable" must NOT match Ford (word-boundary, not substring) ---

def test_affordable_does_not_match_ford():
    result = parse_tractor_data("Affordable tractor for sale, great condition")
    assert result["make"] is None


def test_ford_substring_in_other_words_not_matched():
    # "Stratford" contains "ford" as a substring; must not trigger Ford.
    result = parse_tractor_data("Located near Stratford, runs well")
    assert result["make"] is None


# --- (b) ambiguous brands require a corroborating year or hours ---

def test_ambiguous_ford_alone_not_trusted():
    assert parse_tractor_data("Ford tractor, good shape").get("make") is None


def test_ambiguous_ford_trusted_with_year():
    r = parse_tractor_data("Ford tractor, 1985 model")
    assert r["make"] == "Ford"
    assert r["year"] == 1985


def test_ambiguous_ford_trusted_with_hours():
    r = parse_tractor_data("Ford tractor with 3200 hours")
    assert r["make"] == "Ford"
    assert r["hours"] == 3200


def test_ambiguous_same_alone_not_trusted():
    # "same" as an English word must not be read as the SAME brand.
    assert parse_tractor_data("in the same condition as before").get("make") is None


def test_ambiguous_same_trusted_with_year():
    r = parse_tractor_data("SAME Explorer tractor 2008")
    assert r["make"] == "SAME"
    assert r["year"] == 2008


# --- Unambiguous brands are trusted without a year/hours signal ---

def test_unambiguous_brand_needs_no_corroboration():
    assert parse_tractor_data("John Deere for sale").get("make") == "John Deere"


def test_multiword_brand_beats_short_overlap():
    # "case ih" should win as a whole, not partial-match something shorter.
    assert parse_tractor_data("Case IH 7120 Magnum").get("make") == "Case IH"
