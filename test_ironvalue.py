"""
One-off manual test: call the real IronValue API against a handful of
listings already sitting in data/listings.json. No fetch, no scan, no
other API touched — just IronValue, on real parsed facts.

Run: python test_ironvalue.py
"""
from store import Store
from ironvalue_client import IronValueClient

store = Store()
client = IronValueClient()

if not client.is_configured:
    print("IronValue is not configured — check IRONVALUE_API_URL, "
          "IRONVALUE_API_KEY, IRONVALUE_GATEWAY_KEY_ID and "
          "IRONVALUE_REPORT_SECRET in .env.")
    raise SystemExit(1)

listings = store._read_listings()  # raw read, no filtering
candidates = [
    l for l in listings
    if l.get("make") and l.get("model") and l.get("year")
]

if not candidates:
    print("No stored listing has make/model/year all parsed yet — "
          "run a scan first so there's something to test against.")
    raise SystemExit(1)

print(f"Testing against {min(5, len(candidates))} of {len(candidates)} "
      f"eligible listings...\n")

for listing in candidates[:5]:
    print(f"--- {listing.get('title', listing['id'])} ---")
    print(f"    parsed: make={listing.get('make')!r} "
          f"model={listing.get('model')!r} year={listing.get('year')!r} "
          f"hours={listing.get('hours')!r}")
    result = client.get_valuation(listing)
    if result is None:
        print("    -> None (not configured, no match, or call failed — "
              "see any warning above)")
    else:
        print(f"    -> {result}")
    print()