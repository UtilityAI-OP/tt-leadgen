"""
Queued verification runs. BUILT AND TESTED, NOT YET EXECUTED.

Every experiment here needs a live, funded Bright Data account. None has
been run: the account these were written against is deactivated, and the
client is provisioning their own. Nothing in this module assumes which
account it is talking to — it reads BRIGHT_DATA_API_KEY like everything
else, reports the cost rate as unconfirmed unless the operator has marked
it confirmed, and states plainly whose money is being spent.

RUN ORDER MATTERS. The A/B is first, because every other number this
system produces is conditional on the seeding being correct. Measuring
yield against a seed that silently resolves to the wrong state produces a
precise, confident, worthless figure.

    python verification.py ab           # 1. the Hastings A/B
    python verification.py yield        # 2. the full 12-request funnel
    python verification.py repeat       # 3. T+7 repeat, for a weekly rate

Add --dry-run to any of them to print the exact plan and cost estimate
without spending anything. Do that first.

RESUMABILITY. The yield run threads a stable `run_id` through every
provider call and passes reuse=True, so a crash at request 9 resumes from
the snapshot ledger and re-fetches the first eight rather than paying for
them twice. This is not theoretical: a 12-request run was interrupted
twice before, once by a kill and once by an unhandled HTTP 400, and 282
already-billed records were silently written off as "no results".

See tests/test_verification.py.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import credentials
import snapshot_ledger
import yield_measure
from listing_provider import ListingProvider
from paths import DATA_DIR
from search_config import SearchConfig, load_config
from in_market import classify, IN_MARKET, OUT_OF_STATE, UNPARSEABLE

RESULTS_FILENAME = "verification_runs.json"

# The A/B. One variable: whether the seed carries a state qualifier.
AB_CITY = "Hastings"
AB_STATE = "NE"
AB_KEYWORD = "tractor"
AB_LIMIT = 100


def results_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, RESULTS_FILENAME)


def save_result(entry: Dict, data_dir: Optional[str] = None) -> str:
    """Append one verification result. Never overwrites — these are
    expensive observations and the history is the point."""
    path = results_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing: List[Dict] = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            existing = loaded if isinstance(loaded, list) else []
        except (OSError, ValueError):
            existing = []
    existing.append(entry)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)
    os.replace(tmp, path)
    return path


def load_results(data_dir: Optional[str] = None) -> List[Dict]:
    path = results_path(data_dir)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        return loaded if isinstance(loaded, list) else []
    except (OSError, ValueError):
        return []


# --- cost, honestly ----------------------------------------------------

def cost_note(config: SearchConfig, records: int) -> str:
    """One line about spend, stating whose rate this is and whether it has
    been confirmed.

    The default rate is Bright Data's PUBLISHED LIST PRICE, not the
    operator's plan rate — /customer/balance returns 403 for the tokens
    tried so far, so the account's real rate has never been read
    programmatically. Saying "$0.15" without that caveat would be
    presenting an assumption as a measurement.
    """
    rate = config.cost_per_record
    total = records * rate
    if config.cost_rate_confirmed:
        return (f"~{records} records x ${rate}/record = ~${total:.2f}, "
                "at the rate you have confirmed against your own plan.")
    return (f"~{records} records x ${rate}/record = ~${total:.2f} — but that "
            "rate is UNCONFIRMED. It is Bright Data's published list price, "
            "not a rate read from your account. Check your plan and set "
            "cost_rate_confirmed in the search config. Billing is to "
            "whichever account BRIGHT_DATA_API_KEY belongs to.")


# --- 1. the Hastings A/B ----------------------------------------------

def plan_ab() -> Dict:
    """What the A/B will do. Pure; makes no calls."""
    return {
        "experiment": "hastings_ab",
        "question": (
            "Does qualifying a seed city with its state actually fix "
            "resolution, or does the provider ignore the qualifier?"
        ),
        "arms": [
            {"arm": "bare", "city": AB_CITY,
             "prediction": "mostly out-of-state (previously 236/300 WA, 1 NE)"},
            {"arm": "qualified", "city": f"{AB_CITY}, {AB_STATE}",
             "prediction": "majority NE, if the fix works"},
        ],
        "keyword": AB_KEYWORD,
        "limit_per_input": AB_LIMIT,
        "requests": 2,
        "max_records": 2 * AB_LIMIT,
        "decides": (
            "HANDOVER_SOURCE section 5.2, the top Unverified claim in "
            "the system. Every multi-state configuration depends on it."
        ),
    }


def run_ab(provider=None, limit: int = AB_LIMIT, data_dir: Optional[str] = None,
           run_id: Optional[str] = None) -> Dict:
    """Run both arms and report the state distribution of each.

    ONE variable changes between the arms: the state qualifier on the
    seed. Same keyword, same limit, same dataset, back to back — so a
    difference in the results is attributable to the qualifier and not to
    the market moving underneath the measurement.
    """
    provider = provider or ListingProvider()
    run_id = run_id or f"ab-{datetime.now().strftime('%Y%m%dT%H%M%S')}"

    arms = {}
    for arm, city in (("bare", AB_CITY), ("qualified", f"{AB_CITY}, {AB_STATE}")):
        records = provider.fetch_listings(
            AB_KEYWORD, limit=limit, extra_input={"city": city},
            run_id=f"{run_id}-{arm}", reuse=True,
        )
        arms[arm] = _state_breakdown(records, city)

    result = {
        "experiment": "hastings_ab",
        "run_id": run_id,
        "timestamp": datetime.now().isoformat(),
        "keyword": AB_KEYWORD,
        "limit_per_input": limit,
        "arms": arms,
        "verdict": _ab_verdict(arms),
    }
    save_result(result, data_dir)
    return result


def _state_breakdown(records: List[Dict], city: str) -> Dict:
    """Where the records actually came from, counted by state."""
    by_state: Dict[str, int] = {}
    unparseable = 0
    for record in records:
        verdict, state = classify(record, [AB_STATE])
        if verdict == UNPARSEABLE:
            unparseable += 1
        else:
            by_state[state] = by_state.get(state, 0) + 1
    total = len(records)
    target = by_state.get(AB_STATE, 0)
    return {
        "seed": city,
        "fetched": total,
        "in_target_state": target,
        "target_share": round(target / total, 3) if total else None,
        "by_state": dict(sorted(by_state.items(), key=lambda kv: -kv[1])),
        "unparseable_location": unparseable,
    }


def _ab_verdict(arms: Dict) -> Dict:
    """State the finding, and refuse to state one that is not supported.

    A difference smaller than the run-to-run variation already observed
    (25-record scans returning 18 and 23 records) is not evidence of
    anything. This says so rather than reporting a direction.
    """
    bare = arms.get("bare", {}).get("target_share")
    qualified = arms.get("qualified", {}).get("target_share")
    if bare is None or qualified is None:
        return {"conclusive": False,
                "finding": "One or both arms returned nothing. Not a result — "
                           "check the snapshot ledger before re-running."}
    delta = qualified - bare
    if abs(delta) < 0.15:
        return {
            "conclusive": False, "delta": round(delta, 3),
            "finding": (
                f"Target-state share moved from {bare:.0%} to {qualified:.0%}, "
                f"a change of {delta:+.0%}. That is within the run-to-run "
                "variation this provider already shows, so it does NOT settle "
                "the question. Repeat both arms before concluding anything."),
        }
    return {
        "conclusive": True, "delta": round(delta, 3),
        "finding": (
            f"Target-state share {bare:.0%} bare vs {qualified:.0%} qualified "
            f"({delta:+.0%}). The state qualifier "
            + ("materially improves" if delta > 0 else "does NOT improve")
            + " seed resolution. Update HANDOVER_SOURCE section 5.2 from Unverified "
              "to Measured, with this run_id as the citation."),
    }


# --- 2. the full yield measurement ------------------------------------

def plan_yield(config: SearchConfig) -> Dict:
    estimate = config.cost_estimate()
    return {
        "experiment": "full_yield",
        "question": "For this configuration, how many qualifying leads come "
                    "out and what did they cost?",
        "input_records": estimate["input_records"],
        "limit_per_input": config.limit_per_input,
        "max_records": estimate["records_per_scan"],
        "cells": [f"{r['keyword']} / {r['city']}" for r in config.input_records()],
        "resumable": True,
        "seed_states_outside_market": estimate["seed_states_outside_market"],
    }


def run_yield(config: Optional[SearchConfig] = None, provider=None,
              run_id: Optional[str] = None, data_dir: Optional[str] = None,
              progress=None) -> Dict:
    """Run the whole funnel, resumably.

    `run_id` is the resume handle. Pass the SAME id after a crash and
    every cell already in the ledger is re-fetched rather than
    re-triggered — the records are paid for and the provider serves them
    again. Passing a new id pays for everything a second time, which is
    occasionally what you want and never what you want by accident, so
    the id is printed at the start of every run.
    """
    config = config or load_config()
    provider = provider or ListingProvider()
    run_id = run_id or f"yield-{datetime.now().strftime('%Y%m%dT%H%M%S')}"

    report = yield_measure.measure(
        _ResumingProvider(provider, run_id), config, progress=progress)
    report["run_id"] = run_id
    report["experiment"] = "full_yield"
    report["ledger"] = snapshot_ledger.summary(data_dir)
    save_result(report, data_dir)
    return report


class _ResumingProvider:
    """Wraps a provider so every call carries the run id and reuses any
    snapshot already paid for under it.

    A wrapper rather than a parameter on `measure()` because resumption
    is a property of how the records are OBTAINED, not of the funnel
    arithmetic — and the measurement code should stay ignorant of it.
    """

    def __init__(self, provider, run_id: str):
        self._provider = provider
        self._run_id = run_id

    def fetch_listings(self, keyword, limit=10, extra_input=None,
                       stop_check=None):
        return self._provider.fetch_listings(
            keyword, limit=limit, extra_input=extra_input,
            stop_check=stop_check, run_id=self._run_id, reuse=True)


# --- 3. the repeat measurement ----------------------------------------

# Below this gap, a "per week" figure is arithmetic on noise. The provider
# returned 18 and 23 records for identical 25-record requests; dividing a
# difference that size by two days and multiplying by seven manufactures
# precision that was never in the data.
MIN_DAYS_BETWEEN = yield_measure.MIN_DAYS_FOR_A_RATE


def plan_repeat(data_dir: Optional[str] = None) -> Dict:
    """What a repeat run would compare against, and whether it is due."""
    previous = _last_yield_run(data_dir)
    if previous is None:
        return {
            "experiment": "repeat_yield", "ready": False,
            "reason": "No baseline yield run has been recorded. Run "
                      "`python verification.py yield` first; the repeat "
                      "compares against it.",
        }
    when = datetime.fromisoformat(previous["timestamp"])
    days = (datetime.now() - when).days
    return {
        "experiment": "repeat_yield",
        "ready": days >= MIN_DAYS_BETWEEN,
        "baseline_run_id": previous.get("run_id"),
        "baseline_timestamp": previous["timestamp"],
        "days_since_baseline": days,
        "due_on": (when + timedelta(days=7)).date().isoformat(),
        "reason": None if days >= MIN_DAYS_BETWEEN else (
            f"Only {days} days since the baseline. A weekly rate computed "
            f"from runs less than {MIN_DAYS_BETWEEN} days apart is noise "
            "dressed as a measurement — the provider's own run-to-run "
            "variation would dominate the number."),
    }


def run_repeat(config: Optional[SearchConfig] = None, provider=None,
               data_dir: Optional[str] = None, force: bool = False) -> Dict:
    """Second measurement pass, reported as a rate against the baseline.

    Deliberately REFUSES when the gap is too short, unless forced. The
    number this produces is the one most likely to be quoted at a client,
    and a quotable number computed from two runs two days apart is the
    single easiest way for this project to put a fabricated figure into
    someone's slide deck.
    """
    plan = plan_repeat(data_dir)
    if not plan.get("ready") and not force:
        raise RuntimeError(plan.get("reason") or "Repeat run is not due yet.")

    previous = _last_yield_run(data_dir)
    # A NEW run_id: the point is fresh inventory, so nothing is reused.
    run_id = f"repeat-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    report = run_yield(config=config, provider=provider, run_id=run_id,
                       data_dir=data_dir)
    report["experiment"] = "repeat_yield"
    report["baseline_run_id"] = (previous or {}).get("run_id")
    report["new_since_baseline"] = yield_measure.new_since(report, previous)
    report["rate"] = yield_measure.qualifying_rate_per_week(report, previous)
    save_result(report, data_dir)
    return report


def _last_yield_run(data_dir: Optional[str] = None) -> Optional[Dict]:
    runs = [r for r in load_results(data_dir)
            if r.get("experiment") in ("full_yield", "repeat_yield")]
    return runs[-1] if runs else None


# --- CLI ---------------------------------------------------------------

def _print_plan(plan: Dict, config: Optional[SearchConfig] = None) -> None:
    print(json.dumps(plan, indent=2))
    if config is not None and plan.get("max_records"):
        print()
        print("COST: " + cost_note(config, plan["max_records"]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("experiment", choices=["ab", "yield", "repeat"])
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the plan and cost estimate; spend nothing")
    parser.add_argument("--run-id", default=None,
                        help="Resume a previous run by id (yield only)")
    parser.add_argument("--force", action="store_true",
                        help="repeat only: run before the minimum gap has "
                             "elapsed. The resulting rate is not trustworthy")
    args = parser.parse_args(argv)

    config = None
    try:
        config = load_config()
    except Exception as e:
        if args.experiment != "ab":
            print(f"❌ No valid search configuration: {e}")
            return 1

    if args.experiment == "ab":
        plan = plan_ab()
        if args.dry_run:
            _print_plan(plan, config)
            return 0
        credentials.enforce("verification: Hastings A/B")
        result = run_ab()
        print(json.dumps(result, indent=2))
        print("\n" + result["verdict"]["finding"])
        return 0

    if args.experiment == "yield":
        plan = plan_yield(config)
        if args.dry_run:
            _print_plan(plan, config)
            return 0
        credentials.enforce("verification: full yield")
        run_id = args.run_id
        if run_id:
            print(f"Resuming run {run_id} — cells already in the snapshot "
                  "ledger will be re-fetched, not re-triggered.")
        report = run_yield(config=config, run_id=run_id)
        print(yield_measure.format_report(report))
        print(f"\nrun_id: {report['run_id']}  "
              "(pass this to --run-id to resume without re-spending)")
        return 0

    plan = plan_repeat()
    if args.dry_run or not plan.get("ready"):
        _print_plan(plan, config)
        if not plan.get("ready") and not args.force:
            return 0 if args.dry_run else 1
    credentials.enforce("verification: repeat yield")
    report = run_repeat(config=config, force=args.force)
    print(yield_measure.format_report(report))
    print("\nRATE: " + json.dumps(report.get("rate"), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
