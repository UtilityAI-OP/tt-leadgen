"""
One-off MANUAL diagnostic: call the real IronValue API against a handful
of listings already sitting in data/listings.json. No fetch, no scan, no
other API touched — just IronValue, on real parsed facts.

Run from the repo root:

    python scripts/check_ironvalue.py

WHY THIS FILE IS NOT CALLED test_ironvalue.py, AND NOT IN tests/
----------------------------------------------------------------
It used to be `test_ironvalue.py` in the repository root. It is not a
test — it is a script that makes live API calls and prints a report —
but pytest collects anything matching `test_*.py`, and collection
IMPORTS the module. Its top level called `raise SystemExit(1)` whenever
IronValue was unconfigured, which happens on every machine without live
credentials.

SystemExit during collection is not a test failure; it aborts pytest
with INTERNALERROR before a single test runs. So from 2026-08-08 until
this was moved, a bare `pytest` in this repo ran ZERO tests and exited
non-zero — CI was reporting on nothing at all. `pytest tests/` still
worked, which is why it went unnoticed.

Two things keep that from recurring: the file no longer matches pytest's
discovery pattern and no longer sits in the collection path, and
everything that runs now sits under `if __name__ == "__main__"`, so an
import can never execute it.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ironvalue_client  # noqa: E402
from ironvalue_client import IronValueClient  # noqa: E402
from store import Store  # noqa: E402


def main() -> int:
    store = Store()
    client = IronValueClient()

    if not client.is_configured:
        print("IronValue is not configured — check IRONVALUE_API_URL, "
              "IRONVALUE_API_KEY, IRONVALUE_GATEWAY_KEY_ID and "
              "IRONVALUE_REPORT_SECRET in .env.")
        return 1

    listings = store._read_listings()  # raw read, no filtering
    candidates = [
        l for l in listings
        if l.get("make") and l.get("model") and l.get("year")
    ]

    if not candidates:
        print(f"None of the {len(listings)} stored listings has "
              f"make/model/year all parsed, so there is nothing IronValue "
              f"can be asked about. Run a scan first — the pipeline parses "
              f"these from the listing's own text and backfills existing "
              f"records.")
        return 1

    print(f"Testing against {min(5, len(candidates))} of {len(candidates)} "
          f"eligible listings ({len(listings)} stored in total)...\n")

    for listing in candidates[:5]:
        print(f"--- {listing.get('title', listing['id'])} ---")
        print(f"    parsed: make={listing.get('make')!r} "
              f"model={listing.get('model')!r} year={listing.get('year')!r} "
              f"hours={listing.get('hours')!r}")
        # The outcome form, so a failure says WHICH failure rather than
        # collapsing to a bare None — the whole point of running this by
        # hand is to find out why.
        outcome = client.get_valuation_outcome(listing)
        if outcome["status"] == ironvalue_client.OK:
            print(f"    -> {outcome['response']}")
        else:
            print(f"    -> no valuation [{outcome['status']}]: "
                  f"{outcome['detail']}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
