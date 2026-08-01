"""
The account request flow: the only unauthenticated write in the system.

Every rule the client stated is a section here. The recurring theme is
that a pending request is a queue row and nothing else — there is no
partial account, no degraded session, and no path from "submitted" to
"has access" that does not pass through an admin.
"""
from datetime import datetime, timedelta

import pytest

import account_requests
from account_requests import (APPROVED, AccountRequestStore, DENIED, PENDING,
                              REDEEMED, RateLimiter, RequestError)
from users import ROLE_ADMIN, ROLE_MANAGER, ROLE_REP, UserStore

PASSWORD = "correct-horse-battery"


@pytest.fixture
def store(tmp_path):
    return AccountRequestStore(data_dir=str(tmp_path))


@pytest.fixture
def users(tmp_path):
    return UserStore(data_dir=str(tmp_path))


@pytest.fixture
def admin(users):
    return users.create("boss", PASSWORD, role=ROLE_ADMIN)


def submit(store, email="dana@example.com"):
    return store.submit("Dana H", email, "New sales rep starting Monday.")


# --- a pending request grants nothing ---------------------------------

def test_submitting_creates_no_account(store, users):
    submit(store)
    assert users.count() == 0


def test_submitting_creates_no_session(store, tmp_path):
    import auth

    submit(store)
    sessions = auth.SessionStore(data_dir=str(tmp_path))
    assert sessions._read() == []


def test_the_requester_cannot_choose_a_role(store):
    """Not 'the role is ignored' — there is no parameter to supply. You
    cannot tamper with something that does not exist."""
    import inspect

    signature = inspect.signature(store.submit)
    assert "role" not in signature.parameters


def test_a_pending_request_exposes_no_credential_material(store):
    entry = submit(store)
    assert "setup_token_hash" not in entry
    assert entry["state"] == PENDING
    assert entry["assigned_role"] is None


# --- validation --------------------------------------------------------

@pytest.mark.parametrize("name,email,reason,fragment", [
    ("", "a@b.co", "reason", "name is required"),
    ("Dana", "not-an-email", "reason", "email address"),
    ("Dana", "a@b.co", "", "why you need access"),
    ("Dana", "a@b.co", "x" * 501, "under 500"),
    ("x" * 101, "a@b.co", "reason", "name is required"),
])
def test_bad_input_is_refused(store, name, email, reason, fragment):
    with pytest.raises(RequestError, match=fragment):
        store.submit(name, email, reason)


def test_email_is_normalised(store):
    entry = store.submit("Dana", "  DANA@Example.COM ", "reason")
    assert entry["email"] == "dana@example.com"


def test_a_duplicate_pending_request_is_refused(store):
    submit(store)
    with pytest.raises(RequestError, match="already waiting"):
        submit(store)


def test_the_same_email_in_different_case_is_still_a_duplicate(store):
    submit(store, "dana@example.com")
    with pytest.raises(RequestError, match="already waiting"):
        submit(store, "DANA@EXAMPLE.COM")


# --- approval ----------------------------------------------------------

def test_approval_assigns_the_role_and_mints_a_token(store, admin):
    entry = submit(store)
    result = store.approve(entry["id"], ROLE_MANAGER, admin)
    assert result["request"]["state"] == APPROVED
    assert result["request"]["assigned_role"] == ROLE_MANAGER
    assert len(result["setup_token"]) >= 40


def test_the_token_is_never_stored_in_the_clear(store, admin, tmp_path):
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    raw = (tmp_path / "account_requests.json").read_text()
    assert token not in raw, "the plaintext setup token was written to disk"


def test_the_token_is_never_returned_again(store, admin):
    """Shown once. A token that could be re-read from storage would be a
    password an admin can look up."""
    entry = submit(store)
    store.approve(entry["id"], ROLE_REP, admin)
    fetched = store.get(entry["id"])
    assert "setup_token" not in fetched
    assert "setup_token_hash" not in fetched
    assert fetched["has_live_token"] is True


