"""The phone extractor, tested as the browser actually receives it.

extractPhone lives in the dashboard's inline JavaScript, so testing a
Python re-implementation would test a copy, not the thing that ships.
These tests pull the real function out of the rendered page and run it
under node.

WHY IT IS STRICT: the first version matched loose digit runs and was
wrong on 4 of the 8 numbers it found across the 431 delivered listings —
it welded a ZIP to the line beneath it, returned an 8-digit engine serial
as a phone, and truncated a 10-digit number to 9. A rep dialling a number
we invented is worse than a rep seeing no number, so every case below
that cannot be proven a valid NANP number must extract nothing.
"""
import json
import shutil
import subprocess
import tempfile

import pytest

import dashboard

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="node is not installed")


@pytest.fixture(scope="module")
def js_path():
    """The real extractPhone, lifted from the rendered dashboard HTML."""
    html = dashboard.dashboard_html() if hasattr(dashboard, "dashboard_html") else None
    if html is None:
        from fastapi.testclient import TestClient
        users = dashboard._users
        if users.by_username("phonetest") is None:
            users.create("phonetest", "correct-horse-battery", role="admin")
        client = TestClient(dashboard.app, follow_redirects=False)
        client.post("/login", data={"username": "phonetest",
                                    "password": "correct-horse-battery"})
        html = client.get("/").text
    start = html.index("// ----- Fix 4")
    end = html.index("\n}", html.index("    return null;\n}", start)) + 2
    path = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
    path.write(html[start:end])
    path.close()
    return path.name


def extract(js_path, text):
    out = subprocess.run(
        ["node", "-e",
         "eval(require('fs').readFileSync(process.argv[1],'utf8'));"
         "const t=JSON.parse(process.argv[2]);"
         "console.log(JSON.stringify(extractPhone(t)))",
         js_path, json.dumps(text)],
        capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip())


def extract_from(js_path, listing):
    """extractPhoneFrom — the whole-listing entry point the table uses."""
    out = subprocess.run(
        ["node", "-e",
         "eval(require('fs').readFileSync(process.argv[1],'utf8'));"
         "const l=JSON.parse(process.argv[2]);"
         "console.log(JSON.stringify(extractPhoneFrom(l)))",
         js_path, json.dumps(listing)],
        capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip())


def test_the_shipped_javascript_parses(js_path):
    """A stray escape in the surrounding Python string would break the
    whole dashboard script, not just this function."""
    assert extract(js_path, "call 817-919-6129") == "(817) 919-6129"


# --- real numbers from the delivered corpus ---------------------------

@pytest.mark.parametrize("text,expected", [
    ("If interested call 817-919-6129", "(817) 919-6129"),
    ("1601 Jacksboro Hwy Fort Worth 76135\n817-237-6641", "(817) 237-6641"),
    ("Gainesville,Tx\n   \U0001F4DE940-336-4100\n", "(940) 336-4100"),
    ("Phone Ken at (469) 408-7850.", "(469) 408-7850"),
    ("Call or text: 574-527-7015", "(574) 527-7015"),
])
def test_real_numbers_are_extracted_and_normalised(js_path, text, expected):
    assert extract(js_path, text) == expected


# --- the four the old extractor got wrong -----------------------------

def test_zip_is_not_welded_to_the_number_on_the_next_line(js_path):
    """Old result: "76135\\n817-237". The ZIP and the number are on two
    lines, and the real number is the whole of the second one."""
    assert extract(js_path, "Fort Worth 76135\n817-237-6641") == "(817) 237-6641"


def test_an_engine_serial_is_not_a_phone_number(js_path):
    """Old result: "80114108"."""
    assert extract(js_path, "Color White\nEngine Serial 80114108\nFuel Diesel") is None


def test_a_nine_digit_run_is_rejected_not_truncated(js_path):
    """Old result: "214-901-325" — the source itself is obfuscated
    ("325one"), so there is no valid number to find."""
    assert extract(js_path, "Van Alstyne, TX 75495 \n\n214-901-325one \n\n") is None


def test_a_zip_plus_area_code_across_a_newline_is_rejected(js_path):
    """Old result: "46804\\n260"."""
    assert extract(js_path, "Fort Wayne, IN 46804\n260") is None


