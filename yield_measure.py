"""
Funnel measurement harness.

Answers the only question that matters commercially: for a given search
configuration, how many qualifying leads come out, and what did they
cost?

    fetched -> in-market -> passed content filters -> scored >= threshold

broken down per seed city and per keyword, because the per-seed yield is
what tells you whether to add cities or raise limit_per_input.

This is a measurement tool, NOT the scan path. It deliberately does not
alert, draft, or push to any CRM — it fetches, classifies, scores, and
reports. Running it must never create an opportunity or message a seller.

Every measurement is persisted so runs can be compared across settings.

NOTE ON WHAT IT CANNOT TELL YOU: it measures one point in time against a
live marketplace. Two 25-record scans on 2026-07-28 returned 19 and 22
in-market from the same seed. Treat a single run as a sample, not a rate,
and do not extrapolate a per-month figure from one measurement.
"""
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

from config import price_within, matches_category, parse_price, SCORE_THRESHOLD
from equipment_category import tag_listing, is_enabled, summarize as summarize_categories
from in_market import classify, IN_MARKET, OUT_OF_STATE, UNPARSEABLE
from paths import DATA_DIR
from parsing import parse_tractor_data
from pipeline import matches_keywords, within_year_range
from scoring import score_breakdown

MEASUREMENTS_FILENAME = "yield_measurements.json"
MAX_MEASUREMENTS_KEPT = 30

# A weekly rate computed from runs closer together than this is noise
# dressed as a measurement.
MIN_DAYS_FOR_A_RATE = 5


def measurements_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, MEASUREMENTS_FILENAME)


class FunnelCell:
    """One (city, keyword) pair's funnel."""

    def __init__(self, city: str, keyword: str):
        self.city = city
        self.keyword = keyword
        self.fetched = 0
        self.in_market = 0
        self.out_of_state = 0
        self.unparseable_location = 0
        self.rejected_by_category = 0
        self.passed_filters = 0
        self.qualifying = 0

    def to_dict(self) -> Dict:
        return {
            "city": self.city, "keyword": self.keyword,
            "fetched": self.fetched, "in_market": self.in_market,
            "out_of_state": self.out_of_state,
            "unparseable_location": self.unparseable_location,
            "rejected_by_category": self.rejected_by_category,
            "passed_filters": self.passed_filters,
            "qualifying": self.qualifying,
        }


