"""
Persisted search configuration — the single source of truth for what the
scraper looks for and where.

Everything here was hardcoded in config.py until now, which meant the
client's staff could not retarget the search without a code edit, and a
targeting mistake was invisible until someone read the results.

TWO GEOGRAPHIC CONCEPTS, deliberately named apart
-------------------------------------------------
`search_cities` is a provider SEED, not a filter. Bright Data's Facebook
Marketplace keyword-discovery input requires a `city` per input record,
but it biases results toward that city rather than restricting them.
Measured 2026-07-28 against dataset gd_lvt9iwuh6fbcwmx1a:
city="Grand Island" returned 10/18 Nebraska — the other 8 were Iowa,
Kansas, South Dakota, Oklahoma, North Carolina, New York and California.
See tests/test_search_config.py::test_search_cities_is_documented_as_a_seed.

`allowed_states` is the HARD filter, enforced locally after fetch on the
state suffix of each listing's own location string. It is what actually
keeps out-of-state inventory out. See in_market.py.

They are separate fields because they answer different questions: seed
from Grand Island but still accept Iowa listings is a legitimate setup,
and collapsing the two would make it unexpressible.

WHAT IS NOT HERE
----------------
`radius` is absent on purpose. It IS in the provider's input schema
(accepted where a nonsense field and `state` are both rejected), but it
does not filter: radius=25 around Grand Island returned Brainerd,
Minnesota and Excelsior Springs, Missouri, and Nebraska share was
unchanged (56% -> 57%). A stored field that looks like it constrains
geography while doing nothing is worse than no field.
Measured 2026-07-28; see docs in tests/test_search_config.py.
"""
import json
import os
import re
from typing import Any, Dict, List, Optional

from paths import DATA_DIR

CONFIG_FILENAME = "search_config.json"

RUN_FREQUENCIES = ("hourly", "every_6h", "daily")

# Scans per day for each frequency — used by the cost estimator.
RUNS_PER_DAY = {"hourly": 24, "every_6h": 4, "daily": 1}

# Bright Data's published pay-as-you-go list price, USD per record, as of
# 2026-07. This is a DEFAULT, not a confirmed rate: the API token in use
# gets 403 from /customer/balance, so the account's actual plan rate could
# not be read programmatically. The operator must confirm it against their
# Bright Data plan; the settings UI labels it as unverified.
#
# It replaces a $0.0025 constant that was inlined in main.py with no
# source of any kind.
DEFAULT_COST_PER_RECORD = 0.0015

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida",
    "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_NAMES_LOWER = {name.lower(): code for code, name in US_STATES.items()}


class InvalidSearchConfigError(ValueError):
    """Raised when a search configuration is missing or fails validation.

    Deliberately fatal. The provider validates almost nothing — it accepts
    any non-empty string as a city, including "Nebraska" and literal
    garbage — so a bad value produces a plausible-looking but wrong scan
    rather than an error. Every guard the operator gets is here, which is
    why this raises instead of falling back to a default.
    """


def _err(field: str, message: str) -> InvalidSearchConfigError:
    return InvalidSearchConfigError(f"search config: {field}: {message}")


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def looks_like_a_state(value: str) -> bool:
    """True when `value` is a US state name or 2-letter code.

    This is the guard for THE defect: SEARCH_CITY was set to "Nebraska"
    and passed to the provider's `city` field, which accepted it silently
    and returned 0 Nebraska listings out of 431 (315 were Texas). A state
    in a city field must be structurally impossible to save.
    """
    v = _clean_str(value).lower()
    if not v:
        return False
    return v in STATE_NAMES_LOWER or v.upper() in US_STATES


