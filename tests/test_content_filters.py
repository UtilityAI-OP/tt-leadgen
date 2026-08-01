"""
Post-fetch content filters.

The keyword rules are asymmetric on purpose, and the asymmetry was found
the expensive way: a live scan on 2026-07-28 fetched 25 records, admitted
19 as in-market, and then stored ZERO, because a local keyword
requirement threw away every listing that cleared the price band.
"""
import pytest

from config import price_within
from pipeline import matches_keywords, within_year_range


def L(title="", description="", **kw):
    d = {"title": title, "description": description}
    d.update(kw)
    return d


# --- keywords: search-side only ----------------------------------------

REAL_TITLES_WITHOUT_THE_WORD_TRACTOR = [
    "2012 John Deere 4940",
    "Case IH Magnum 340",
    "2014 Massey Ferguson 1840",
    "Bobcat 773",
    "Capello 12 N",
    "2018 Ford F650 Flatbed",
]


@pytest.mark.parametrize("title", REAL_TITLES_WITHOUT_THE_WORD_TRACTOR)
def test_keywords_are_not_re_applied_locally(title):
    """Every title here is a REAL listing returned by the provider for
    the keyword "tractor" (snapshot sd_ms5crxb4u76uz4c0v, 2026-07-28).
    None contains the word. Requiring it locally dropped 13 of 19
    in-market listings and took the scan's yield to zero.
    """
    assert matches_keywords(L(title), ["tractor"], []) is True


def test_exclusions_are_enforced_locally():
    """The provider has no exclusion mechanism, so this is the only place
    it can happen."""
    assert matches_keywords(L("Toy tractor for kids"), ["tractor"], ["toy"]) is False
    assert matches_keywords(L("John Deere 4450"), ["tractor"], ["toy"]) is True


def test_exclusions_check_the_description_too():
    listing = L("John Deere 4450", "This is a 1/32 scale model, not a real machine")
    assert matches_keywords(listing, ["tractor"], ["1/32"]) is False


def test_exclusions_are_case_insensitive():
    assert matches_keywords(L("TOY TRACTOR"), ["tractor"], ["toy"]) is False


def test_no_exclusions_keeps_everything():
    assert matches_keywords(L("anything at all"), ["tractor"], []) is True
    assert matches_keywords(L("anything at all"), ["tractor"], None) is True


# --- price: nullable bounds mean unbounded ------------------------------

def test_price_bounds_filter_the_observed_extremes():
    """Real prices from the same snapshot: accessories at $15-$300 and
    big machines at $112k-$160k both fall outside a 5k-70k band."""
    for cheap in ["$15", "$95", "$150", "$300", "$3500"]:
        assert price_within(cheap, 5000, 70000) is False
    for dear in ["$112000", "$160000"]:
        assert price_within(dear, 5000, 70000) is False
    for good in ["$21000", "$32500", "$50000", "$42000", "$5899", "$24500"]:
        assert price_within(good, 5000, 70000) is True


def test_null_price_bound_means_unbounded_not_defaulted():
    """A null bound must mean 'no limit', NOT 'fall back to the scoring
    constant' — the config field is nullable and has to mean what it says."""
    assert price_within("$160000", 5000, None) is True
    assert price_within("$15", None, 70000) is True
    assert price_within("$999999", None, None) is True


# --- year: unparseable is KEPT, unlike location -------------------------

def test_unparseable_year_is_kept():
    """Deliberately opposite to an unparseable LOCATION, which is
    rejected. A missing year is common in genuine listings; a missing
    location could hide out-of-state inventory, which is the defect this
    whole change exists to fix."""
    assert within_year_range(L("John Deere 4450", "no year given"), 1990, 2020) is True


def test_year_range_filters_when_parseable():
    old = L("1985 John Deere 4450", "1985 model")
    assert within_year_range(old, 2000, 2020) is False
    assert within_year_range(old, 1980, 1990) is True


def test_no_year_bounds_means_no_year_filtering():
    assert within_year_range(L("1985 John Deere 4450"), None, None) is True
