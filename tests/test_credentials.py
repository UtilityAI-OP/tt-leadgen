"""
The credential contract, pinned.

Three properties are load-bearing and every one of them is a defect this
project has already made in some form:

  1. A missing required credential ABORTS and NAMES THE KEY. Not a
     fallback, not a partial run, not a generic "unable to initialize".
  2. A partially configured optional group is an ERROR AT STARTUP, not a
     failure buried per-listing inside a scan.
  3. NO VALUE IS EVER RENDERED. The status payload the HTTP page draws
     from must be incapable of carrying a secret, so the test plants
     distinctive values and asserts they appear nowhere in the output.
"""
import json
import os

import pytest

import credentials
import settings
from credentials import MissingCredentialsError


# Distinctive sentinels: if any of these ever appears in a status payload,
# a console report or an exception message, a value has leaked.
SENTINELS = {
    "BRIGHT_DATA_API_KEY": "SENTINEL-brightdata-key-a1b2c3",
    "BRIGHT_DATA_DATASET_ID": "SENTINEL-dataset-d4e5f6",
    "ODOO_URL": "https://SENTINEL-odoo-host.invalid",
    "ODOO_DB": "SENTINEL-db-g7h8i9",
    "ODOO_USERNAME": "SENTINEL-user@invalid.test",
    "ODOO_API_KEY": "SENTINEL-odoo-key-j1k2l3",
    "TELEGRAM_BOT_TOKEN": "SENTINEL-telegram-token-m4n5o6",
    "TELEGRAM_CHAT_ID": "SENTINEL-chat-p7q8r9",
    "OPENAI_API_KEY": "SENTINEL-openai-key-s1t2u3",
}

# Required, and explicit so Odoo never chooses the entry stage itself —
# but a record id, not a secret. It is kept OUT of SENTINELS because the
# leak tests scan for sentinel substrings, and a bare record id is a
# digit that legitimately appears throughout the guidance text.
STAGE_ID = "987654"

ALL_KEYS = [c.key for c in credentials.CREDENTIALS] + [t.key for t in credentials.TUNABLES]


@pytest.fixture
def env(monkeypatch):
    """Start every test from a fully blank environment.

    settings.get() reads os.getenv live, so clearing here is enough — no
    module reload is needed and nothing leaks in from the developer's own
    .env (which python-dotenv has already loaded into the process).
    """
    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv(key, "")

    def set_keys(**pairs):
        for key, value in pairs.items():
            monkeypatch.setenv(key, value)

    return set_keys


def _set_required(env):
    env(**{k: SENTINELS[k] for k in
           ("BRIGHT_DATA_API_KEY", "BRIGHT_DATA_DATASET_ID",
            "ODOO_URL", "ODOO_DB", "ODOO_USERNAME", "ODOO_API_KEY")})
    env(ODOO_STAGE_ID=STAGE_ID)


# --- 1. required credentials -------------------------------------------

def test_blank_environment_is_not_ok(env):
    snapshot = credentials.status()
    assert snapshot["ok"] is False
    assert snapshot["missing_required"]


def test_every_required_key_is_reported_missing_by_name(env):
    """The operator must be told WHICH key, not that 'config is bad'."""
    snapshot = credentials.status()
    required = {c.key for c in credentials.CREDENTIALS if c.required}
    assert set(snapshot["missing_required"]) == required


def test_enforce_raises_naming_every_missing_key(env):
    with pytest.raises(MissingCredentialsError) as excinfo:
        credentials.enforce("test")
    message = str(excinfo.value)
    for cred in credentials.CREDENTIALS:
        if cred.required:
            assert cred.key in message, f"{cred.key} missing from the error"


def test_enforce_error_says_where_to_get_the_key(env):
    """A credential error that sends someone to the source code is a
    credential error that gets guessed at instead."""
    with pytest.raises(MissingCredentialsError) as excinfo:
        credentials.enforce("test")
    message = str(excinfo.value)
    assert "brightdata.com" in message
    assert ".env.example" in message


def test_one_missing_required_key_still_aborts(env):
    """No partial runs: all-but-one is not good enough."""
    _set_required(env)
    os.environ["ODOO_API_KEY"] = ""
    with pytest.raises(MissingCredentialsError) as excinfo:
        credentials.enforce("test")
    assert "ODOO_API_KEY" in str(excinfo.value)


def test_whitespace_only_counts_as_missing(env):
    """A pasted stray space is an unset key, not a key with a space in
    it — settings.get() already treats blank as absent and the registry
    must not undo that."""
    _set_required(env)
    os.environ["BRIGHT_DATA_API_KEY"] = "   "
    assert credentials.status()["ok"] is False
    assert "BRIGHT_DATA_API_KEY" in credentials.status()["missing_required"]


def test_all_required_present_is_ok(env):
    _set_required(env)
    snapshot = credentials.enforce("test")
    assert snapshot["ok"] is True
    assert snapshot["missing_required"] == []


# --- 2. optional groups are all-or-nothing -----------------------------

def test_telegram_fully_blank_is_fine(env):
    """The whole point of optional: leave it all blank, alerts are off."""
    _set_required(env)
    snapshot = credentials.status()
    assert snapshot["ok"] is True


