"""
Per-run yield numbers, persisted.

These are the client's economics, not debug output. The provider bills
per record fetched, but only in-market records are usable — and the
measured in-market rate even under correct targeting was 10/18 and 13/23
(2026-07-28). Cost-per-usable-listing is therefore roughly double the
headline spend, and that is only visible if the counts are kept.

Stored as a bounded rolling history so the dashboard can show the last
run and a short trend without the file growing without limit.
"""
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

from paths import DATA_DIR

RUN_STATS_FILENAME = "run_stats.json"
MAX_RUNS_KEPT = 50


def stats_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, RUN_STATS_FILENAME)


def _read(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        # A corrupt history must not take a scan down with it.
        return []


def record_run_stats(stats: Dict, data_dir: Optional[str] = None,
                     error: Optional[str] = None) -> Dict:
    """Append one run's stats. Returns the stored entry."""
    path = stats_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    entry = {
        "timestamp": datetime.now().isoformat(),
        "fetched": (stats or {}).get("fetched", 0),
        "in_market": (stats or {}).get("in_market", 0),
        "out_of_state": (stats or {}).get("out_of_state", 0),
        "unparseable_location": (stats or {}).get("unparseable_location", 0),
        "rejected_states": (stats or {}).get("rejected_states", {}),
        "provider_calls": (stats or {}).get("provider_calls", 0),
        "kept_after_content_filters": (stats or {}).get("kept_after_content_filters", 0),
        "processed": (stats or {}).get("processed", 0),
        # Category tagging is recorded even when enforcement is off, so
        # the client can see what WOULD be excluded before switching it on.
        "equipment_categories": (stats or {}).get("equipment_categories", {}),
        "rejected_by_category": (stats or {}).get("rejected_by_category", 0),
        "category_enforcement": (stats or {}).get("category_enforcement", False),
        "error": error,
    }

    history = _read(path)
    history.append(entry)
    history = history[-MAX_RUNS_KEPT:]

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)
    os.replace(tmp, path)
    return entry


def record_run_error(message: str, data_dir: Optional[str] = None) -> Dict:
    """Record a failed run so a scan that never fetched is visible too —
    an empty last-run display and a failing one must not look alike."""
    return record_run_stats({}, data_dir=data_dir, error=str(message)[:500])


def last_run(data_dir: Optional[str] = None) -> Optional[Dict]:
    history = _read(stats_path(data_dir))
    return history[-1] if history else None


def recent_runs(limit: int = 10, data_dir: Optional[str] = None) -> List[Dict]:
    return list(reversed(_read(stats_path(data_dir))[-limit:]))