def _validate_int(value, field: str, minimum=None, maximum=None, allow_none=False):
    if value is None:
        if allow_none:
            return None
        raise _err(field, "is required")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _err(field, f"must be a number, got {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise _err(field, f"must be a whole number, got {value!r}")
    value = int(value)
    if minimum is not None and value < minimum:
        raise _err(field, f"must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise _err(field, f"must be <= {maximum}, got {value}")
    return value


def _validate_range(low, high, low_field: str, high_field: str):
    if low is not None and high is not None and low > high:
        raise _err(
            low_field,
            f"{low} is greater than {high_field} {high} — inverted range",
        )


def validate_cities(raw) -> List[Dict[str, str]]:
    """Validate search_cities: a non-empty array of {city, state}."""
    if not isinstance(raw, list) or not raw:
        raise _err("search_cities", "must be a non-empty list of {city, state}")
    out = []
    for i, entry in enumerate(raw):
        where = f"search_cities[{i}]"
        if not isinstance(entry, dict):
            raise _err(where, f"must be an object with city and state, got {entry!r}")
        city = _clean_str(entry.get("city"))
        state = _clean_str(entry.get("state")).upper()
        if not city:
            raise _err(f"{where}.city", "is required")
        if looks_like_a_state(city):
            raise _err(
                f"{where}.city",
                f"{city!r} is a US state, not a city. The provider accepts it "
                "silently and returns the wrong market — a scan configured "
                "with city='Nebraska' returned 0 Nebraska listings out of 431. "
                "Put the state in the `state` field and name an actual city.",
            )
        if "," in city:
            raise _err(
                f"{where}.city",
                f"{city!r} must be the city name only — the state belongs in "
                "the `state` field. The provider string is assembled from "
                "both by SearchConfig.provider_city().",
            )
        if not state:
            raise _err(
                f"{where}.state",
                "is required (2-letter code). A bare city name is silently "
                "resolved by the provider to a city of its choosing: seeding "
                "'Hastings' returned 236/300 Washington listings and 1 Nebraska.",
            )
        if state not in US_STATES:
            raise _err(f"{where}.state", f"{state!r} is not a US state code")
        out.append({"city": city, "state": state})
    return out


def validate_states(raw, field: str = "allowed_states") -> List[str]:
    if not isinstance(raw, list) or not raw:
        raise _err(field, "must be a non-empty list of 2-letter state codes")
    out = []
    for i, code in enumerate(raw):
        c = _clean_str(code).upper()
        if not c:
            raise _err(f"{field}[{i}]", "is blank")
        if c not in US_STATES:
            raise _err(f"{field}[{i}]", f"{code!r} is not a US state code")
        if c not in out:
            out.append(c)
    return out


def validate_keywords(raw, field: str, allow_empty: bool = False) -> List[str]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise _err(field, "must be a list of strings")
    out = []
    for i, kw in enumerate(raw):
        k = _clean_str(kw)
        if not k:
            raise _err(f"{field}[{i}]", "is blank")
        if k.lower() not in [o.lower() for o in out]:
            out.append(k)
    if not out and not allow_empty:
        raise _err(field, "must contain at least one keyword")
    return out


class SearchConfig:
    """One active search configuration."""

    def __init__(self, **kw):
        self.search_cities: List[Dict[str, str]] = kw.get("search_cities") or []
        self.allowed_states: List[str] = kw.get("allowed_states") or []
        self.keywords: List[str] = kw.get("keywords") or []
        self.excluded_keywords: List[str] = kw.get("excluded_keywords") or []
        self.price_min = kw.get("price_min")
        self.price_max = kw.get("price_max")
        self.year_min = kw.get("year_min")
        self.year_max = kw.get("year_max")
        self.score_threshold = kw.get("score_threshold")
        self.limit_per_input = kw.get("limit_per_input")
        self.run_frequency = kw.get("run_frequency", "daily")
        self.enabled = kw.get("enabled", True)
        self.equipment_categories: List[str] = kw.get("equipment_categories") or []
        # OFF by default, deliberately. The category mapping is a
        # heuristic over seller-written free text; enforcing it before
        # anyone has seen what it tags would silently discard listings
        # the client might well want. Tag first, enforce later.
        self.require_known_category = bool(kw.get("require_known_category", False))
        self.cost_per_record = kw.get("cost_per_record", DEFAULT_COST_PER_RECORD)
        # Flipped by the operator once they have checked their Bright Data
        # plan. Until then the UI shows the rate as unverified.
        self.cost_rate_confirmed = bool(kw.get("cost_rate_confirmed", False))

    # -- validation -----------------------------------------------------

    @classmethod
    def validated(cls, raw: Dict[str, Any]) -> "SearchConfig":
        """Build a config from a raw dict, raising on the first problem.

        Every field is checked here, at the boundary, because nothing
        downstream will: the provider accepts any non-empty city string
        without complaint (verified 2026-07-28 — "Nebraska" and
        "zzzz not a real place zzzz" both returned HTTP 200).
        """
        if not isinstance(raw, dict):
            raise _err("<root>", f"must be an object, got {type(raw).__name__}")

        cities = validate_cities(raw.get("search_cities"))

        allowed = raw.get("allowed_states")
        if allowed is None:
            # Default to the states present in the seed cities. Editable
            # independently afterwards — seeding from Grand Island while
            # accepting Iowa listings is a legitimate setup.
            allowed = []
            for c in cities:
                if c["state"] not in allowed:
                    allowed.append(c["state"])
        allowed = validate_states(allowed)

        price_min = _validate_int(raw.get("price_min"), "price_min", minimum=0, allow_none=True)
        price_max = _validate_int(raw.get("price_max"), "price_max", minimum=0, allow_none=True)
        _validate_range(price_min, price_max, "price_min", "price_max")

        year_min = _validate_int(raw.get("year_min"), "year_min", minimum=1900, maximum=2100, allow_none=True)
        year_max = _validate_int(raw.get("year_max"), "year_max", minimum=1900, maximum=2100, allow_none=True)
        _validate_range(year_min, year_max, "year_min", "year_max")

        threshold = _validate_int(raw.get("score_threshold"), "score_threshold", minimum=0, maximum=100)
        limit = _validate_int(raw.get("limit_per_input"), "limit_per_input", minimum=1, maximum=1000)

        freq = _clean_str(raw.get("run_frequency")) or "daily"
        if freq not in RUN_FREQUENCIES:
            raise _err("run_frequency", f"must be one of {', '.join(RUN_FREQUENCIES)}, got {freq!r}")

        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise _err("enabled", f"must be true or false, got {enabled!r}")

        from equipment_category import ALL_CATEGORIES
        categories = raw.get("equipment_categories")
        if categories is None:
            categories = list(ALL_CATEGORIES)
        if not isinstance(categories, list):
            raise _err("equipment_categories", "must be a list of category keys")
        cleaned = []
        for i, cat in enumerate(categories):
            c = _clean_str(cat)
            if c not in ALL_CATEGORIES:
                raise _err(
                    f"equipment_categories[{i}]",
                    f"{cat!r} is not a known category. Valid: {', '.join(ALL_CATEGORIES)}",
                )
            if c not in cleaned:
                cleaned.append(c)

        require_known = raw.get("require_known_category", False)
        if not isinstance(require_known, bool):
            raise _err("require_known_category", f"must be true or false, got {require_known!r}")
        if require_known and not cleaned:
            raise _err(
                "equipment_categories",
                "cannot be empty while require_known_category is on — that would "
                "discard every listing. Enable at least one category, or turn "
                "category enforcement off.",
            )

        rate = raw.get("cost_per_record", DEFAULT_COST_PER_RECORD)
        if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
            raise _err("cost_per_record", f"must be a positive number, got {rate!r}")

        return cls(
            search_cities=cities,
            allowed_states=allowed,
            keywords=validate_keywords(raw.get("keywords"), "keywords"),
            excluded_keywords=validate_keywords(
                raw.get("excluded_keywords"), "excluded_keywords", allow_empty=True
            ),
            price_min=price_min, price_max=price_max,
            year_min=year_min, year_max=year_max,
            score_threshold=threshold,
            limit_per_input=limit,
            run_frequency=freq,
            enabled=enabled,
            equipment_categories=cleaned,
            require_known_category=require_known,
            cost_per_record=float(rate),
            cost_rate_confirmed=raw.get("cost_rate_confirmed", False),
        )

    # -- serialisation --------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "search_cities": self.search_cities,
            "allowed_states": self.allowed_states,
            "keywords": self.keywords,
            "excluded_keywords": self.excluded_keywords,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "year_min": self.year_min,
            "year_max": self.year_max,
            "score_threshold": self.score_threshold,
            "limit_per_input": self.limit_per_input,
            "run_frequency": self.run_frequency,
            "enabled": self.enabled,
            "equipment_categories": self.equipment_categories,
            "require_known_category": self.require_known_category,
            "cost_per_record": self.cost_per_record,
            "cost_rate_confirmed": self.cost_rate_confirmed,
        }

    # -- provider payload -----------------------------------------------

    @staticmethod
    def provider_city(city: str, state: str) -> str:
        """The ONLY place a provider `city` string is constructed.

        Always "City, ST". A bare city name is silently resolved by the
        provider to somewhere of its choosing, with no error and no
        indication of what it picked. Measured 2026-07-29: seeding
        "Hastings" returned 236 of 300 listings from WASHINGTON STATE and
        exactly 1 from Nebraska, while "Grand Island" returned 203
        Nebraska. Same failure shape as putting a state in the city field
        — accepted, plausible-looking, and wrong.

        Every city this project has ever seeded exists in several states
        (Hastings NE/MN/MI/NY, York NE/PA/SC, Kearney NE/MO, Grand Island
        NE/NY), so "it worked for Grand Island" was luck, not correctness.

        NOT YET VERIFIED AGAINST THE PROVIDER: the account is inactive so
        no trigger can run. The A/B ("Hastings" vs "Hastings, NE") is
        queued as the first live test when it is restored. Construction
        and validation are tested offline in tests/test_search_config.py.
        """
        city = _clean_str(city)
        state = _clean_str(state).upper()
        if not city:
            raise InvalidSearchConfigError(
                "provider_city: city is required")
        if not state:
            raise InvalidSearchConfigError(
                f"provider_city: {city!r} has no state qualifier. A bare city "
                "name is resolved by the provider to a city of its choosing — "
                "seeding 'Hastings' returned 236/300 Washington listings and 1 "
                "Nebraska. The state is not optional.")
        if state not in US_STATES:
            raise InvalidSearchConfigError(
                f"provider_city: {state!r} is not a US state code")
        return f"{city}, {state}"

    def input_records(self) -> List[Dict[str, str]]:
        """The provider input array: one record per (keyword, city) pair.

        One keyword per record is a provider constraint, not a choice:
        {"keyword": ["tractor","combine"]} is rejected with
        ["keyword","This field must be a valid text"], and `city` is a
        required field on every record. Verified 2026-07-28; see
        tests/test_search_config.py::test_input_records_are_one_keyword_per_city.

        So the input array is len(keywords) * len(search_cities) records,
        and the client's per-scan spend scales with that product — which
        is why the settings page estimates cost live.
        """
        records = []
        for kw in self.keywords:
            for city in self.search_cities:
                # `city` is a SEED that biases results, not a filter.
                # allowed_states does the actual enforcement, post-fetch,
                # in in_market.py. The string is always "City, ST" —
                # see provider_city().
                records.append({
                    "keyword": kw,
                    "city": self.provider_city(city["city"], city["state"]),
                })
        return records

    def seed_states_outside_market(self) -> List[str]:
        """Seed-city states that allowed_states will discard.

        Seeding a city whose state is not in allowed_states fetches
        records — and pays for them — that cannot survive the in-market
        filter. It is not invalid (seeding just across a border to catch
        listings on your side of it is legitimate), so this is surfaced as
        a warning rather than enforced.

        See tests/test_multi_state.py.
        """
        allowed = {s.upper() for s in self.allowed_states}
        out = []
        for city in self.search_cities:
            state = city["state"].upper()
            if state not in allowed and state not in out:
                out.append(state)
        return out

    def expected_records_per_scan(self) -> int:
        """Upper bound on records fetched per scan.

        An UPPER BOUND, not a prediction: limit_per_input is approximate.
        Requesting 25 returned 18 in one snapshot and 23 in another
        (measured 2026-07-28), and whether errored records bill is
        unknown — the snapshot metadata exposes an error count but no
        cost field, and /customer/balance returns 403 for this token.
        """
        return len(self.input_records()) * self.limit_per_input

    def cost_estimate(self) -> Dict[str, Any]:
        per_scan_records = self.expected_records_per_scan()
        per_scan_cost = per_scan_records * self.cost_per_record
        runs = RUNS_PER_DAY[self.run_frequency]
        return {
            "input_records": len(self.input_records()),
            "limit_per_input": self.limit_per_input,
            "records_per_scan": per_scan_records,
            "cost_per_record": self.cost_per_record,
            "cost_rate_confirmed": self.cost_rate_confirmed,
            "cost_per_scan": round(per_scan_cost, 4),
            "runs_per_day": runs,
            "cost_per_day": round(per_scan_cost * runs, 4),
            "cost_per_month": round(per_scan_cost * runs * 30, 2),
            # Seed states whose listings the in-market filter will discard.
            # Money spent on records that cannot survive the filter.
            "seed_states_outside_market": self.seed_states_outside_market(),
        }


# -- persistence --------------------------------------------------------

def config_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, CONFIG_FILENAME)


def load_config(data_dir: Optional[str] = None) -> SearchConfig:
    """Load and validate the active config.

    Raises InvalidSearchConfigError if the file is missing, unreadable or
    invalid. There is deliberately no fallback: a run with no valid
    targeting must abort, never proceed on stale hardcoded values.
    """
    path = config_path(data_dir)
    if not os.path.exists(path):
        raise InvalidSearchConfigError(
            f"No search configuration found at {path}. "
            "Open the dashboard's Settings page and save one. "
            "The scan cannot run without explicit targeting."
        )
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raise InvalidSearchConfigError(f"Could not read {path}: {e}") from e
    return SearchConfig.validated(raw)


def save_config(config_or_raw, data_dir: Optional[str] = None) -> SearchConfig:
    """Validate then atomically persist. Invalid input never reaches disk."""
    raw = config_or_raw.to_dict() if isinstance(config_or_raw, SearchConfig) else config_or_raw
    config = SearchConfig.validated(raw)
    path = config_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(config.to_dict(), f, indent=2)
    os.replace(tmp, path)
    return config