def test_approval_is_attributable(store, admin):
    entry = submit(store)
    result = store.approve(entry["id"], ROLE_REP, admin)
    assert result["request"]["decided_by"] == admin.id
    assert result["request"]["decided_by_username"] == "boss"
    assert result["request"]["decided_at"]


def test_approving_twice_is_refused_and_names_who_decided(store, admin):
    entry = submit(store)
    store.approve(entry["id"], ROLE_REP, admin)
    with pytest.raises(RequestError) as excinfo:
        store.approve(entry["id"], ROLE_ADMIN, admin)
    assert "already approved" in str(excinfo.value)
    assert "boss" in str(excinfo.value)


def test_an_unattributable_approval_is_refused(store):
    entry = submit(store)
    with pytest.raises(RequestError, match="attributable"):
        store.approve(entry["id"], ROLE_REP, None)


def test_an_unknown_role_is_refused(store, admin):
    entry = submit(store)
    with pytest.raises(RequestError, match="Role must be"):
        store.approve(entry["id"], "superuser", admin)


# --- denial ------------------------------------------------------------

def test_denial_is_recorded_not_dropped(store, admin):
    entry = submit(store)
    result = store.deny(entry["id"], admin, "Not a member of staff.")
    assert result["state"] == DENIED
    assert result["decided_by_username"] == "boss"
    assert result["denial_reason"] == "Not a member of staff."
    assert store.get(entry["id"]) is not None, "the row was deleted"


def test_a_denied_email_cannot_immediately_re_request(store, admin):
    entry = submit(store)
    store.deny(entry["id"], admin)
    with pytest.raises(RequestError, match="not approved"):
        submit(store)


def test_a_denied_email_can_re_request_after_the_cooldown(store, admin, monkeypatch):
    entry = submit(store)
    store.deny(entry["id"], admin)
    monkeypatch.setattr(account_requests, "DENIAL_COOLDOWN", timedelta(seconds=-1))
    assert submit(store)["state"] == PENDING


def test_denying_an_approved_request_is_refused(store, admin):
    entry = submit(store)
    store.approve(entry["id"], ROLE_REP, admin)
    with pytest.raises(RequestError, match="already approved"):
        store.deny(entry["id"], admin)


# --- redemption: single use, expiring ---------------------------------

def test_redeeming_creates_the_account_with_the_assigned_role(store, users, admin):
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_MANAGER, admin)["setup_token"]
    result = store.redeem(token, "dana", PASSWORD, users)
    assert result["user"]["role"] == ROLE_MANAGER
    assert users.authenticate("dana", PASSWORD) is not None


def test_the_requester_sets_their_own_password(store, users, admin):
    """The admin never learns it. That is the whole reason for a token
    rather than an admin-set initial password: an admin who knows a rep's
    credential makes every attribution to that rep arguable."""
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    store.redeem(token, "dana", PASSWORD, users)
    stored = users.by_username("dana")
    assert stored.password["algorithm"] == "scrypt"
    assert PASSWORD not in str(stored.to_dict())


def test_a_token_is_single_use(store, users, admin):
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    store.redeem(token, "dana", PASSWORD, users)
    with pytest.raises(RequestError, match="already been used"):
        store.redeem(token, "dana2", PASSWORD, users)
    assert users.by_username("dana2") is None


def test_a_replayed_token_is_identified_not_just_rejected(store, users, admin):
    """A used link and a made-up one must produce DIFFERENT messages.
    "Already used — if that was not you, tell an admin" is the only
    signal anyone gets that a setup link leaked."""
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    store.redeem(token, "dana", PASSWORD, users)

    with pytest.raises(RequestError) as replay:
        store.redeem(token, "dana2", PASSWORD, users)
    assert "already been used" in str(replay.value)
    assert "tell an admin" in str(replay.value)

    with pytest.raises(RequestError) as invented:
        store.redeem("never-issued-token", "dana3", PASSWORD, users)
    assert "not valid" in str(invented.value)

    row = next(r for r in store._read() if r["id"] == entry["id"])
    assert row["state"] == REDEEMED
    # Redemption is gated on state, not on erasing the hash.
    assert store.get(entry["id"])["has_live_token"] is False