def measure(provider, config, valuer=None, threshold: Optional[int] = None,
            stop_check=None, progress=None) -> Dict:
    """Run one measurement pass. Returns the full funnel report.

    `valuer` is accepted and IGNORED. It remains in the signature only so
    existing callers do not break. The estimated-market-value model it
    used to carry has been deleted, and compute_score no longer has a
    valuation term at all — see scoring.py. Nothing here is scored
    differently with or without it.
    """
    threshold = config.score_threshold if threshold is None else threshold
    cells: Dict[tuple, FunnelCell] = {}
    all_listings: List[Dict] = []
    in_market_listings: List[Dict] = []
    scored: List[Dict] = []

    for record in config.input_records():
        if stop_check is not None and stop_check():
            break
        city, keyword = record["city"], record["keyword"]
        cell = cells.setdefault((city, keyword), FunnelCell(city, keyword))
        if progress:
            progress(f"fetching {keyword!r} @ {city!r} (limit {config.limit_per_input})")

        batch = provider.fetch_listings(
            keyword, limit=config.limit_per_input,
            extra_input={"city": city}, stop_check=stop_check,
        )
        if progress:
            progress(f"  {len(batch)} records")

        for listing in batch:
            cell.fetched += 1
            listing["_seed_city"] = city
            listing["_seed_keyword"] = keyword
            all_listings.append(listing)

            verdict, _state = classify(listing, config.allowed_states)
            if verdict == OUT_OF_STATE:
                cell.out_of_state += 1
                continue
            if verdict == UNPARSEABLE:
                cell.unparseable_location += 1
                continue
            cell.in_market += 1
            # Recorded BEFORE any content filter, so the distribution
            # shows what the market actually offers rather than what the
            # current band happens to admit. This is the number that says
            # whether a band is set sensibly; it costs nothing extra
            # because the records are already fetched and paid for.
            in_market_listings.append(listing)

            tag_listing(listing)
            if not is_enabled(listing["equipment_category"],
                              config.equipment_categories,
                              config.require_known_category):
                cell.rejected_by_category += 1
                continue

            if not (price_within(listing.get("price"), config.price_min, config.price_max)
                    and matches_category(listing.get("category"))
                    and matches_keywords(listing, config.keywords, config.excluded_keywords)
                    and within_year_range(listing, config.year_min, config.year_max)):
                continue
            cell.passed_filters += 1

            parts = score_breakdown(listing, price_min=config.price_min,
                                    price_max=config.price_max)
            score = parts["score"]
            listing["_score"] = score
            listing["_score_reasons"] = parts["reasons"]
            listing["_parts"] = parts
            scored.append(listing)
            if score >= threshold:
                cell.qualifying += 1

    totals = {
        "fetched": sum(c.fetched for c in cells.values()),
        "in_market": sum(c.in_market for c in cells.values()),
        "out_of_state": sum(c.out_of_state for c in cells.values()),
        "unparseable_location": sum(c.unparseable_location for c in cells.values()),
        "rejected_by_category": sum(c.rejected_by_category for c in cells.values()),
        "passed_filters": sum(c.passed_filters for c in cells.values()),
        "qualifying": sum(c.qualifying for c in cells.values()),
    }

    rate = config.cost_per_record
    spend = totals["fetched"] * rate
    totals["spend"] = round(spend, 4)
    totals["cost_per_in_market"] = (
        round(spend / totals["in_market"], 4) if totals["in_market"] else None
    )
    totals["cost_per_qualifying_lead"] = (
        round(spend / totals["qualifying"], 4) if totals["qualifying"] else None
    )

    return {
        "timestamp": datetime.now().isoformat(),
        "threshold": threshold,
        "cost_per_record": rate,
        "cost_rate_confirmed": config.cost_rate_confirmed,
        "config": config.to_dict(),
        "totals": totals,
        "per_cell": [c.to_dict() for c in cells.values()],
        "per_city": _rollup(cells, lambda c: c.city),
        "per_keyword": _rollup(cells, lambda c: c.keyword),
        # Every in-market id, so a later run can tell NEW from REPEAT even
        # for listings that did not pass filters this time.
        "all_listing_ids": [l.get("id") for l in in_market_listings if l.get("id")],
        "price_distribution": price_distribution(in_market_listings),
        "in_market_price_stats": price_stats(in_market_listings),
        "equipment_categories": summarize_categories(
            [l for l in all_listings if l.get("equipment_category")]
        ),
        "scored": [
            {
                "id": l.get("id"), "title": l.get("title"),
                "price": l.get("price"), "location": l.get("location"),
                "score": l["_score"], "category": l.get("equipment_category"),
                "seed_city": l["_seed_city"], "seed_keyword": l["_seed_keyword"],
                # Sub-scores broken out so each component's contribution
                # can be judged against evidence rather than argued about.
                "value_pts": l["_parts"]["value"],
                "category_pts": l["_parts"]["category_points"],
                "engagement_pts": l["_parts"]["engagement"],
                "bonus_pts": l["_parts"]["bonus"],
                "premium": l["_parts"]["premium"],
                "basis": l["_parts"]["basis"],
                "reasons": l["_score_reasons"], "url": l.get("url"),
            }
            for l in sorted(scored, key=lambda x: -x["_score"])
        ],
    }


# Buckets span the whole plausible range for farm machinery, well past
# any band we might set, so the distribution can show what a band would
# be excluding on either side.
PRICE_BUCKETS = [
    (0, 1000), (1000, 5000), (5000, 15000), (15000, 30000),
    (30000, 70000), (70000, 150000), (150000, 300000),
    (300000, 500000), (500000, None),
]


def price_distribution(listings) -> List[Dict]:
    """Bucketed price counts for EVERY in-market listing, filtered or not."""
    out = []
    for lo, hi in PRICE_BUCKETS:
        n = 0
        for l in listings:
            p = parse_price(l.get("price"))
            if p >= lo and (hi is None or p < hi):
                n += 1
        out.append({"min": lo, "max": hi, "count": n})
    return out


def price_stats(listings) -> Dict:
    prices = sorted(p for p in (parse_price(l.get("price")) for l in listings) if p > 0)
    if not prices:
        return {"count": 0}
    def pct(q):
        return prices[min(len(prices) - 1, int(q * len(prices)))]
    return {
        "count": len(prices),
        "min": prices[0], "max": prices[-1],
        "median": pct(0.5), "p75": pct(0.75), "p90": pct(0.90),
        "total_asking": round(sum(prices), 2),
    }


def _rollup(cells, key_fn) -> List[Dict]:
    out: Dict[str, Dict] = {}
    for cell in cells.values():
        k = key_fn(cell)
        row = out.setdefault(k, {
            "key": k, "fetched": 0, "in_market": 0, "out_of_state": 0,
            "unparseable_location": 0, "rejected_by_category": 0,
            "passed_filters": 0, "qualifying": 0,
        })
        for field in ("fetched", "in_market", "out_of_state",
                      "unparseable_location", "rejected_by_category",
                      "passed_filters", "qualifying"):
            row[field] += getattr(cell, field)
    return sorted(out.values(), key=lambda r: -r["fetched"])


