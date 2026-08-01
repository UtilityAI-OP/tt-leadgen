"""
Equipment category tagging.

The mapping is a HEURISTIC over seller-written free text, not truth. These
tests pin it against real listing titles returned by the provider on
2026-07-28 (snapshots sd_ms5crxb4u76uz4c0v and sd_ms5d541gmzn4j4ehh) so
that a change to the patterns has to face the actual data.
"""
import pytest

from equipment_category import (
    detect_category, tag_listing, is_enabled, summarize, ALL_CATEGORIES,
    TRACTOR, SKID_STEER, COMBINE, IMPLEMENT, TRUCK, MOWER, UNKNOWN,
    PLANTER, SPRAYER, TILLAGE, HAY,
)
from search_config import SearchConfig, InvalidSearchConfigError


def L(title, description=""):
    return {"title": title, "description": description}


# --- real titles from the measured snapshots ---------------------------

@pytest.mark.parametrize("title,expected", [
    # Genuine tractors, none containing the word "tractor"
    ("2012 John Deere 4940", TRACTOR),
    ("Case IH Magnum 340", TRACTOR),
    ("2014 Massey Ferguson 1840", TRACTOR),
    ("2012 John Deere 7260R", TRACTOR),
    ("2018 Mahindra 1526", TRACTOR),
    ("Tractor Ford 545D", TRACTOR),
    # Not tractors
    ("Bobcat 773", SKID_STEER),
    ("Bobcat 440b", SKID_STEER),
    ("2006 International Box Truck dt466", TRUCK),
    ("2018 Ford F650 Flatbed", TRUCK),
    # A disc is tillage, not a generic attachment. Reclassified when the
    # row-crop classes were added.
    ("IHC 470 DISC", TILLAGE),
    ("Post hole digger", IMPLEMENT),
    ("Three Point Bale Spear Category 3", IMPLEMENT),
    ("Tractor Hay Bale Transporter", IMPLEMENT),
    ("9.5/9-24 tires and rims", IMPLEMENT),
    ('2025 HUSTLER RAPTOR XD 54"', MOWER),
    ("John Deere Snow Thrower", MOWER),
    ("Vintage red tractor seat Massey Ferguson", IMPLEMENT),
    # Genuinely unclassifiable
    ("Tons of football cards", UNKNOWN),
    ("Fire pits", UNKNOWN),
    ("Chapeadora, corta cesped de 40v nueva en su caja", UNKNOWN),
])
def test_real_listing_titles(title, expected):
    assert detect_category(L(title)) == expected


# --- the description-hijack bug ----------------------------------------

HIGH_VALUE_REAL_LISTINGS = [
    (
        "Case IH Magnum 340",
        "2012 magnum 340 tractor, 4463 hours, 480/80R50 duals, 380/80R38 duals, "
        "Luxury Cab, Leather Seat, Electric Mirrors, Cab Suspension, Radar",
        160000,
    ),
    (
        "2012 John Deere 7260R",
        "2012 John Deere 7260R, 7400hrs, John Deere manufactured transmission, "
        "50k transmission, TLS front axle, 3pt hitch, PTO",
        112000,
    ),
    (
        "CASE IH MAGNUM 280 TRACTOR",
        "Case IH Magnum 280, front duals, loader bucket available, 3pt",
        123456,
    ),
]


@pytest.mark.parametrize("title,description,price", HIGH_VALUE_REAL_LISTINGS)
def test_high_value_tractors_are_not_misfiled_as_attachments(title, description, price):
    """THE regression. These are the three most valuable machines in the
    live Nebraska snapshots — and the client's revenue is a percentage of
    hammer price, so they are the best leads the system has ever seen.

    Matching title+description together filed all three as `implement`,
    because a tractor's own spec list mentions "Leather Seat", "3pt" and
    "bucket". Classification reads the TITLE first.
    """
    assert detect_category(L(title, description)) == TRACTOR


def test_description_is_still_used_when_the_title_says_nothing():
    """Title-first must not mean title-only — a bare model number with a
    descriptive body should still classify."""
    assert detect_category(L("Reduced!!", "John Deere 4440 tractor, 5000 hours")) == TRACTOR
    assert detect_category(L("For sale", "16 row planter, ready to go")) == PLANTER


# --- row-crop classes ---------------------------------------------------

@pytest.mark.parametrize("title,expected", [
    ("John Deere 1770NT 16 row planter", PLANTER),
    ("Great Plains air seeder", PLANTER),
    ("JD 1590 grain drill", PLANTER),
    ("Apache AS1240 self propelled sprayer", SPRAYER),
    ("Anhydrous applicator bar", SPRAYER),
    ("Case IH 4412F 12 row corn head", COMBINE),
    ("John Deere S680 combine", COMBINE),
    ("Brent 1194 grain cart", COMBINE),
    ("Krause 4850 disk ripper", TILLAGE),
    ("Field cultivator 32 ft", TILLAGE),
    ("Sunflower vertical tillage", TILLAGE),
    ("John Deere 568 round baler", HAY),
    ("New Holland H7150 mower conditioner", HAY),
    ("Vermeer hay rake", HAY),
    ("MacDon M155 windrower", HAY),
])
def test_row_crop_classes_are_covered(title, expected):
    """The mapping was built against a tractor-focused snapshot. The
    client wants farm machinery broadly, so these classes have to
    resolve rather than falling into `implement` or `unknown`."""
    assert detect_category(L(title)) == expected


