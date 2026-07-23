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

# HTTP timeout (seconds) applied to every outbound request.
HTTP_TIMEOUT = float(get("HTTP_TIMEOUT", "30"))
