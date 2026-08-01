"""
Admin-editable operational settings, their bounds, and the audit trail.

The client's rule: "a bad value is refused with the field named, never a
silently broken scan." Every validator is tested at its boundaries, and
the threshold — the one number whose provenance is already known to be
shaky — cannot be changed without a written reason.
"""
import json

import pytest

import admin_config
from admin_config import (AdminConfigError, AdminConfigStore, FIELDS,
                          REASON_REQUIRED, validate_premium_cap,
                          validate_premium_rate, validate_threshold)
from users import ROLE_ADMIN, UserStore

PASSWORD = "correct-horse-battery"


@pytest.fixture
def store(tmp_path):
    return AdminConfigStore(data_dir=str(tmp_path))


@pytest.fixture
def admin(tmp_path):
    return UserStore(data_dir=str(tmp_path)).create("boss", PASSWORD,
                                                    role=ROLE_ADMIN)


REASON = "Recalibrated against the first clean yield run, run_id yield-001."


# --- bounds: every refusal names the field --------------------------

@pytest.mark.parametrize("value", [-1, 101, 1000, -50])
def test_a_threshold_outside_0_100_is_refused(value):
    with pytest.raises(AdminConfigError, match="score_threshold"):
        validate_threshold(value)


@pytest.mark.parametrize("value", [0, 1, 58, 99, 100])
def test_a_threshold_inside_the_range_is_accepted(value):
    assert validate_threshold(value) == value


@pytest.mark.parametrize("value", ["58", None, True, 58.5, [58]])
def test_a_non_numeric_threshold_is_refused(value):
    with pytest.raises(AdminConfigError, match="score_threshold"):
        validate_threshold(value)


@pytest.mark.parametrize("value", [0, -0.05, -1])
def test_a_zero_or_negative_premium_rate_is_refused(value):
    with pytest.raises(AdminConfigError, match="buyers_premium_rate"):
        validate_premium_rate(value)


def test_a_rate_above_one_is_refused_with_the_likely_mistake_named():
    """5 instead of 0.05 is the mistake people actually make."""
    with pytest.raises(AdminConfigError) as excinfo:
        validate_premium_rate(5)
    assert "0.05, not 5" in str(excinfo.value)


@pytest.mark.parametrize("value", [0.001, 0.05, 0.5, 1.0])
def test_a_sane_rate_is_accepted(value):
    assert validate_premium_rate(value) == value


@pytest.mark.parametrize("value", [0, -1, -7500])
def test_a_cap_at_or_below_zero_is_refused(value):
    with pytest.raises(AdminConfigError, match="buyers_premium_cap"):
        validate_premium_cap(value)


def test_a_blank_cap_means_uncapped_which_is_legitimate():
    for value in (None, "", "none", "uncapped"):
        assert validate_premium_cap(value) is None


def test_a_positive_cap_is_accepted():
    assert validate_premium_cap(7500) == 7500.0


def test_every_refusal_names_the_field_and_the_bound():
    """An admin told only 'invalid' will guess again."""
    for validator, bad in ((validate_threshold, 500),
                           (validate_premium_rate, -1),
                           (validate_premium_cap, -1)):
        with pytest.raises(AdminConfigError) as excinfo:
            validator(bad)
        message = str(excinfo.value)
        assert any(f in message for f in FIELDS), f"no field named in {message!r}"
        assert len(message) > 40, "the refusal explains nothing"


# --- the store ---------------------------------------------------------

def test_before_anyone_saves_the_value_is_the_documented_default(store):
    from config import SCORE_THRESHOLD

    assert store.get("score_threshold") == SCORE_THRESHOLD
    assert store.has_stored("score_threshold") is False
    assert store.all()["score_threshold"]["source"] == "default"


def test_reading_a_default_does_not_store_it(store):
    """`has_stored` must stay an honest answer to 'has anyone decided
    this yet'."""
    store.get("score_threshold")
    store.get("buyers_premium_rate")
    assert store.has_stored("score_threshold") is False


def test_saving_persists_and_marks_the_source(store, admin):
    store.set("score_threshold", 70, admin, reason=REASON)
    assert store.get("score_threshold") == 70
    assert store.has_stored("score_threshold") is True
    assert store.all()["score_threshold"]["source"] == "admin"


def test_a_bad_value_is_refused_and_nothing_is_written(store, admin):
    with pytest.raises(AdminConfigError):
        store.set("score_threshold", 500, admin, reason=REASON)
    assert store.has_stored("score_threshold") is False


def test_an_unknown_field_is_refused(store, admin):
    with pytest.raises(AdminConfigError, match="Unknown setting"):
        store.set("scoring_weight_value", 75, admin, reason=REASON)


