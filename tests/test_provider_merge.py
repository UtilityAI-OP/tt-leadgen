"""
A re-save must never destroy data.

store.PROVIDER_FIELDS already established that only provider-owned
fields are overwritten and everything of ours survives. These tests pin
the second half of that rule, which was missing: a provider field the
provider did not report this time must not blank the value we hold.

The live bug: `normalized` is built with a fixed set of keys, so an
absent field arrives as an explicit None rather than being missing. Every
re-save therefore wrote None over whatever was stored.
`equipment_category` is derived by equipment_category.tag_listing rather
than supplied by Bright Data, so any caller re-saving a plain provider
record destroyed the client's own tagging — and a price change is the
commonest listing update there is.
"""
import tempfile

import pytest

from store import Store


BASE = {
    "id": "L1",
    "title": "2013 John Deere 6150R",
    "price": "$62000",
    "location": "Ames, IA",
    "description": "runs well",
    "url": "https://example.com/l1",
}


def store():
    return Store(data_dir=tempfile.mkdtemp())


def test_a_price_change_does_not_wipe_the_equipment_category():
    """THE REGRESSION. equipment_category is derived, not scraped, so a
    raw provider record carries None for it — and a price drop, the
    strongest buying signal and the likeliest update, wrote that None
    straight over the client's tag."""
    s = store()
    s.save_listing(dict(BASE, equipment_category="tractor"))
    assert s.get_listing("L1")["equipment_category"] == "tractor"

    s.save_listing(dict(BASE, price="$59900"))  # a price DROP, no category

    assert s.get_listing("L1")["equipment_category"] == "tractor"
    assert s.get_listing("L1")["price"] == 59900.0


def test_a_re_save_at_the_same_price_does_not_wipe_it_either():
    s = store()
    s.save_listing(dict(BASE, equipment_category="combine"))
    s.save_listing(dict(BASE))  # same price, no category
    assert s.get_listing("L1")["equipment_category"] == "combine"


def test_a_real_category_still_refreshes():
    """The guard must not freeze the field. On the scan path
    tag_listing puts a real category on the raw record, and that must
    still win."""
    s = store()
    s.save_listing(dict(BASE, equipment_category="tractor"))
    s.save_listing(dict(BASE, price="$58000", equipment_category="combine"))
    assert s.get_listing("L1")["equipment_category"] == "combine"


@pytest.mark.parametrize("field,value", [
    ("equipment_category", "tractor"),
    ("category", "Heavy Equipment"),
    ("condition", "Used - good"),
    ("brand", "John Deere"),
    ("currency", "USD"),
    ("seller_name", "A Seller"),
    ("is_sold", True),
    ("source_timestamp", "2026-08-01T00:00:00"),
])
def test_no_provider_field_is_blanked_by_an_omission(field, value):
    """One rule, every provider field, both merge branches. The
    same-price branch used to protect five of these by name and the
    price-change branch protected none."""
    s = store()
    s.save_listing(dict(BASE, **{field: value}))
    assert s.get_listing("L1")[field] == value

    s.save_listing(dict(BASE, price="$55000"))   # price-change branch
    assert s.get_listing("L1")[field] == value, f"{field} lost on a price change"

    s.save_listing(dict(BASE, price="$55000"))   # same-price branch
    assert s.get_listing("L1")[field] == value, f"{field} lost on a re-save"


def test_a_sold_flag_still_arrives():
    """The guard must not stop is_sold going True — sale detection is
    the whole point of that field."""
    s = store()
    s.save_listing(dict(BASE))
    assert s.get_listing("L1").get("is_sold") is None
    s.save_listing(dict(BASE, is_sold=True))
    assert s.get_listing("L1")["is_sold"] is True