def test_an_expired_token_is_refused(store, users, admin, monkeypatch):
    monkeypatch.setattr(account_requests, "SETUP_TOKEN_TTL", timedelta(seconds=-1))
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    with pytest.raises(RequestError, match="expired"):
        store.redeem(token, "dana", PASSWORD, users)
    assert users.count() == 1, "only the admin exists"


def test_an_invalid_token_is_refused(store, users):
    with pytest.raises(RequestError, match="not valid"):
        store.redeem("not-a-real-token", "dana", PASSWORD, users)


def test_a_weak_password_does_not_burn_the_token(store, users, admin):
    """A typo must not cost someone their setup link and require an admin
    to reissue."""
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    with pytest.raises(RequestError, match="12 characters"):
        store.redeem(token, "dana", "short", users)
    # Still usable.
    assert store.redeem(token, "dana", PASSWORD, users)["user"]["username"] == "dana"


def test_peek_does_not_consume(store, users, admin):
    entry = submit(store)
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    assert store.peek_token(token)["name"] == "Dana H"
    assert store.peek_token(token)["name"] == "Dana H"
    assert store.redeem(token, "dana", PASSWORD, users)


# --- reissue -----------------------------------------------------------

def test_reissue_invalidates_the_old_token(store, users, admin):
    entry = submit(store)
    old = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]
    new = store.reissue(entry["id"], admin)["setup_token"]
    assert new != old
    with pytest.raises(RequestError, match="not valid"):
        store.redeem(old, "dana", PASSWORD, users)
    assert store.redeem(new, "dana", PASSWORD, users)


def test_reissue_only_applies_to_approved_requests(store, admin):
    entry = submit(store)
    with pytest.raises(RequestError, match="Only an approved request"):
        store.reissue(entry["id"], admin)


# --- rate limiting -----------------------------------------------------

def test_per_ip_requests_are_capped(tmp_path):
    limiter = RateLimiter(data_dir=str(tmp_path), per_ip=2)
    limiter.check_and_record("1.2.3.4")
    limiter.check_and_record("1.2.3.4")
    with pytest.raises(RequestError, match="Too many requests"):
        limiter.check_and_record("1.2.3.4")


def test_a_different_ip_is_unaffected(tmp_path):
    limiter = RateLimiter(data_dir=str(tmp_path), per_ip=1)
    limiter.check_and_record("1.2.3.4")
    limiter.check_and_record("5.6.7.8")


def test_a_global_cap_stops_a_distributed_flood(tmp_path):
    """Per-IP limiting alone is trivially bypassed by changing address."""
    limiter = RateLimiter(data_dir=str(tmp_path), per_ip=100, global_limit=3)
    for i in range(3):
        limiter.check_and_record(f"10.0.0.{i}")
    with pytest.raises(RequestError, match="temporarily unavailable"):
        limiter.check_and_record("10.0.0.99")


def test_the_budget_survives_a_restart(tmp_path):
    """Otherwise restarting the process hands an attacker a fresh
    allowance."""
    RateLimiter(data_dir=str(tmp_path), per_ip=1).check_and_record("1.2.3.4")
    fresh = RateLimiter(data_dir=str(tmp_path), per_ip=1)
    with pytest.raises(RequestError):
        fresh.check_and_record("1.2.3.4")


def test_old_attempts_fall_out_of_the_window(tmp_path):
    limiter = RateLimiter(data_dir=str(tmp_path), per_ip=1,
                          per_ip_window=timedelta(seconds=-1))
    limiter.check_and_record("1.2.3.4")
    limiter.check_and_record("1.2.3.4")   # the first has aged out


# --- storage integrity -------------------------------------------------

def test_a_corrupt_queue_refuses_rather_than_looking_empty(tmp_path):
    """An unreadable queue must not read as 'no pending requests' —
    pending people would silently vanish."""
    (tmp_path / "account_requests.json").write_text("{ not json")
    with pytest.raises(RequestError, match="Refusing to continue"):
        AccountRequestStore(data_dir=str(tmp_path)).all()
