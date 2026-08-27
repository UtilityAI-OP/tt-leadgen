import re
from typing import Dict, Optional, Tuple

# Common tractor brand keywords.
BRAND_KEYWORDS = {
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

    # ---------------------------------------------------------------
    # ADDITIONS. Every entry below was found by counting capitalised
    # tokens in the titles of the 431 stored listings that parsed NO
    # make at all — i.e. these are brands the real inventory contains
    # and this table did not. The count from that survey is in each
    # comment.
    #
    # A listing with no `make` can never be valued: IronValue requires
    # manufacturer + model + year, and ironvalue_client._build_request
    # correctly returns None rather than guessing. So every brand
    # missing from this table is a permanently unvaluable listing.
    #
    # Additive only — nothing above is reordered or reworded, and the
    # _SORTED_BRANDS longest-first rule keeps multi-word brands winning
    # over any shorter overlapping key.
    # ---------------------------------------------------------------
    "mahindra": "Mahindra",          # 23 listings — the largest single gap
    "yanmar": "Yanmar",              # 11
    "tym": "TYM",                    # 11
    "branson": "Branson",            # 7
    "bad boy": "Bad Boy",            # 6 (spaced)
    "badboy": "Bad Boy",             # 4 (unspaced)
    "allis chalmers": "Allis-Chalmers",   # 4
    "allis-chalmers": "Allis-Chalmers",
    "allis": "Allis-Chalmers",       # 3, appears without "Chalmers"
    "komatsu": "Komatsu",            # 2
    "oliver": "Oliver",              # 2

    # MISSPELLINGS AND SHORT FORMS, as actually typed by sellers.
    # Facebook Marketplace titles are hand-typed by farmers, not picked
    # from a catalogue, so these are not edge cases — "John Deer" alone
    # accounts for 4 listings that were worth nothing to us.
    #
    # "john deer" cannot shadow "john deere": \b after "deer" does not
    # match inside "deere", and the longest-first ordering tries the
    # correct spelling first regardless.
    "john deer": "John Deere",       # 4
    "kabota": "Kubota",              # 4
    "massey": "Massey Ferguson",     # 3, appears without "Ferguson"
    "massy ferguson": "Massey Ferguson",
    "massy": "Massey Ferguson",      # 2
    "massey furgeson": "Massey Ferguson",
    "furgeson": "Massey Ferguson",
    "alis chalmers": "Allis-Chalmers",
    "deutz-fahr": "Deutz-Fahr",

    # "case" without "IH". 15 listings say just "Case", and "case ih"
    # is longer so it is still tried first and still wins where both
    # appear. Guarded as ambiguous below — "case" is an ordinary
    # English word ("in case", "case of oil") in a way "Mahindra" is
    # not.
    "case": "Case IH",               # 15
}

# Short/ambiguous brand keywords that collide with common English words
# ("ford" inside "affordable" was already fixed by \b...\b, but "same" as
# in "in the same condition" is a real standalone word both as the brand
# and as the pronoun). These require another tractor-ish signal (a parsed
# year or hours figure) nearby before being trusted.
# "case" joins them for the same reason: it is an ordinary English word
# ("in case", "a case of oil") as well as a tractor brand, so it needs a
# year or an hours figure alongside it before it counts. "mahindra",
# "yanmar", "branson" and the rest of the additions are not English
# words and need no such guard.
AMBIGUOUS_KEYWORDS = {"same", "ford", "case"}

# Longest keyword first so multi-word brands ("case ih") are tried before
# any shorter overlapping keyword.
_SORTED_BRANDS = sorted(BRAND_KEYWORDS.items(), key=lambda kv: -len(kv[0]))

# Filler words to exclude from model-number guessing.
_STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "very", "good", "great",
    "condition", "runs", "run", "works", "sale", "used", "new", "tractor",
    "hours", "hour", "hrs", "hr", "price", "firm", "obo", "cash", "only",
    "call", "text", "email", "location", "pickup", "delivery", "available",
}