def test_telegram_half_configured_is_a_startup_error(env):
    """A token with no chat id fails at send time, per listing, buried in
    scan output. It must fail here instead."""
    _set_required(env)
    env(TELEGRAM_BOT_TOKEN=SENTINELS["TELEGRAM_BOT_TOKEN"])
    with pytest.raises(MissingCredentialsError) as excinfo:
        credentials.enforce("test")
    assert "TELEGRAM_CHAT_ID" in str(excinfo.value)


def test_telegram_both_set_is_fine(env):
    _set_required(env)
    env(TELEGRAM_BOT_TOKEN=SENTINELS["TELEGRAM_BOT_TOKEN"],
        TELEGRAM_CHAT_ID=SENTINELS["TELEGRAM_CHAT_ID"])
    assert credentials.enforce("test")["ok"] is True


def test_odoo_record_ids_are_independently_optional(env):
    """A team id with no user id is a legitimate setup, so this group is
    explicitly exempt from the all-or-nothing rule."""
    _set_required(env)
    env(ODOO_TEAM_ID="1")
    assert credentials.status()["ok"] is True


# --- 3. no value ever leaves the process -------------------------------

def _payload_text() -> str:
    """Everything the status layer can emit, as one searchable string."""
    return json.dumps(credentials.status()) + "\n".join(credentials.report_lines())


def test_status_payload_contains_no_credential_value(env):
    """The setup page renders /api/setup. If a value can reach that
    payload it can reach a browser, a screenshot and a support ticket."""
    _set_required(env)
    env(TELEGRAM_BOT_TOKEN=SENTINELS["TELEGRAM_BOT_TOKEN"],
        TELEGRAM_CHAT_ID=SENTINELS["TELEGRAM_CHAT_ID"],
        OPENAI_API_KEY=SENTINELS["OPENAI_API_KEY"])
    text = _payload_text()
    for key, value in SENTINELS.items():
        assert value not in text, f"{key}'s value leaked into the status payload"


def test_no_partial_or_masked_value_either(env):
    """A masked secret is a secret with a hint attached. Assert that not
    even a prefix of a value appears."""
    _set_required(env)
    text = _payload_text()
    for value in SENTINELS.values():
        # Strip a URL scheme first: "http" is a prefix of the ODOO_URL
        # sentinel AND a legitimate word in the guidance text, so testing
        # it proves nothing. The distinctive part is what follows.
        distinctive = value.split("://")[-1]
        for length in (4, 6, 8):
            fragment = distinctive[:length]
            assert fragment not in text, (
                f"a {length}-character prefix of a credential appears in the "
                "status payload — masking is still leaking"
            )


def test_enforce_error_message_contains_no_values(env):
    """Error text is the most-copied string in any system. It must be
    safe to paste into a ticket."""
    _set_required(env)
    env(TELEGRAM_BOT_TOKEN=SENTINELS["TELEGRAM_BOT_TOKEN"])
    with pytest.raises(MissingCredentialsError) as excinfo:
        credentials.enforce("test")
    message = str(excinfo.value)
    for value in SENTINELS.values():
        assert value not in message


def test_status_entries_expose_only_a_boolean(env):
    """Structural guard: the per-credential dict must carry `configured`
    as a bool and must not grow a value-bearing field."""
    _set_required(env)
    allowed = {"key", "label", "required", "configured", "purpose", "where",
               "breaks_without", "notes"}
    for group in credentials.status()["groups"]:
        for entry in group["entries"]:
            assert set(entry) == allowed, (
                "a field was added to the setup payload — confirm it cannot "
                "carry a credential value before widening this test"
            )
            assert isinstance(entry["configured"], bool)


# --- registry integrity ------------------------------------------------

def test_every_credential_documents_itself(env):
    """The registry IS the documentation the operator reads on the setup
    page. An undocumented key is one they will guess at."""
    for cred in credentials.CREDENTIALS:
        assert cred.purpose.strip(), f"{cred.key} has no purpose"
        assert cred.where.strip(), f"{cred.key} says nowhere to obtain it"
        assert cred.breaks_without.strip(), f"{cred.key} says nothing about impact"
        assert cred.group in credentials.GROUPS, f"{cred.key} has an unknown group"


def test_env_example_declares_every_registered_key(env):
    """.env.example and the registry must not drift: a key the code
    requires but the template omits is a key nobody knows to set."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        ".env.example")
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    declared = {line.split("=", 1)[0].strip()
                for line in text.splitlines()
                if "=" in line and not line.strip().startswith("#")}
    for key in ALL_KEYS:
        assert key in declared, f"{key} is missing from .env.example"


def test_env_example_has_no_values_at_all(env):
    """Every slot blank. Not a sample value, not a plausible-looking
    placeholder — nothing that could be mistaken for a working default or
    left in place by accident."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        ".env.example")
    with open(path, "r", encoding="utf-8") as f:
        for number, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, _, value = stripped.partition("=")
            assert value == "", (
                f".env.example line {number} assigns a value to {key.strip()}: "
                "every slot must be blank"
            )


def test_no_credential_has_a_default_in_settings(env):
    """settings.py must expose None for an unset credential, never a
    substitute. This is what makes 'missing' detectable at all."""
    for cred in credentials.CREDENTIALS:
        assert settings.get(cred.key) is None, (
            f"{cred.key} resolved to a value in a blank environment — "
            "something is supplying a default"
        )
