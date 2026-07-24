"""
Central configuration / secret loading — single source of truth.

Every secret is read from the environment (populated from .env by
load_dotenv). Nothing is hardcoded and there are no defaults that would
mask a missing key: a client that needs a credential calls `require()`,
which raises a clear MissingConfigError naming exactly what is absent.
"""
import os
from typing import List
from dotenv import load_dotenv
from paths import ENV_FILE

# Load .env once, here, for the whole app. Existing real environment
# variables win over .env values (so container/CI env can override).
load_dotenv(ENV_FILE, override=False)


class MissingConfigError(RuntimeError):
    """Raised when a required environment variable is absent/blank."""


def get(name: str, default=None):
    """Return an env var, treating blank/whitespace as absent."""
    val = os.getenv(name)
    if val is not None and val.strip() == "":
        val = None
    return val if val is not None else default


def has(name: str) -> bool:
    return get(name) is not None


def require(*names: str) -> List[str]:
    """Return the values for `names`, or raise MissingConfigError listing
    every one that is missing. Use at client startup so a missing key
    fails loudly and clearly instead of silently degrading."""
    missing = [n for n in names if not has(n)]
    if missing:
        raise MissingConfigError(
            "Missing required environment variable(s): "
            + ", ".join(missing)
            + ". Copy .env.example to .env and fill them in "
            + "(or export them in the environment)."
        )
    return [get(n) for n in names]


# --- Convenience accessors (None when unset) ---
BRIGHT_DATA_API_KEY = get("BRIGHT_DATA_API_KEY")
BRIGHT_DATA_DATASET_ID = get("BRIGHT_DATA_DATASET_ID")
IRONVALUE_API_KEY = get("IRONVALUE_API_KEY")
OPENAI_API_KEY = get("OPENAI_API_KEY")
TELEGRAM_BOT_TOKEN = get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = get("TELEGRAM_CHAT_ID")
ODOO_URL = get("ODOO_URL")
ODOO_DB = get("ODOO_DB")
ODOO_USERNAME = get("ODOO_USERNAME")
ODOO_API_KEY = get("ODOO_API_KEY")


def _int(name):
    """Odoo record ids are per-database. Read them from env so moving
    QA -> production is a config change, not a code edit."""
    raw = get(name)
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def _int_list(name):
    raw = get(name)
    if raw is None:
        return []
    out = []
    for part in str(raw).replace(";", ",").split(","):
        part = part.strip()
        if part:
            try:
                out.append(int(part))
            except ValueError:
                pass
    return out


# --- Odoo record ids (per-database; see .env.example for QA values) ---
# Ownership: without these an opportunity is assigned to the service
# account and to no sales team, which hides it behind the CRM's default
# "My Pipeline" filter.
ODOO_USER_ID = _int("ODOO_USER_ID")
ODOO_TEAM_ID = _int("ODOO_TEAM_ID")
# Attribution: makes "everything the tool sourced" a query rather than a
# memory, which is what the commission trail depends on.
ODOO_SOURCE_ID = _int("ODOO_SOURCE_ID")
ODOO_MEDIUM_ID = _int("ODOO_MEDIUM_ID")
ODOO_CAMPAIGN_ID = _int("ODOO_CAMPAIGN_ID")
ODOO_TAG_IDS = _int_list("ODOO_TAG_IDS")
# Optional: entry stage. Left unset until the client signs off on a
# dedicated "Sourced — Unworked" stage; unset means Odoo picks the
# lowest-sequence stage.
ODOO_STAGE_ID = _int("ODOO_STAGE_ID")

# HTTP timeout (seconds) applied to every outbound request.
HTTP_TIMEOUT = float(get("HTTP_TIMEOUT", "30"))