def test_scoring_weights_are_not_editable_at_all(store):
    """Not 'refused with a nice message' — ABSENT. Weights are a model,
    not a setting; see the module docstring and HANDOVER_SOURCE 12.8."""
    for banned in ("w_value", "weights", "bonus", "enable_stale_aging",
                   "session_max_age", "openai_model", "http_timeout"):
        assert banned not in FIELDS


def test_no_credential_is_editable_here(store):
    for field in FIELDS:
        assert "key" not in field and "token" not in field
        assert "password" not in field and "secret" not in field


# --- the reason requirement -------------------------------------------

def test_the_threshold_requires_a_reason(store, admin):
    with pytest.raises(AdminConfigError, match="requires a written reason"):
        store.set("score_threshold", 70, admin)


def test_a_token_reason_is_not_enough(store, admin):
    for weak in ("x", "ok", "changed", "n/a"):
        with pytest.raises(AdminConfigError, match="requires a written reason"):
            store.set("score_threshold", 70, admin, reason=weak)


def test_the_refusal_explains_why_a_reason_is_needed(store, admin):
    with pytest.raises(AdminConfigError) as excinfo:
        store.set("score_threshold", 70, admin)
    message = str(excinfo.value)
    assert "provisional" in message
    assert "reconstruct" in message


def test_the_premium_terms_do_not_require_a_reason(store, admin):
    """They change for ordinary commercial reasons and have moved twice
    already. Demanding an essay each time trains people to type 'x'."""
    assert "buyers_premium_rate" not in REASON_REQUIRED
    store.set("buyers_premium_rate", 0.06, admin)
    assert store.get("buyers_premium_rate") == 0.06


# --- attribution -------------------------------------------------------

def test_a_change_must_be_attributable(store):
    with pytest.raises(AdminConfigError, match="attributable"):
        store.set("buyers_premium_rate", 0.06, None)


def test_the_audit_records_who_what_when_and_why(store, admin):
    entry = store.set("score_threshold", 70, admin, reason=REASON)
    assert entry["field"] == "score_threshold"
    assert entry["old_value"] == 58
    assert entry["new_value"] == 70
    assert entry["user_id"] == admin.id
    assert entry["username"] == "boss"
    assert entry["at"]
    assert entry["reason"] == REASON


def test_the_audit_survives_as_a_file(store, admin, tmp_path):
    store.set("score_threshold", 70, admin, reason=REASON)
    store.set("buyers_premium_rate", 0.06, admin)
    rows = json.loads((tmp_path / "config_audit.json").read_text())
    assert [r["field"] for r in rows] == ["score_threshold", "buyers_premium_rate"]


def test_history_is_newest_first_and_filterable(store, admin):
    store.set("score_threshold", 70, admin, reason=REASON)
    store.set("score_threshold", 65, admin, reason=REASON)
    store.set("buyers_premium_rate", 0.06, admin)

    all_rows = store.history()
    assert all_rows[0]["field"] == "buyers_premium_rate"

    threshold_rows = store.history(field="score_threshold")
    assert len(threshold_rows) == 2
    assert threshold_rows[0]["new_value"] == 65


def test_a_refused_change_leaves_no_audit_entry(store, admin):
    with pytest.raises(AdminConfigError):
        store.set("score_threshold", 500, admin, reason=REASON)
    assert store.history() == []


# --- the live values are actually used --------------------------------

def test_the_scan_threshold_follows_the_admin_config(store, admin, monkeypatch):
    import config

    admin_config.set_store(store)
    assert config.active_score_threshold() == 58
    store.set("score_threshold", 71, admin, reason=REASON)
    assert config.active_score_threshold() == 71


def test_the_premium_follows_the_admin_config(store, admin):
    import premium

    admin_config.set_store(store)
    store.set("buyers_premium_rate", 0.10, admin)
    store.set("buyers_premium_cap", 9000, admin)
    assert premium.configured_rate() == 0.10
    assert premium.configured_cap() == 9000.0
    # ...and it flows into the revenue figure written to Odoo.
    assert premium.buyers_premium(50000) == 5000.0
    assert premium.buyers_premium(500000) == 9000.0


def test_an_uncapped_premium_is_honoured(store, admin):
    import premium

    admin_config.set_store(store)
    store.set("buyers_premium_cap", None, admin)
    assert premium.configured_cap() is None
    assert premium.buyers_premium(500000) == 25000.0


def test_a_corrupt_config_refuses_rather_than_silently_defaulting(tmp_path):
    """Reverting the premium rate to a built-in value would change the
    revenue figure written to the CRM with nothing to show it."""
    (tmp_path / "admin_config.json").write_text("{ not json")
    with pytest.raises(AdminConfigError, match="Refusing to fall back"):
        AdminConfigStore(data_dir=str(tmp_path)).get("buyers_premium_rate")
