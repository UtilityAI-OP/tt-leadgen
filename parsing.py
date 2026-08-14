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
}

# Short/ambiguous brand keywords that collide with common English words
# ("ford" inside "affordable" was already fixed by \b...\b, but "same" as
# in "in the same condition" is a real standalone word both as the brand
# and as the pronoun). These require another tractor-ish signal (a parsed
# year or hours figure) nearby before being trusted.
AMBIGUOUS_KEYWORDS = {"same", "ford"}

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
        if keyword in AMBIGUOUS_KEYWORDS and result["year"] is None and result["hours"] is None:
            continue
        result["make"] = brand
        break

    # 4. Model: look for a token that actually looks like an equipment
    # model number (letters+digits together, e.g. "4450", "M7060"),
    # instead of grabbing the first word after the brand (which used to
    # pick up filler like "the" or "runs").
    model_pattern = re.compile(r'\b([a-z]{0,3}\d{2,5}[a-z]{0,3})\b')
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