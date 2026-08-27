"""Regression tests for brand parsing (audit claims 2a, 2b)."""
from parsing import parse_tractor_data
import parsing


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


# --- Model-shaped token as a corroborating signal -----------------------
#
# AMBIGUOUS_KEYWORDS ("ford", "case", "same") used to demand a year or an
# hours figure before they counted as a make. That threw away the most
# common way a seller identifies a machine: make followed by model
# number, with no year and no hours anywhere in the post. A model-shaped
# token immediately after the keyword now counts as a third signal.


def test_model_number_after_ford_is_enough():
    assert parse_tractor_data("Ford 340A loader tractor").get("make") == "Ford"


def test_model_number_after_case_is_enough():
    assert parse_tractor_data("Case 580D backhoe").get("make") == "Case IH"


def test_bare_digit_model_after_ford_is_enough():
    assert parse_tractor_data("Ford 7000 tractor").get("make") == "Ford"


def test_model_signal_still_extracts_the_model():
    r = parse_tractor_data("Ford 340A loader tractor")
    assert r["make"] == "Ford"
    assert r["model"] == "340A"


def test_case_ih_still_beats_bare_case():
    # Longest-keyword-first ordering, unchanged by the relaxed guard.
    assert parse_tractor_data("Case IH 7120 Magnum").get("make") == "Case IH"
    assert parse_tractor_data("2005 Case IH MX240 4wd").get("make") == "Case IH"


def test_english_case_with_a_price_nearby_is_still_rejected():
    # The number is real but does not sit against the keyword, so it is
    # not corroboration. This is the false positive the guard exists for.
    assert parse_tractor_data(
        "selling in case anyone wants it, 500 obo").get("make") is None


def test_english_same_with_a_number_nearby_is_still_rejected():
    assert parse_tractor_data(
        "in the same condition as before, 2 of them, 800 firm"
    ).get("make") is None


def test_ford_with_no_number_after_it_is_still_rejected():
    assert parse_tractor_data("Ford tractor, good shape").get("make") is None


def test_year_after_ambiguous_keyword_is_not_treated_as_a_model():
    # "Ford 1985" parses via the YEAR signal, not the model signal; the
    # model must not come back as the year.
    r = parse_tractor_data("Ford 1985")
    assert r["make"] == "Ford"
    assert r["year"] == 1985
    assert r["model"] is None


# --- Regression: the pre-existing brands are untouched ------------------
#
# Every brand keyword as it stood at HEAD (0f42962) — the original table
# plus the thirteen Mert added in that commit. Pinned literally rather
# than imported from parsing, so that an accidental edit to
# BRAND_KEYWORDS fails here instead of silently agreeing with itself.
# The guard change in this commit must not move any of them.

PRE_EXISTING_BRANDS = {
    "john deere": "John Deere",
    "case ih": "Case IH",
    "international harvester": "International Harvester",
    "international": "International Harvester",
    "kubota": "Kubota",
    "new holland": "New Holland",
    "massey ferguson": "Massey Ferguson",
    "ford": "Ford",
    "fendt": "Fendt",
    "claas": "CLAAS",
    "agco": "AGCO",
    "versatile": "Versatile",
    "buhler": "Buhler",
    "steyr": "Steyr",
    "zetor": "Zetor",
    "same": "SAME",
    "deutz": "Deutz-Fahr",
    "caterpillar": "Caterpillar",
    "farmall": "Farmall",
    "ih": "International Harvester",
    "jd": "John Deere",
    "bobcat": "Bobcat",
    "kioti": "Kioti",
    "terex": "Terex",
    "genie": "Genie",
    "hagie": "Hagie",
    "rogator": "RoGator",
    "timpte": "Timpte",
    "batco": "Batco",
    "agrimetal": "Agrimetal",
}


def test_pre_existing_brand_table_still_maps_the_same_way():
    for keyword, brand in PRE_EXISTING_BRANDS.items():
        assert keyword in parsing.BRAND_KEYWORDS, "dropped: " + keyword
        assert parsing.BRAND_KEYWORDS[keyword] == brand, keyword


def test_pre_existing_brands_parse_identically_with_a_year():
    """Every pre-existing brand still parses from a realistic title."""
    for keyword, brand in PRE_EXISTING_BRANDS.items():
        text = "2015 %s 4450 tractor, 1200 hours" % keyword
        assert parse_tractor_data(text).get("make") == brand, text


def test_pre_existing_unambiguous_brands_need_no_corroboration():
    """Only "ford"/"same"/"case" are gated; the rest never were."""
    for keyword, brand in PRE_EXISTING_BRANDS.items():
        if keyword in parsing.AMBIGUOUS_KEYWORDS:
            continue
        text = keyword + " for sale"
        assert parse_tractor_data(text).get("make") == brand, text


def test_bush_hog_is_still_not_a_brand():
    assert parse_tractor_data("Bush Hog 2615 rotary cutter").get("make") is None