# --- NANP structure ---------------------------------------------------

@pytest.mark.parametrize("bad", [
    "call 123-456-7890",      # area code starts 1
    "call 911-555-1234",      # N11 area code
    "call 817-911-1234",      # N11 exchange
    "call 817-055-1234",      # exchange starts 0
    "call 555-0123",          # too short
    "call 1234567",           # 7 digits
    "call 12345678901234",    # far too long
    "ref 8171234567890",      # inside a longer digit run
    "call 817-555-0123",      # fictional 555-01xx range
    "no numbers here at all",
    "",
])
def test_invalid_numbers_extract_nothing(js_path, bad):
    assert extract(js_path, bad) is None


@pytest.mark.parametrize("good,expected", [
    ("call 1-817-919-6129", "(817) 919-6129"),      # leading country code
    ("call +1 817 919 6129", "(817) 919-6129"),
    ("call 817.919.6129", "(817) 919-6129"),
    ("call (817)919-6129", "(817) 919-6129"),
])
def test_accepted_formats_all_normalise_to_one_display_form(js_path, good, expected):
    assert extract(js_path, good) == expected


def test_a_match_may_not_span_a_newline(js_path):
    """The separator class excludes newlines, so no match can join two
    lines. This is what stopped the ZIP-welding."""
    assert extract(js_path, "817\n919\n6129") is None
    assert extract(js_path, "817-919\n6129") is None


# --- asterisk separators ----------------------------------------------
#
# Sellers obfuscate numbers to get them past Facebook's filter. An
# asterisk-separated number is still held to every other rule, so
# allowing it cannot loosen what counts as valid.

def test_asterisk_separated_numbers_are_extracted(js_path):
    """From the corpus: "Fort Wayne, IN 46804\n260*432*9438"."""
    assert extract(js_path, "Fort Wayne, IN 46804\n260*432*9438") == "(260) 432-9438"


@pytest.mark.parametrize("good,expected", [
    ("call 817*919*6129", "(817) 919-6129"),
    ("call 817*919-6129", "(817) 919-6129"),
    ("call 1*817*919*6129", "(817) 919-6129"),
])
def test_asterisk_mixes_with_the_other_separators(js_path, good, expected):
    assert extract(js_path, good) == expected


@pytest.mark.parametrize("bad", [
    "call 123*456*7890",       # still must be a valid area code
    "call 817*911*1234",       # still no N11 exchange
    "serial 80114108*22",      # still not part of a longer run
    "817*919\n6129",           # still may not span a newline
])
def test_asterisk_does_not_relax_any_other_rule(js_path, bad):
    assert extract(js_path, bad) is None


# --- title as well as description -------------------------------------
#
# "John Deere 1025R. TLB. 817-237-6641" carries the number in the title.

def test_a_number_in_the_title_is_found(js_path):
    assert extract_from(js_path, {
        "title": "John Deere 1025R. TLB. 817-237-6641",
        "description": "Runs great.",
    }) == "(817) 237-6641"


def test_the_description_is_still_read_when_the_title_has_none(js_path):
    assert extract_from(js_path, {
        "title": "1963 John Deere 1010 Special",
        "description": "Phone Ken at (469) 408-7850.",
    }) == "(469) 408-7850"


def test_the_title_wins_when_both_carry_a_number(js_path):
    """A number in the title was typed there as the contact route."""
    assert extract_from(js_path, {
        "title": "Tractor 817-237-6641",
        "description": "Yard line 940-336-4100",
    }) == "(817) 237-6641"


def test_a_model_number_in_a_title_is_not_a_phone(js_path):
    """Titles are dense with model numbers; none may become a phone."""
    for title in ["2019 John Deere 5075E", "Case IH 7120 Magnum",
                  "Kubota M7060 4WD 2012", "Ford 340A loader",
                  "2013 New Holland TD5050 Tractor  1198 Hours"]:
        assert extract_from(js_path, {"title": title, "description": ""}) is None


def test_a_listing_with_neither_field_is_safe(js_path):
    assert extract_from(js_path, {}) is None
    assert extract_from(js_path, {"title": None, "description": None}) is None
