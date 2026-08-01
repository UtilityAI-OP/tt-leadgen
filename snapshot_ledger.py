"""
Persisted record of every Bright Data snapshot this project triggers.

WHY THIS EXISTS
---------------
A 12-request measurement run was interrupted twice. The first time the
process was killed; the second it crashed on an unhandled HTTP 400
("Customer is not active"). Both times the already-billed snapshots
survived on the provider's side — but nothing local recorded their ids,
so recovering them meant reading a log file by hand.

Worse, the ad-hoc recovery script waited 30 minutes for one snapshot,
gave up, and returned an empty list. 282 already-paid records silently
became "no results". ZERO RECORDS AND UNKNOWN RECORDS ARE DIFFERENT
FACTS, and collapsing them is the same class of error as every other
defect on this project: absent data quietly becoming a definite value.

So: every snapshot id is written down at TRIGGER time, before anything
can go wrong, along with what it was for and whether its records have
been consumed. A crash resumes from the ledger without re-spending, and a
snapshot that never becomes ready is recorded as STUCK and reported —
never treated as empty.

STATES
    triggered  id issued, not yet confirmed ready
    ready      provider reports the snapshot is available
    consumed   records fetched and used by a run
    stuck      polled past its deadline without becoming ready
    failed     the provider reported an error for this snapshot

See tests/test_snapshot_ledger.py.
"""
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

from paths import DATA_DIR

LEDGER_FILENAME = "snapshot_ledger.json"

TRIGGERED = "triggered"
READY = "ready"
CONSUMED = "consumed"
STUCK = "stuck"
FAILED = "failed"

# A snapshot polled for longer than this without becoming ready is
# recorded STUCK. It is NOT deleted and NOT treated as empty — it stays in
# the ledger so it can be retried later, because it has already been paid
# for.
DEFAULT_STUCK_AFTER_SECONDS = 1800


def ledger_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, LEDGER_FILENAME)


def _read(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write(path: str, rows: List[Dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)
    os.replace(tmp, path)


def record_trigger(snapshot_id: str, keyword: str, city: str,
                   run_id: Optional[str] = None, limit: Optional[int] = None,
                   data_dir: Optional[str] = None) -> Dict:
    """Write the snapshot down the moment it is issued.

    Called BEFORE polling, so an id is never lost to a crash between
    trigger and first poll — the window in which money is already spent
    but nothing local knows about it.
    """
    path = ledger_path(data_dir)
    rows = _read(path)
    entry = {
        "snapshot_id": snapshot_id,
        "run_id": run_id,
        "keyword": keyword,
        "city": city,
        "limit": limit,
        "state": TRIGGERED,
        "triggered_at": datetime.now().isoformat(),
        "updated_at": datetime.now().isoformat(),
        "records": None,      # None = unknown, NOT zero
        "note": None,
    }
    rows.append(entry)
    _write(path, rows)
    return entry


def update_state(snapshot_id: str, state: str, records: Optional[int] = None,
                 note: Optional[str] = None, data_dir: Optional[str] = None) -> Optional[Dict]:
    path = ledger_path(data_dir)
    rows = _read(path)
    for row in rows:
        if row.get("snapshot_id") == snapshot_id:
            row["state"] = state
            row["updated_at"] = datetime.now().isoformat()
            if records is not None:
                row["records"] = records
            if note is not None:
                row["note"] = note
            _write(path, rows)
            return row
    return None


def find(keyword: str, city: str, run_id: Optional[str] = None,
         data_dir: Optional[str] = None) -> Optional[Dict]:
    """Most recent reusable snapshot for a (keyword, city) cell.

    A CONSUMED snapshot is still reusable — the records are already paid
    for and the provider will serve them again for free.
    """
    rows = _read(ledger_path(data_dir))
    matches = [r for r in rows
               if r.get("keyword") == keyword and r.get("city") == city
               and (run_id is None or r.get("run_id") == run_id)
               and r.get("state") in (TRIGGERED, READY, CONSUMED, STUCK)]
    return matches[-1] if matches else None


def unconsumed(data_dir: Optional[str] = None) -> List[Dict]:
    """Snapshots that were paid for but whose records were never used."""
    return [r for r in _read(ledger_path(data_dir))
            if r.get("state") in (TRIGGERED, READY, STUCK)]


def stuck(data_dir: Optional[str] = None) -> List[Dict]:
    return [r for r in _read(ledger_path(data_dir)) if r.get("state") == STUCK]


def all_entries(data_dir: Optional[str] = None) -> List[Dict]:
    return _read(ledger_path(data_dir))


def summary(data_dir: Optional[str] = None) -> Dict:
    rows = _read(ledger_path(data_dir))
    by_state: Dict[str, int] = {}
    for r in rows:
        by_state[r.get("state")] = by_state.get(r.get("state"), 0) + 1
    known = [r["records"] for r in rows if isinstance(r.get("records"), int)]
    return {
        "snapshots": len(rows),
        "by_state": by_state,
        "records_known": sum(known),
        # Snapshots whose record count we genuinely do not know. Reported
        # separately so it can never be read as zero.
        "records_unknown_snapshots": sum(1 for r in rows if r.get("records") is None),
        "unconsumed": len(unconsumed(data_dir)),
        "stuck": len(stuck(data_dir)),
    }