def test_hay_machines_beat_the_generic_patterns():
    """"mower conditioner" is hay equipment, not a mower; "hay rake" is
    hay equipment, not a generic rake. Both depend on CATEGORY_ORDER."""
    assert detect_category(L("mower conditioner")) == HAY
    assert detect_category(L("hay rake")) == HAY
    assert detect_category(L("landscape rake")) == IMPLEMENT
    assert detect_category(L("zero turn mower")) == MOWER


def test_bale_handling_attachments_stay_implements():
    """A bale spear is an attachment, not a hay machine."""
    assert detect_category(L("Three Point Bale Spear Category 3")) == IMPLEMENT
    assert detect_category(L("Tractor Hay Bale Transporter")) == IMPLEMENT


def test_specific_machine_beats_the_brand_fallback():
    """Order is load-bearing: a John Deere combine is a combine, even
    though John Deere is in the tractor brand list."""
    assert detect_category(L("John Deere S680 combine")) == COMBINE
    assert detect_category(L("Case IH 8240 combine, 1200 hours")) == COMBINE


def test_bobcat_brand_alone_is_not_enough_for_skid_steer():
    """Bobcat makes compact tractors too, so the bare brand must not
    force a skid-steer classification — the model shape does."""
    assert detect_category(L("Bobcat CT2025 compact tractor")) == TRACTOR


# --- unknown is first-class --------------------------------------------

def test_unknown_is_never_silently_a_real_category():
    """A listing matching nothing must be UNKNOWN, not filed under a
    real category. Manufacturing a classification the text does not
    support is the failure class this project exists to unpick."""
    assert detect_category(L("")) == UNKNOWN
    assert detect_category({}) == UNKNOWN
    assert detect_category(L("miscellaneous farm stuff")) == UNKNOWN


def test_unknown_is_a_selectable_category():
    """It has to be selectable, or enabling enforcement would silently
    drop every unclassifiable listing."""
    assert UNKNOWN in ALL_CATEGORIES


def test_tag_listing_writes_the_field():
    listing = L("2012 John Deere 4940")
    assert tag_listing(listing) == TRACTOR
    assert listing["equipment_category"] == TRACTOR


# --- enforcement is opt-in ---------------------------------------------

def test_enforcement_off_keeps_everything():
    """The default. The client should see a Bobcat and choose to exclude
    it, rather than never see it and never learn it was dropped."""
    for cat in ALL_CATEGORIES:
        assert is_enabled(cat, ["tractor"], require_known=False) is True


def test_enforcement_on_filters_to_the_enabled_set():
    assert is_enabled(TRACTOR, [TRACTOR], require_known=True) is True
    assert is_enabled(TRUCK, [TRACTOR], require_known=True) is False
    assert is_enabled(SKID_STEER, [TRACTOR, SKID_STEER], require_known=True) is True


def test_enforcement_with_empty_set_does_not_black_hole():
    assert is_enabled(TRACTOR, [], require_known=True) is True


def test_config_rejects_enforcement_with_no_categories():
    """Belt and braces: the config layer refuses the combination up front
    so it cannot be saved at all."""
    raw = {
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "score_threshold": 65, "limit_per_input": 10,
        "run_frequency": "daily", "enabled": True,
        "equipment_categories": [], "require_known_category": True,
    }
    with pytest.raises(InvalidSearchConfigError) as e:
        SearchConfig.validated(raw)
    assert "discard every listing" in str(e.value)


def test_config_defaults_to_all_categories_and_enforcement_off():
    cfg = SearchConfig.validated({
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "score_threshold": 65, "limit_per_input": 10,
        "run_frequency": "daily", "enabled": True,
    })
    assert cfg.require_known_category is False
    assert set(cfg.equipment_categories) == set(ALL_CATEGORIES)


def test_config_rejects_an_unknown_category_key():
    with pytest.raises(InvalidSearchConfigError):
        SearchConfig.validated({
            "search_cities": [{"city": "Grand Island", "state": "NE"}],
            "allowed_states": ["NE"], "keywords": ["tractor"],
            "score_threshold": 65, "limit_per_input": 10,
            "run_frequency": "daily", "enabled": True,
            "equipment_categories": ["bulldozer"],
        })


def test_summarize_counts_by_category():
    listings = [L("2012 John Deere 4940"), L("Case IH Magnum 340"), L("Bobcat 773")]
    for l in listings:
        tag_listing(l)
    assert summarize(listings) == {TRACTOR: 2, SKID_STEER: 1}
