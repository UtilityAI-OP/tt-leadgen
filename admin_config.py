"""
Operational settings an admin can change, and the record of who changed
them.

WHAT LIVES HERE, AND WHAT DELIBERATELY DOES NOT
-----------------------------------------------
Here: values whose correct setting is a BUSINESS decision, changes over
time, and can be judged by the person making it.

    buyers_premium_rate   commercial terms; already moved twice
    buyers_premium_cap    commercial terms; feeds expected_revenue
    score_threshold       the qualification bar

NOT here, and the reasoning is in docs/HANDOVER_SOURCE.md section 12.8:

    scoring weights (60/30/10) and bonus values
        A MODEL, not a setting. An admin moving value from 60 to 75
        changes what the system MEANS by a good lead, with no feedback
        loop to tell them whether it helped. The last time this model was
        tuned without evidence it ranked a $10,000 mower above a
        $160,000 Case IH Magnum. They stay in scoring.py, where changing
        them requires someone who understands the consequence.

    ENABLE_STALE_AGING
        Off pending evidence that listings are re-seen across runs. A
        toggle invites flipping it before that evidence exists, which is
        the exact mistake it guards against.

    session lifetimes, OPENAI_MODEL, HTTP timeouts
        Deployment concerns, not admin concerns. They stay in .env.

    credentials, of any kind
        Never. .env only, with /setup showing configured-or-missing.

PRECEDENCE, STATED ONCE
-----------------------
For the values here, the STORED value wins and `.env` is the bootstrap
seed used only when nothing has been stored yet. Two sources of truth is
the drift problem this project has fought repeatedly, so there is exactly
one: whatever an admin last saved.

The consequence to know about: after an admin has saved a premium rate,
editing BUYERS_PREMIUM_RATE in .env does nothing. The /setup page
therefore labels those keys as managed in Settings, so nobody edits a
file expecting an effect.

EVERY CHANGE IS RECORDED
------------------------
`data/config_audit.json` keeps who, when, old value, new value and — for
the threshold — a required reason. The threshold is the one number whose
provenance is already known to be shaky (it was calibrated against the
wrong market; see HANDOVER_SOURCE 13.3), so a change to it that nobody can
reconstruct is exactly what must not happen.

See tests/test_admin_config.py.
"""
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

import settings
from filelock_compat import FileLock
from paths import DATA_DIR

CONFIG_FILENAME = "admin_config.json"
AUDIT_FILENAME = "config_audit.json"

MAX_AUDIT_ENTRIES = 500
MIN_REASON_LENGTH = 10

# Bounds. Each is a real constraint, not a guess.
MIN_THRESHOLD, MAX_THRESHOLD = 0, 100
# A premium rate above 1.0 would mean charging more than the hammer price.
MAX_PREMIUM_RATE = 1.0


class AdminConfigError(ValueError):
    """A setting was refused. The message names the field and the bound,
    because an admin who is told only "invalid" will try again with
    another guess."""


def config_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, CONFIG_FILENAME)


def audit_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, AUDIT_FILENAME)


# --- validators --------------------------------------------------------

