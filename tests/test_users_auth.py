"""
Accounts, sessions, and the properties that make attribution defensible.

The feature is not "there is a login page". It is "months later, the
record says who contacted this seller, and that record cannot have been
written by someone unaccountable". These tests pin the second thing.
"""
import json

import pytest

import auth
import users
from users import (ROLE_ADMIN, ROLE_MANAGER, ROLE_REP, UserError,
                   UserStore, at_least, normalise_role)


@pytest.fixture
def store(tmp_path):
    return UserStore(data_dir=str(tmp_path))


@pytest.fixture
def sessions(tmp_path):
    return auth.SessionStore(data_dir=str(tmp_path))


GOOD_PASSWORD = "correct-horse-battery"


# --- no plaintext, anywhere ------------------------------------------

def test_password_is_never_stored_in_plaintext(store, tmp_path):
    store.create("dana", GOOD_PASSWORD, role=ROLE_ADMIN)
    raw = (tmp_path / "users.json").read_text()
    assert GOOD_PASSWORD not in raw
    assert "password" in raw          # the hash record IS there
    record = json.loads(raw)[0]["password"]
    assert record["algorithm"] == "scrypt"
    assert set(record) == {"algorithm", "n", "r", "p", "dklen", "salt", "hash"}


def test_the_public_shape_has_no_password_field_at_all(store):
    """Absent, not redacted. A redacted field is one someone can
    accidentally un-redact."""
    user = store.create("dana", GOOD_PASSWORD, role=ROLE_ADMIN)
    assert "password" not in user.public()
    assert GOOD_PASSWORD not in json.dumps(user.public())


def test_the_same_password_hashes_differently_for_two_users(store):
    """Per-user salt: identical passwords must not produce identical
    hashes, or the file leaks which accounts share one."""
    a = store.create("ann", GOOD_PASSWORD)
    b = store.create("bob", GOOD_PASSWORD)
    assert a.password["salt"] != b.password["salt"]
    assert a.password["hash"] != b.password["hash"]


def test_short_passwords_are_refused(store):
    with pytest.raises(UserError, match="12 characters"):
        store.create("dana", "short")


# --- authentication ---------------------------------------------------

def test_correct_password_authenticates(store):
    store.create("dana", GOOD_PASSWORD)
    assert store.authenticate("dana", GOOD_PASSWORD).username == "dana"


def test_wrong_password_does_not(store):
    store.create("dana", GOOD_PASSWORD)
    assert store.authenticate("dana", "wrong-password-here") is None


def test_unknown_user_returns_none_not_an_error(store):
    """Same outcome as a wrong password. Distinguishing them tells an
    attacker which usernames exist."""
    assert store.authenticate("nobody", GOOD_PASSWORD) is None


def test_a_deactivated_user_cannot_authenticate(store):
    user = store.create("dana", GOOD_PASSWORD, role=ROLE_ADMIN)
    store.create("admin2", GOOD_PASSWORD, role=ROLE_ADMIN)
    store.set_active(user.id, False)
    assert store.authenticate("dana", GOOD_PASSWORD) is None


def test_username_is_case_insensitive_on_lookup(store):
    store.create("dana", GOOD_PASSWORD)
    assert store.authenticate("DANA", GOOD_PASSWORD) is not None


# --- sessions ---------------------------------------------------------

def test_a_session_token_is_opaque_and_high_entropy(sessions):
    token = sessions.create("user-1")
    assert len(token) >= 40
    assert "user-1" not in token, "the cookie must carry no data, only a handle"


def test_a_session_resolves_to_its_user(sessions):
    token = sessions.create("user-1")
    assert sessions.resolve(token) == "user-1"


def test_an_unknown_token_resolves_to_nothing(sessions):
    sessions.create("user-1")
    assert sessions.resolve("not-a-real-token") is None
    assert sessions.resolve(None) is None
    assert sessions.resolve("") is None


def test_logout_revokes_immediately(sessions):
    token = sessions.create("user-1")
    sessions.destroy(token)
    assert sessions.resolve(token) is None