def new_since(report: Dict, previous: Optional[Dict]) -> Dict:
    """Listings in `report` that were absent from `previous`.

    THE POINT: a first scan drains months of accumulated inventory, so its
    qualifying count is a BACKLOG HARVEST, not a rate. Grand Island
    returned 11 qualifying from 300 records on 2026-07-29 — that number
    says nothing about how many NEW machines appear per week, which is
    what the client is actually buying.

    Returns counts plus the new listings themselves.
    """
    if not previous:
        return {"comparable": False,
                "reason": "no previous run — a rate needs two runs separated in time"}

    seen = {s.get("id") for s in (previous.get("scored") or []) if s.get("id")}
    seen |= {i for i in (previous.get("all_listing_ids") or [])}

    new_scored = [s for s in (report.get("scored") or []) if s.get("id") not in seen]
    threshold = report.get("threshold")
    new_qualifying = [s for s in new_scored if s.get("score", 0) >= threshold]

    t0, t1 = previous.get("timestamp"), report.get("timestamp")
    days = None
    try:
        days = (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() / 86400.0
    except (TypeError, ValueError):
        pass

    return {
        "comparable": True,
        "previous_timestamp": t0,
        "current_timestamp": t1,
        "elapsed_days": round(days, 2) if days is not None else None,
        "new_scored": len(new_scored),
        "new_qualifying": len(new_qualifying),
        "repeat_scored": len(report.get("scored") or []) - len(new_scored),
        "new_qualifying_listings": new_qualifying,
    }


def qualifying_rate_per_week(report: Dict, previous: Optional[Dict]) -> Dict:
    """New qualifying listings per week, or a refusal.

    A rate CANNOT be derived from one run, and this refuses to produce one
    rather than leaving it to the caller's discipline. The whole project
    has been unpicking numbers that were stated more confidently than the
    evidence supported; a leads-per-week figure from a single backlog
    harvest would be the largest of them.
    """
    delta = new_since(report, previous)
    if not delta.get("comparable"):
        return {"available": False,
                "reason": delta.get("reason", "not comparable"),
                "rate_per_week": None}

    days = delta.get("elapsed_days")
    if not days or days < MIN_DAYS_FOR_A_RATE:
        return {
            "available": False,
            "rate_per_week": None,
            "reason": (
                f"runs are {days} days apart; at least {MIN_DAYS_FOR_A_RATE} "
                "are needed before a weekly rate means anything"),
        }

    return {
        "available": True,
        "rate_per_week": round(delta["new_qualifying"] / days * 7.0, 2),
        "new_qualifying": delta["new_qualifying"],
        "elapsed_days": days,
        # Always reported WITH the rate, never separable from it.
        "sample_note": (
            f"{delta['new_qualifying']} new qualifying listings observed over "
            f"{days} days, from {report['totals']['fetched']} records across "
            f"{len(report.get('per_cell') or [])} city/keyword cells. "
            "Single observation window — not a stable forecast."),
    }


def save_measurement(report: Dict, data_dir: Optional[str] = None) -> str:
    path = measurements_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    history = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            history = loaded if isinstance(loaded, list) else []
        except (OSError, ValueError):
            history = []
    history.append(report)
    history = history[-MAX_MEASUREMENTS_KEPT:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)
    os.replace(tmp, path)
    return path


def format_report(report: Dict, near_miss_floor: int = 55) -> str:
    """Human-readable funnel table plus every listing at/above the floor."""
    t = report["totals"]
    lines = []
    add = lines.append

    add("=" * 92)
    add("YIELD MEASUREMENT")
    add("=" * 92)
    add(f"  when            : {report['timestamp']}")
    add(f"  threshold       : {report['threshold']}")
    add("  scoring         : recruitment model (value / category / engagement + motivation bonus)")
    rate_note = "" if report["cost_rate_confirmed"] else "  (UNVERIFIED rate)"
    add(f"  cost per record : ${report['cost_per_record']}{rate_note}")
    add("")

    add("FUNNEL")
    add("-" * 92)
    add(f"  fetched                 {t['fetched']:>6}")
    add(f"  in-market               {t['in_market']:>6}   "
        f"({_pct(t['in_market'], t['fetched'])} of fetched)")
    add(f"    out-of-state          {t['out_of_state']:>6}")
    add(f"    unparseable location  {t['unparseable_location']:>6}")
    add(f"    rejected by category  {t['rejected_by_category']:>6}")
    add(f"  passed content filters  {t['passed_filters']:>6}   "
        f"({_pct(t['passed_filters'], t['in_market'])} of in-market)")
    add(f"  scored >= {report['threshold']:<3}           {t['qualifying']:>6}   "
        f"({_pct(t['qualifying'], t['passed_filters'])} of filtered)")
    add("")
    add(f"  spend                   ${t['spend']:.2f}")
    add(f"  cost per in-market      "
        + (f"${t['cost_per_in_market']:.4f}" if t["cost_per_in_market"] is not None else "n/a"))
    lo, hi = 15000, 30000
    band_n = sum(1 for b in (report.get("price_distribution") or [])
                 if b["min"] >= lo and b["max"] is not None and b["max"] <= hi
                 for _ in [0])
    add(f"  cost per qualifying     "
        + (f"${t['cost_per_qualifying_lead']:.4f}" if t["cost_per_qualifying_lead"] is not None
           else "n/a  (zero qualifying leads)"))
    add("")

    for label, rows in (("PER SEED CITY", report["per_city"]),
                        ("PER KEYWORD", report["per_keyword"])):
        add(label)
        add("-" * 92)
        add(f"  {'key':<20}{'fetched':>9}{'in-mkt':>9}{'filtered':>10}{'qualifying':>12}")
        for r in rows:
            add(f"  {r['key']:<20}{r['fetched']:>9}{r['in_market']:>9}"
                f"{r['passed_filters']:>10}{r['qualifying']:>12}")
        add("")

    add("PRICE DISTRIBUTION — ALL in-market listings (before any filter)")
    add("-" * 92)
    st = report.get("in_market_price_stats") or {}
    if st.get("count"):
        add(f"  n={st['count']}   min ${st['min']:,.0f}   median ${st['median']:,.0f}   "
            f"p75 ${st['p75']:,.0f}   p90 ${st['p90']:,.0f}   max ${st['max']:,.0f}")
    band_lo = report["config"].get("price_min")
    band_hi = report["config"].get("price_max")
    for b in report.get("price_distribution", []):
        label = (f"${b['min']:,}-${b['max']:,}" if b["max"] is not None
                 else f"${b['min']:,}+")
        inside = ((band_lo is None or b["min"] >= band_lo)
                  and (band_hi is None or (b["max"] is not None and b["max"] <= band_hi)))
        mark = "  <-- in band" if inside else ""
        add(f"  {label:<22}{'#' * min(46, b['count'])} {b['count']}{mark}")
    add("")

    add("EQUIPMENT CATEGORIES (tagging only — enforcement "
        + ("ON" if report["config"].get("require_known_category") else "OFF") + ")")
    add("-" * 92)
    for cat, n in report["equipment_categories"].items():
        add(f"  {cat:<20}{n:>6}")
    add("")

    near = [s for s in report["scored"] if s["score"] >= near_miss_floor]
    add(f"EVERY LISTING SCORING >= {near_miss_floor}  ({len(near)} of {len(report['scored'])} scored)")
    add("-" * 92)
    if not near:
        add("  none")
    else:
        add(f"  {'score':>5} {'price':>10} {'prem':>8} {'val':>6} {'cat':>5} "
            f"{'eng':>5} {'bon':>5} {'type':<10} title")
        for s in near:
            flag = "*" if s["score"] >= report["threshold"] else " "
            prem = f"{s['premium']:,.0f}" if s.get("premium") else "-"
            val = f"{s['value_pts']:.0f}" if s.get("value_pts") is not None else "n/a"
            add(f"{flag} {s['score']:>5} {str(s['price']):>10} {prem:>8} {val:>6} "
                f"{s['category_pts']:>5.0f} {s['engagement_pts']:>5.0f} "
                f"{s['bonus_pts']:>5.0f} {str(s['category'])[:10]:<10} "
                f"{str(s['title'])[:36]}")
        add("")
        add("  * = at or above threshold")
    return "\n".join(lines)


def _pct(part, whole) -> str:
    return f"{(100.0 * part / whole):.0f}%" if whole else "n/a"


def previous_measurement(data_dir: Optional[str] = None,
                         config_signature: Optional[str] = None) -> Optional[Dict]:
    """The most recent earlier measurement, optionally matching a config.

    Comparing runs with different targeting would attribute a config
    change to market movement, so the signature must match.
    """
    path = measurements_path(data_dir)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            history = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(history, list):
        return None
    for entry in reversed(history[:-1] if len(history) > 1 else []):
        if config_signature is None or signature(entry.get("config") or {}) == config_signature:
            return entry
    return None


def signature(config_dict: Dict) -> str:
    """Identity of a targeting configuration, for run-to-run comparison.

    Only the fields that change WHAT is fetched. Cost rate and
    run_frequency do not affect comparability.
    """
    keys = ("search_cities", "allowed_states", "keywords", "excluded_keywords",
            "price_min", "price_max", "year_min", "year_max",
            "limit_per_input", "equipment_categories", "require_known_category")
    return json.dumps({k: config_dict.get(k) for k in keys}, sort_keys=True)