# A token shaped like an equipment model number: letters+digits run
# together ("340a", "580d", "m7060") or a bare multi-digit block
# ("7000"). Shared by the ambiguity guard below and by model extraction
# in parse_tractor_data, so the two can never drift apart.
_MODEL_TOKEN = r'[a-z]{0,3}\d{2,5}[a-z]{0,3}'
_MODEL_TOKEN_RE = re.compile(r'\b(' + _MODEL_TOKEN + r')\b')

# A 4-digit year is model-shaped but is NOT a model: it is already its
# own corroborating signal, and treating "Ford 1985" as "make + model"
# would double-count it.
_YEAR_LIKE_RE = re.compile(r'19\d{2}|20[0-2]\d')


def _model_token_follows(text: str, keyword: str) -> bool:
    """Is the ambiguous `keyword` immediately followed by a model number?

    This is the third corroborating signal, alongside a parsed year and
    a parsed hours figure. "Ford 340A", "Case 580D" and "Ford 7000
    tractor" are unmistakably machines even with no year and no hours on
    the listing, because sellers write the make and the model number
    together, in that order, at the front of a title.

    Adjacency is the whole point and is deliberately strict. A looser
    "is there a model-shaped token anywhere in the text" test would read
    the "500" in "selling in case anyone wants it, 500 obo" as
    corroboration and hand back a Case IH, which is exactly the class of
    false positive AMBIGUOUS_KEYWORDS exists to prevent. Requiring the
    number to sit directly after the word keeps the English uses of
    "case", "ford" and "same" out, because English does not put a model
    number after them.
    """
    pattern = r'\b' + re.escape(keyword) + r'\s+(' + _MODEL_TOKEN + r')\b'
    for match in re.finditer(pattern, text):
        token = match.group(1)
        if token in _STOPWORDS:
            continue
        if _YEAR_LIKE_RE.fullmatch(token):
            continue
        return True
    return False


def parse_tractor_data(text: str) -> Dict:
    """
    Extract year, make, model, hours from a listing title/description.
    Returns a dict with keys: year, make, model, hours.
    """
    result = {"year": None, "make": None, "model": None, "hours": None}
    text = text.lower() if text else ""

    # 1. Year: look for 4-digit number between 1900 and current year+1
    year_match = re.search(r'\b(19\d{2}|20[0-2][0-9])\b', text)
    if year_match:
        result["year"] = int(year_match.group(1))

    # 2. Hours: look for numbers followed by "hrs", "hours", "hour"
    hours_match = re.search(r'\b(\d{2,5})\s*(hrs|hours|hour)\b', text)
    if hours_match:
        result["hours"] = int(hours_match.group(1))

    # 3. Make: match each brand keyword as a real standalone word (not a
    # substring), longest keyword first, so "ford" can't match inside
    # "affordable" and "same" can't match inside "same condition" unless
    # something else on the listing (year/hours) suggests it's genuinely
    # describing a SAME-brand tractor.
    for keyword, brand in _SORTED_BRANDS:
        if not re.search(r'\b' + re.escape(keyword) + r'\b', text):
            continue
        if (keyword in AMBIGUOUS_KEYWORDS
                and result["year"] is None
                and result["hours"] is None
                and not _model_token_follows(text, keyword)):
            continue
        result["make"] = brand
        break

    # 4. Model: look for a token that actually looks like an equipment
    # model number (letters+digits together, e.g. "4450", "M7060"),
    # instead of grabbing the first word after the brand (which used to
    # pick up filler like "the" or "runs").
    model_pattern = _MODEL_TOKEN_RE
    search_text = text
    if result["make"]:
        search_text = re.sub(r'\b' + re.escape(result["make"].lower()) + r'\b', ' ', search_text)

    candidates = [
        tok for tok in model_pattern.findall(search_text)
        if tok not in _STOPWORDS and not re.fullmatch(r'19\d{2}|20[0-2]\d', tok)
    ]
    if candidates:
        result["model"] = candidates[0].upper()

    return result