def test_our_own_fields_still_survive_a_price_change():
    """The original PROVIDER_FIELDS guarantee, unchanged."""
    s = store()
    s.save_listing(dict(BASE))
    rows = s._read_listings()
    rows[0].update({
        "crm_pushed_at": "2026-07-24T00:00:00",
        "alert_suppressed": "pre-geo-fix targeting",
        "crm_push_suppressed": "pre-geo-fix targeting",
        "make": "John Deere", "year": 2013,
        "contact_status": "CONTACTED",
    })
    s._write_listings(rows)

    s.save_listing(dict(BASE, price="$59900"))

    after = s.get_listing("L1")
    assert after["crm_pushed_at"] == "2026-07-24T00:00:00"
    assert after["alert_suppressed"] == "pre-geo-fix targeting"
    assert after["crm_push_suppressed"] == "pre-geo-fix targeting"
    assert after["make"] == "John Deere"
    assert after["contact_status"] == "CONTACTED"


# --- brand parsing: the additions --------------------------------------

import parsing  # noqa: E402


BRAND_CASES = [
    # (listing text, expected make) — each drawn from the real stored
    # inventory, where these previously parsed no make at all and so
    # could never be valued.
    ("2018 Mahindra 1526", "Mahindra"),
    ("2015 Branson 2400", "Branson"),
    ("2021 BadBoy 4035 tractor", "Bad Boy"),
    ("Bad Boy 3026 Hydrostat Tractor", "Bad Boy"),
    ("2019 Yanmar 424 with loader", "Yanmar"),
    ("2020 TYM T264 tractor", "TYM"),
    ("1964 Oliver 1800", "Oliver"),
    ("1974 Alis Chalmers series 200 tractor", "Allis-Chalmers"),
    ("Allis Chalmers 7000 diesel", "Allis-Chalmers"),
    ("Komatsu D31 dozer", "Komatsu"),
    # Seller misspellings, as actually typed on Marketplace.
    ("2019 John Deer 1025r", "John Deere"),
    ("2016 Kabota L3901 4wd", "Kubota"),
    ("1986 Massey 282", "Massey Ferguson"),
    ("Massy Ferguson 135", "Massey Ferguson"),
]


@pytest.mark.parametrize("text,expected", BRAND_CASES)
def test_recurring_real_brands_are_recognised(text, expected):
    assert parsing.parse_tractor_data(text)["make"] == expected


def test_the_correct_spelling_still_wins_over_the_misspelling():
    """"john deer" must not shadow "john deere". Longest-first ordering
    plus the word boundary after "deer" keeps them apart."""
    assert parsing.parse_tractor_data("2019 John Deere 5075E")["make"] == "John Deere"
    assert parsing.parse_tractor_data("2019 John Deer 5075E")["make"] == "John Deere"


def test_case_ih_still_wins_over_bare_case():
    """"case" was added for the 15 listings that say only "Case". The
    longer "case ih" key is still tried first."""
    assert parsing.parse_tractor_data("2005 Case IH MX240 4wd")["make"] == "Case IH"
    assert parsing.parse_tractor_data("1998 Case 580D backhoe")["make"] == "Case IH"


def test_case_alone_needs_a_tractor_signal():
    """"case" is an ordinary English word, so it is guarded like "ford"
    and "same": it needs a year or an hours figure alongside it."""
    assert "case" in parsing.AMBIGUOUS_KEYWORDS
    assert parsing.parse_tractor_data("selling in case anyone wants it")["make"] is None


def test_the_additions_did_not_disturb_the_existing_table():
    """Additive only. Every brand that parsed before must still parse to
    exactly the same value."""
    unchanged = [
        ("2013 John Deere 6150R", "John Deere"),
        ("Kubota L2800 HST 4WD", "Kubota"),
        ("1086 IH Tractor", "International Harvester"),
        ("2003 New Holland tn 65", "New Holland"),
        ("1986 Massey Ferguson 282", "Massey Ferguson"),
        ("Kioti CK2610", "Kioti"),
        ("Bobcat S650 skid steer", "Bobcat"),
        ("Caterpillar 262C", "Caterpillar"),
        ("Farmall Super A", "Farmall"),
    ]
    for text, expected in unchanged:
        assert parsing.parse_tractor_data(text)["make"] == expected, text