def validate_threshold(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdminConfigError(
            f"score_threshold must be a whole number between "
            f"{MIN_THRESHOLD} and {MAX_THRESHOLD}, got {value!r}.")
    if isinstance(value, float) and not value.is_integer():
        raise AdminConfigError(
            f"score_threshold must be a whole number, got {value!r}.")
    value = int(value)
    if not MIN_THRESHOLD <= value <= MAX_THRESHOLD:
        raise AdminConfigError(
            f"score_threshold must be between {MIN_THRESHOLD} and "
            f"{MAX_THRESHOLD}, got {value}. A score can never fall outside "
            "that range, so a threshold outside it either qualifies "
            "everything or nothing.")
    return value


def validate_premium_rate(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdminConfigError(
            f"buyers_premium_rate must be a number, got {value!r}. It is a "
            "FRACTION, so 5% is 0.05.")
    value = float(value)
    if value <= 0:
        raise AdminConfigError(
            f"buyers_premium_rate must be greater than 0, got {value}. A "
            "zero or negative rate would make every lead worth nothing and "
            "score accordingly.")
    if value > MAX_PREMIUM_RATE:
        raise AdminConfigError(
            f"buyers_premium_rate must be at most {MAX_PREMIUM_RATE} "
            f"(100%), got {value}. Values above 1 usually mean a percentage "
            "was entered instead of a fraction — 5% is 0.05, not 5.")
    return value


def validate_premium_cap(value) -> Optional[float]:
    """None means genuinely uncapped, which is a legitimate setting."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.strip().lower() in ("none", "uncapped"):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdminConfigError(
            f"buyers_premium_cap must be a number of dollars, or blank for "
            f"uncapped, got {value!r}.")
    value = float(value)
    if value <= 0:
        raise AdminConfigError(
            f"buyers_premium_cap must be greater than 0, got {value}. Leave "
            "it blank for uncapped — a zero cap would mean every lot earns "
            "nothing, which is never the intent.")
    return value


def validate_excluded_seller_names(value) -> List[str]:
    """Normalize a list of seller names to exclude. Case-insensitive matching."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        # Split by comma and strip whitespace
        names = [name.strip() for name in value.split(",")]
        return [name for name in names if name]
    if isinstance(value, list):
        # Clean up list items
        names = [str(name).strip() for name in value if name]
        return names
    raise AdminConfigError(
        f"excluded_seller_names must be a comma-separated list or array, "
        f"got {value!r}.")


FIELDS = {
    "score_threshold": validate_threshold,
    "buyers_premium_rate": validate_premium_rate,
    "buyers_premium_cap": validate_premium_cap,
    "excluded_seller_names": validate_excluded_seller_names,
}

# Fields whose change must carry a written reason. The threshold is here
# because its current value is provisional and known to be calibrated
# against unrepresentative data — a change nobody can reconstruct is the
# specific failure to prevent.
REASON_REQUIRED = frozenset({"score_threshold"})


# --- the store ---------------------------------------------------------

class AdminConfigStore:
    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or DATA_DIR
        self.path = config_path(self.data_dir)
        self.audit = audit_path(self.data_dir)
        self.lock_path = os.path.join(self.data_dir, ".adminconfig.lock")
        os.makedirs(self.data_dir, exist_ok=True)

    def _lock(self):
        return FileLock(self.lock_path)

    def _read(self) -> Dict:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            raise AdminConfigError(
                f"{self.path} exists but could not be read. Refusing to fall "
                "back to defaults: silently reverting the premium rate to a "
                "built-in value would change the revenue figure written to "
                "the CRM with nothing to show it had happened.")

    def _write(self, data: Dict) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    # -- reads ----------------------------------------------------------

    def get(self, field: str):
        """The stored value, or the bootstrap seed from .env / code.

        The seed is READ ONLY — reading it does not store it. A value is
        only written when an admin saves one, so `has_stored()` stays an
        honest answer to "has anyone decided this yet".
        """
        if field not in FIELDS:
            raise AdminConfigError(f"Unknown setting {field!r}.")
        stored = self._read()
        if field in stored:
            return stored[field]
        return _seed(field)

    def has_stored(self, field: str) -> bool:
        return field in self._read()

    def all(self) -> Dict:
        stored = self._read()
        return {
            field: {
                "value": stored.get(field, _seed(field)),
                "stored": field in stored,
                "source": "admin" if field in stored else "default",
                "reason_required": field in REASON_REQUIRED,
            }
            for field in FIELDS
        }

    # -- writes ---------------------------------------------------------

    def set(self, field: str, value, user, reason: Optional[str] = None) -> Dict:
        """Validate, persist and record one change.

        `user` is required. A configuration change is an action by a
        person on a shared system, recorded the same way a contact is —
        see contact_status.py for the same principle applied to leads.
        """
        if field not in FIELDS:
            raise AdminConfigError(
                f"Unknown setting {field!r}. Valid: {', '.join(sorted(FIELDS))}.")
        if user is None:
            raise AdminConfigError(
                "A configuration change must be attributable to a person.")

        reason = (reason or "").strip()
        if field in REASON_REQUIRED and len(reason) < MIN_REASON_LENGTH:
            raise AdminConfigError(
                f"Changing {field} requires a written reason of at least "
                f"{MIN_REASON_LENGTH} characters. This value is provisional "
                "and was calibrated against pre-fix data; a change nobody "
                "can reconstruct later is exactly what must not happen. Say "
                "what you observed that justifies the new value.")

        validated = FIELDS[field](value)

        with self._lock():
            stored = self._read()
            previous = stored.get(field, _seed(field))
            stored[field] = validated
            self._write(stored)
            entry = {
                "field": field,
                "old_value": previous,
                "new_value": validated,
                "was_default": field not in stored or previous == _seed(field),
                "user_id": user.id,
                "username": user.username,
                "display_name": user.display_name,
                "at": datetime.now().isoformat(),
                "reason": reason or None,
            }
            self._append_audit(entry)
        return entry

    def _append_audit(self, entry: Dict) -> None:
        rows: List[Dict] = []
        if os.path.exists(self.audit):
            try:
                with open(self.audit, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                rows = loaded if isinstance(loaded, list) else []
            except (OSError, ValueError):
                rows = []
        rows.append(entry)
        rows = rows[-MAX_AUDIT_ENTRIES:]
        tmp = self.audit + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=2)
        os.replace(tmp, self.audit)

    def history(self, field: Optional[str] = None, limit: int = 50) -> List[Dict]:
        if not os.path.exists(self.audit):
            return []
        try:
            with open(self.audit, "r", encoding="utf-8") as handle:
                rows = json.load(handle)
            rows = rows if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []
        if field:
            rows = [r for r in rows if r.get("field") == field]
        return list(reversed(rows[-limit:]))


def _seed(field: str):
    """The value to use before an admin has ever saved one.

    Read from .env, then from the documented code default. This is the
    ONLY place .env is consulted for these fields, and only when nothing
    has been stored.
    """
    if field == "score_threshold":
        from config import SCORE_THRESHOLD

        return SCORE_THRESHOLD
    if field == "buyers_premium_rate":
        raw = settings.get("BUYERS_PREMIUM_RATE")
        if raw is not None:
            try:
                value = float(str(raw).strip())
                if value > 0:
                    return value
            except ValueError:
                pass
        from premium import DEFAULT_PREMIUM_RATE

        return DEFAULT_PREMIUM_RATE
    if field == "buyers_premium_cap":
        raw = settings.get("BUYERS_PREMIUM_CAP")
        if raw is not None:
            text = str(raw).strip().lower()
            if text in ("", "none", "null", "uncapped", "0"):
                return None
            try:
                return float(text)
            except ValueError:
                pass
        from premium import DEFAULT_PREMIUM_CAP

        return DEFAULT_PREMIUM_CAP
    if field == "excluded_seller_names":
        raw = settings.get("EXCLUDED_SELLER_NAMES")
        if raw:
            return validate_excluded_seller_names(raw)
        return []
    raise AdminConfigError(f"No seed defined for {field!r}.")


# --- module-level accessors -------------------------------------------
# One shared store, so the scan path and the HTTP path read the same
# values without either constructing its own.

_store: Optional[AdminConfigStore] = None


def store() -> AdminConfigStore:
    global _store
    if _store is None:
        _store = AdminConfigStore()
    return _store


def set_store(new_store: AdminConfigStore) -> None:
    """Point the accessors at a different store. Tests use this."""
    global _store
    _store = new_store


def score_threshold() -> int:
    return validate_threshold(store().get("score_threshold"))


def premium_rate() -> float:
    return validate_premium_rate(store().get("buyers_premium_rate"))


def premium_cap() -> Optional[float]:
    return validate_premium_cap(store().get("buyers_premium_cap"))


def excluded_seller_names() -> List[str]:
    """Get the list of excluded seller names (case-insensitive for matching)."""
    return validate_excluded_seller_names(store().get("excluded_seller_names"))
