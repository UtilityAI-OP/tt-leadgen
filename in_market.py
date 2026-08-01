"""
In-market enforcement — the ONLY thing that actually keeps out-of-state
inventory out.

The provider cannot do this. Its `city` input is a soft bias: seeding
city="Grand Island" returned 10/18 Nebraska, the rest spread across Iowa,
Kansas, South Dakota, Oklahoma, North Carolina, New York and California.
Its `radius` field is accepted but does not filter — radius=25 around
Grand Island still returned Brainerd, Minnesota. Both measured
2026-07-28 against dataset gd_lvt9iwuh6fbcwmx1a.

So enforcement happens here, after fetch, on the state suffix of each
listing's own `location` string. No geocoding: Bright Data returns
well-formed "City, ST" values ("Alda, NE", "Wood River, NE"), so the
suffix is reliable and a geocoding dependency would buy nothing.

A listing whose state cannot be parsed is REJECTED, not admitted, and
counted separately — so an upstream change to the location format shows
up as a rising unparseable count rather than silently readmitting
out-of-state inventory.

See tests/test_in_market.py.
"""
import re
from typing import Dict, List, Optional, Tuple

from search_config import US_STATES

# "Alda, NE" / "Grand Island, NE 68801" / "Wood River, Nebraska"
_SUFFIX = re.compile(r",\s*([A-Za-z]{2})(?:\s+\d{5}(?:-\d{4})?)?\s*$")
_NAME_SUFFIX = re.compile(r",\s*([A-Za-z][A-Za-z\s]+?)\s*$")

_STATE_NAMES = {name.lower(): code for code, name in US_STATES.items()}

IN_MARKET = "in_market"
OUT_OF_STATE = "out_of_state"
UNPARSEABLE = "unparseable_location"


def parse_state(location: Optional[str]) -> Optional[str]:
    """Return the 2-letter state code from a listing location, or None.

    None means "could not determine" — never "probably fine". Callers
    must treat it as a rejection.
    """
    if not location or not isinstance(location, str):
        return None
    loc = location.strip()
    if not loc:
        return None

    m = _SUFFIX.search(loc)
    if m:
        code = m.group(1).upper()
        if code in US_STATES:
            return code

    # Full state name spelled out, e.g. "Wood River, Nebraska".
    m = _NAME_SUFFIX.search(loc)
    if m:
        name = m.group(1).strip().lower()
        if name in _STATE_NAMES:
            return _STATE_NAMES[name]

    return None


def classify(listing: Dict, allowed_states: List[str]) -> Tuple[str, Optional[str]]:
    """Classify one listing as IN_MARKET / OUT_OF_STATE / UNPARSEABLE.

    Returns (verdict, parsed_state_or_None).
    """
    state = parse_state(listing.get("location"))
    if state is None:
        return UNPARSEABLE, None
    if state in {s.upper() for s in allowed_states}:
        return IN_MARKET, state
    return OUT_OF_STATE, state


class MarketFilterResult:
    """The kept listings plus the yield counts for one scan.

    The counts are the client's yield numbers — how much of what they pay
    Bright Data for is actually usable — so they are persisted per run and
    surfaced in the dashboard rather than only logged.
    """

    def __init__(self):
        self.kept: List[Dict] = []
        self.fetched = 0
        self.in_market = 0
        self.out_of_state = 0
        self.unparseable_location = 0
        self.rejected_states: Dict[str, int] = {}
        self.verdicts: List[Dict] = []

    def counts(self) -> Dict:
        return {
            "fetched": self.fetched,
            "in_market": self.in_market,
            "out_of_state": self.out_of_state,
            "unparseable_location": self.unparseable_location,
            "rejected_states": dict(
                sorted(self.rejected_states.items(), key=lambda kv: -kv[1])
            ),
        }

    def summary_line(self) -> str:
        pct = (100.0 * self.in_market / self.fetched) if self.fetched else 0.0
        return (
            f"fetched {self.fetched} | in-market {self.in_market} ({pct:.0f}%) | "
            f"out-of-state {self.out_of_state} | "
            f"unparseable-location {self.unparseable_location}"
        )


def filter_to_market(
    listings: List[Dict], allowed_states: List[str], record_verdicts: bool = False
) -> MarketFilterResult:
    """Split a fetched batch into in-market keeps and counted rejections.

    `record_verdicts` keeps a per-listing admit/reject trail — used by the
    verification run to show that out-of-state records were fetched and
    then rejected, rather than never fetched at all.
    """
    result = MarketFilterResult()
    for listing in listings:
        result.fetched += 1
        verdict, state = classify(listing, allowed_states)
        if verdict == IN_MARKET:
            result.in_market += 1
            result.kept.append(listing)
        elif verdict == OUT_OF_STATE:
            result.out_of_state += 1
            result.rejected_states[state] = result.rejected_states.get(state, 0) + 1
        else:
            result.unparseable_location += 1

        if record_verdicts:
            result.verdicts.append({
                "id": listing.get("id"),
                "location": listing.get("location"),
                "state": state,
                "verdict": verdict,
            })
    return result