def test_deactivating_a_user_revokes_every_session_they_hold(sessions):
    """THE reason sessions are server-side rather than signed cookies.
    A signed cookie stays valid wherever it is until it expires, so
    removing a user would leave them working the lead list for hours."""
    a, b = sessions.create("user-1"), sessions.create("user-1")
    other = sessions.create("user-2")
    assert sessions.destroy_for_user("user-1") == 2
    assert sessions.resolve(a) is None
    assert sessions.resolve(b) is None
    assert sessions.resolve(other) == "user-2", "other users are unaffected"


def test_an_expired_session_is_not_accepted(sessions, monkeypatch):
    from datetime import timedelta
    token = sessions.create("user-1")
    monkeypatch.setattr(auth, "SESSION_IDLE_TIMEOUT", timedelta(seconds=-1))
    assert sessions.resolve(token) is None


def test_an_aged_out_session_is_not_accepted(sessions, monkeypatch):
    from datetime import timedelta
    token = sessions.create("user-1")
    monkeypatch.setattr(auth, "SESSION_MAX_AGE", timedelta(seconds=-1))
    assert sessions.resolve(token) is None


def test_a_corrupt_session_file_logs_everyone_out_rather_than_crashing(tmp_path):
    path = tmp_path / "sessions.json"
    path.write_text("{ not json")
    store = auth.SessionStore(data_dir=str(tmp_path))
    assert store.resolve("anything") is None


# --- the attribution trail must not be orphaned -----------------------

def test_removing_a_user_deactivates_rather_than_deletes(store):
    """Every contact record references a user id. Deleting the account
    would turn a year-old attribution trail into unresolvable ids."""
    store.create("boss", GOOD_PASSWORD, role=ROLE_ADMIN)
    user = store.create("dana", GOOD_PASSWORD)
    store.set_active(user.id, False)
    still_there = store.get(user.id)
    assert still_there is not None
    assert still_there.active is False
    assert still_there.username == "dana"


def test_the_last_active_admin_cannot_be_deactivated(store):
    admin = store.create("boss", GOOD_PASSWORD, role=ROLE_ADMIN)
    store.create("dana", GOOD_PASSWORD, role=ROLE_REP)
    with pytest.raises(UserError, match="last active admin"):
        store.set_active(admin.id, False)


def test_the_last_active_admin_cannot_be_demoted(store):
    admin = store.create("boss", GOOD_PASSWORD, role=ROLE_ADMIN)
    with pytest.raises(UserError, match="last active admin"):
        store.set_role(admin.id, ROLE_REP)


def test_a_second_admin_makes_the_first_removable(store):
    first = store.create("boss", GOOD_PASSWORD, role=ROLE_ADMIN)
    store.create("deputy", GOOD_PASSWORD, role=ROLE_ADMIN)
    store.set_active(first.id, False)
    assert store.get(first.id).active is False


# --- telegram binding -------------------------------------------------

def test_a_telegram_id_binds_to_one_account(store):
    user = store.create("dana", GOOD_PASSWORD)
    store.set_telegram_id(user.id, 123456789)
    assert store.by_telegram_id(123456789).username == "dana"


def test_a_telegram_id_cannot_be_shared(store):
    """A shared identity makes every attribution through it ambiguous,
    which is the exact thing this feature exists to prevent."""
    a = store.create("ann", GOOD_PASSWORD)
    b = store.create("bob", GOOD_PASSWORD)
    store.set_telegram_id(a.id, 111)
    with pytest.raises(UserError, match="already bound"):
        store.set_telegram_id(b.id, 111)


def test_an_unbound_telegram_id_resolves_to_nobody(store):
    store.create("dana", GOOD_PASSWORD)
    assert store.by_telegram_id(999) is None
    assert store.by_telegram_id(None) is None


def test_a_non_numeric_telegram_id_is_refused_with_instructions(store):
    user = store.create("dana", GOOD_PASSWORD)
    with pytest.raises(UserError, match="getUpdates"):
        store.set_telegram_id(user.id, "@dana_h")


# --- corrupt user file ------------------------------------------------

def test_a_corrupt_user_file_refuses_rather_than_looking_empty(tmp_path):
    """An unreadable user file must not be mistaken for a fresh install:
    that would let the bootstrap path mint a brand-new admin."""
    (tmp_path / "users.json").write_text("{ not json")
    store = UserStore(data_dir=str(tmp_path))
    with pytest.raises(UserError, match="Refusing to continue"):
        store.all()
