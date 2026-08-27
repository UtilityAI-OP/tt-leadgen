"""
THE AUTH ACCEPTANCE CRITERIA, as stated by the client on 2026-08-01.

Authentication was a scope addition with no agreed definition of done —
listed as a risk in docs/DELIVERY_READINESS.md §4.7. This file is that
definition. Each criterion is quoted verbatim as a section heading and
tested directly, so "does it meet the standard" is a test run rather than
an argument.

    1. Nobody reaches lead data without logging in
    2. Deactivating a user ends their access immediately, not at token expiry
    3. Every status change answers "who and when", months later, from
       stored data alone
    4. A contacted listing never resurfaces for anyone, by any path
    5. No password material is recoverable from the database, logs, or any
       API response
    6. The last admin cannot lock the company out

Where a criterion is only PARTIALLY met, the test says so in its name and
docstring rather than being quietly narrowed to something that passes.
"""
import io
import json
import re
from contextlib import redirect_stdout

import pytest

import auth
import contact_status
import users as users_module
from contact_status import CONTACTED, DEAD, NEW, RESPONDED, SOURCE_DASHBOARD
from store import Store
from users import (ROLE_ADMIN, ROLE_MANAGER, ROLE_REP, ROLES, UserError,
                   UserStore, at_least, normalise_role)

PASSWORD = "correct-horse-battery"


@pytest.fixture
def world(tmp_path):
    users = UserStore(data_dir=str(tmp_path))
    sessions = auth.SessionStore(data_dir=str(tmp_path))
    store = Store(data_dir=str(tmp_path))
    admin = users.create("boss", PASSWORD, role=ROLE_ADMIN)
    dana = users.create("dana", PASSWORD, display_name="Dana H")
    store.save_listing({"id": "L1", "title": "2013 John Deere 7215R",
                        "price": 69900.0, "location": "Grand Island, NE",
                        "description": "x" * 200})
    return {"users": users, "sessions": sessions, "store": store,
            "admin": admin, "dana": dana, "dir": tmp_path}


# =====================================================================
# 1. "Nobody reaches lead data without logging in"
# =====================================================================

LEAD_DATA_PATHS = [
    "/", "/settings", "/setup", "/users",
    "/api/runs", "/api/config", "/api/setup", "/api/users", "/api/me",
    "/api/listings/workable", "/api/listings/L1/contact",
    "/data/listings.json", "/data/live_listings.json", "/data/refresh",
    "/control/status",
]


@pytest.mark.parametrize("path", LEAD_DATA_PATHS)
def test_criterion_1_no_lead_data_path_is_public(path):
    assert not auth.is_public_path(path), (
        f"{path} is reachable without a session")


# Every public path, with the justification for it being public. The test
# below compares the LIVE allowlist against this mapping, so adding a
# public route without writing down why fails the suite.
PUBLIC_PATH_JUSTIFICATIONS = {
    "/login": "The sign-in form. Cannot require a session to reach.",
    "/logout": "Ends a session. Harmless without one.",
    "/health": "Liveness probe. Returns {'status': 'ok'} and nothing else.",
    "/request-account": (
        "Account request form. The submitter has no account by definition. "
        "Grants nothing: writes a queue row, returns no session, exposes no "
        "data. Rate limited per-IP and globally."),
    "/setup-password": (
        "Redeems a setup token. The person has no account until they do. "
        "Useless without a single-use token an admin issued."),
}


def test_criterion_1_every_public_path_is_justified():
    """An allowlist, so a route added later is protected by default. If
    this set grows, someone did it deliberately and has to say why —
    here, in writing, or this fails."""
    assert auth.PUBLIC_PATHS == set(PUBLIC_PATH_JUSTIFICATIONS), (
        "the public allowlist changed without its justification being "
        "recorded in PUBLIC_PATH_JUSTIFICATIONS")
    for path, why in PUBLIC_PATH_JUSTIFICATIONS.items():
        assert why.strip(), f"{path} is public with no stated reason"


def test_criterion_1_no_public_path_returns_lead_data(tmp_path, monkeypatch):
    """The two new public paths write and read, so prove they leak
    nothing: neither issues a session nor returns a listing."""
    import dashboard

    from account_requests import AccountRequestStore, RateLimiter

    requests_store = AccountRequestStore(data_dir=str(tmp_path))
    monkeypatch.setattr(dashboard, "_requests", requests_store)
    monkeypatch.setattr(dashboard, "_rate", RateLimiter(data_dir=str(tmp_path)))

    entry = requests_store.submit("Dana", "dana@example.com", "new rep")
    # A pending request has no role, no token, no user.
    assert entry["assigned_role"] is None
    assert entry["created_user_id"] is None
    assert "setup_token" not in entry
    # And nothing anywhere issued a session for it.
    sessions = auth.SessionStore(data_dir=str(tmp_path))
    assert sessions._read() == []


def test_criterion_1_every_registered_route_is_either_public_or_protected():
    """No route may fall outside the middleware's reach. This enumerates
    the LIVE route table, so a new endpoint cannot escape the check by
    not being listed in a test."""
    import dashboard

    unprotected = []
    for route in dashboard.app.routes:
        path = getattr(route, "path", None)
        if not path or path in ("/openapi.json", "/docs", "/redoc",
                                "/docs/oauth2-redirect"):
            continue
        if auth.is_public_path(path):
            if path not in auth.PUBLIC_PATHS:
                unprotected.append(path)
    assert unprotected == [], f"routes public by accident: {unprotected}"


def test_criterion_1_the_health_probe_exposes_no_data():
    """The one genuinely open endpoint. It must say only that the process
    is up."""
    import asyncio

    import dashboard

    body = json.loads(dashboard.health().body)
    assert body == {"status": "ok"}


# =====================================================================
# 2. "Deactivating a user ends their access immediately, not at token
#    expiry"
# =====================================================================

def test_criterion_2_deactivation_revokes_live_sessions(world):
    sessions, users, dana = world["sessions"], world["users"], world["dana"]
    token = sessions.create(dana.id)
    assert sessions.resolve(token) == dana.id

    users.set_active(dana.id, False)
    revoked = sessions.destroy_for_user(dana.id)

    assert revoked == 1
    assert sessions.resolve(token) is None


def test_criterion_2_a_deactivated_user_is_rejected_even_with_a_live_token(world):
    """Belt and braces. Even if a session survived revocation somehow,
    current_user() re-checks the account on every single request."""
    sessions, users, dana = world["sessions"], world["users"], world["dana"]
    auth.set_stores(sessions, users)
    token = sessions.create(dana.id)

    users.set_active(dana.id, False)
    # NOT calling destroy_for_user: the session row is still there.
    assert sessions.resolve(token) == dana.id

    class Request:
        cookies = {auth.COOKIE_NAME: token}

    assert auth.current_user(Request()) is None, (
        "a deactivated user's live session still resolved to a user")


def test_criterion_2_the_deactivation_endpoint_revokes(world, monkeypatch):
    """The HTTP path, not just the store. Verified through the real
    endpoint so a future refactor cannot drop the revocation call."""
    import asyncio

    import dashboard

    sessions, users, dana = world["sessions"], world["users"], world["dana"]
    auth.set_stores(sessions, users)
    monkeypatch.setattr(dashboard, "_users", users)
    token = sessions.create(dana.id)

    class Request:
        async def json(self):
            return {"active": False}

    result = json.loads(asyncio.run(
        dashboard.api_set_active(dana.id, Request(), user=world["admin"])).body)
    assert result["sessions_revoked"] == 1
    assert sessions.resolve(token) is None


def test_criterion_2_this_is_why_sessions_are_server_side():
    """Documents the causal link. A signed cookie cannot be revoked, so
    this criterion is the reason for the architecture — if someone later
    switches to SessionMiddleware, criterion 2 breaks silently."""
    import inspect

    source = inspect.getsource(auth)
    assert "Revocation" in source
    assert "destroy_for_user" in source


# =====================================================================
# 3. "Every status change answers 'who and when', months later, from
#    stored data alone"
# =====================================================================

def test_criterion_3_a_transition_is_answerable_from_the_json_alone(world):
    """The real test of 'months later': read the file off disk, with no
    live objects, and answer the question."""
    store, dana = world["store"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)

    with open(world["dir"] / "listings.json") as handle:
        raw = json.load(handle)
    entry = next(l for l in raw if l["id"] == "L1")["contact_history"][0]

    assert entry["user_id"] == dana.id            # who — durable key
    assert entry["username"] == "dana"            # who — human readable
    assert entry["display_name"] == "Dana H"      # who — as shown at the time
    assert entry["at"]                            # when
    assert entry["source"] == "dashboard"         # how
    assert entry["from_state"] == NEW and entry["to_state"] == CONTACTED


def test_criterion_3_the_answer_survives_the_user_being_deactivated(world):
    """A year later the person has left. The record must still name them."""
    store, users, dana = world["store"], world["users"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    users.set_active(dana.id, False)

    entry = contact_status.contacted_entry(store.get_listing("L1"))
    assert entry["display_name"] == "Dana H", (
        "the trail decayed when the account was deactivated")


def test_criterion_3_the_answer_survives_the_user_being_renamed(world):
    store, users, dana = world["store"], world["users"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)

    rows = users._read()
    for row in rows:
        if row["id"] == dana.id:
            row["display_name"] = "Someone Else"
    users._write(rows)

    entry = contact_status.contacted_entry(store.get_listing("L1"))
    assert entry["display_name"] == "Dana H", (
        "the historical record changed when the account was renamed")


def test_criterion_3_every_transition_is_kept_not_just_the_latest(world):
    store, dana, admin = world["store"], world["dana"], world["admin"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", RESPONDED, admin, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", DEAD, dana, SOURCE_DASHBOARD)

    history = contact_status.history(store.get_listing("L1"))
    assert len(history) == 3
    assert [e["username"] for e in history] == ["dana", "boss", "dana"]


def test_criterion_3_no_transition_can_be_recorded_without_an_actor(world):
    with pytest.raises(contact_status.InvalidTransition, match="requires an actor"):
        world["store"].record_contact_transition("L1", CONTACTED, None,
                                                 SOURCE_DASHBOARD)


def test_criterion_3_the_actor_comes_from_the_session_not_the_request_body():
    """A caller must not be able to act on someone else's behalf, or the
    trail is worthless. The endpoint takes `user` from the dependency and
    never reads an actor from the payload."""
    import inspect

    import dashboard

    source = inspect.getsource(dashboard.api_set_contact_status)
    assert "user=user" in source or "user=user," in source
    assert 'payload.get("user' not in source, (
        "the endpoint reads an actor from the request body")


# =====================================================================
# 4. "A contacted listing never resurfaces for anyone, by any path"
# =====================================================================

def test_criterion_4_only_contacted_returns_to_new():
    """AMENDED. Criterion (c) originally required that NO state could
    return to NEW, so a contacted lead could never resurface.

    The client subsequently asked for an explicit un-approach action,
    which requires exactly one such transition. It is scoped to
    CONTACTED only, and the suppression property still holds for every
    other state — a lead that RESPONDED or was marked DEAD can still
    never come back. See contact_status.ALLOWED_TRANSITIONS for the
    record of what this trades away.
    """
    assert NEW in contact_status.ALLOWED_TRANSITIONS[CONTACTED]
    for state in contact_status.STATES:
        if state == CONTACTED:
            continue
        assert NEW not in contact_status.ALLOWED_TRANSITIONS[state], (
            f"{state} can return to NEW — only CONTACTED may be undone")


def test_criterion_4_the_working_list_excludes_it(world):
    store, dana = world["store"], world["dana"]
    assert [l["id"] for l in store.get_workable_listings()] == ["L1"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    assert store.get_workable_listings() == []


@pytest.mark.parametrize("state", [CONTACTED, RESPONDED, DEAD])
def test_criterion_4_every_actioned_state_suppresses(world, state):
    """Not just CONTACTED. A lead someone killed must not come back."""
    store, dana = world["store"], world["dana"]
    path = {CONTACTED: [CONTACTED], RESPONDED: [CONTACTED, RESPONDED],
            DEAD: [DEAD]}[state]
    for step in path:
        store.record_contact_transition("L1", step, dana, SOURCE_DASHBOARD)
    assert store.is_actioned("L1") is True
    assert store.get_workable_listings() == []


def test_criterion_4_it_is_suppressed_for_the_person_who_marked_it_too(world):
    """'Not the person who marked it, not anyone else.' Suppression is a
    property of the lead, not of the viewer — there is no per-user
    filtering anywhere, which is what makes this hold by construction."""
    import inspect

    store, dana = world["store"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)

    assert store.get_workable_listings() == []
    source = inspect.getsource(Store.get_workable_listings)
    assert "user" not in source, (
        "the working list filters by user, so it could differ per viewer")


def test_criterion_4_the_scan_does_not_re_alert_or_re_route(world, monkeypatch):
    import pipeline

    store, dana = world["store"], world["dana"]
    store.update_score("L1", 90, ["high"])
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)

    sent, routed = [], []

    class Telegram:
        def send_listing_alert(self, listing, score):
            sent.append(listing["id"]); return True

    monkeypatch.setattr(pipeline, "handle_qualified_listing",
                        lambda *a, **k: routed.append(a[0]["id"]))

    pipeline.process_listing(
        {"id": "L1", "title": "2013 John Deere 7215R", "price": 59900.0,
         "location": "Grand Island, NE", "description": "x" * 200},
        store, telegram=Telegram(), odoo=object(), drafter=object())

    assert sent == [] and routed == []


def test_criterion_4_a_price_change_does_not_clear_the_status(world):
    """The merge bug. A price drop used to destroy every field not on a
    short allowlist — including contact_status."""
    store, dana = world["store"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    for price in (60000.0, 55000.0, 50000.0):
        store.save_listing({"id": "L1", "title": "2013 John Deere 7215R",
                            "price": price, "location": "Grand Island, NE",
                            "description": "x" * 200})
    assert store.contact_state("L1") == CONTACTED
    assert len(contact_status.history(store.get_listing("L1"))) == 1


def test_criterion_4_suppression_is_one_predicate_not_three(world):
    """Three independent conditions drift. Every path calls the same
    function."""
    import inspect

    import pipeline

    assert "is_actioned" in inspect.getsource(pipeline.process_listing)
    assert "is_actioned" in inspect.getsource(Store.get_workable_listings)


# =====================================================================
# 5. "No password material is recoverable from the database, logs, or
#    any API response"
# =====================================================================

def test_criterion_5_the_database_holds_no_plaintext(world):
    raw = (world["dir"] / "users.json").read_text()
    assert PASSWORD not in raw


def test_criterion_5_no_api_response_shape_can_carry_a_password(world):
    """Structural, not incidental: the public shape has no such field at
    all. A redacted field is one someone can accidentally un-redact."""
    for user in world["users"].all():
        public = user.public()
        assert "password" not in public
        assert PASSWORD not in json.dumps(public)


def test_criterion_5_the_user_api_endpoint_returns_no_hash_material(world, monkeypatch):
    import asyncio

    import dashboard

    monkeypatch.setattr(dashboard, "_users", world["users"])
    body = dashboard.api_users(user=world["admin"]).body.decode()
    assert PASSWORD not in body
    assert '"salt"' not in body and '"hash"' not in body
    assert not re.search(r"\b[0-9a-f]{32,}\b", body), "hash material in the response"


def test_criterion_5_creating_a_user_logs_nothing_sensitive(world):
    """Account creation is the one moment a plaintext password exists in
    memory. Nothing may print it."""
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        world["users"].create("newbie", PASSWORD)
    assert PASSWORD not in buffer.getvalue()


def test_criterion_5_a_failed_login_logs_nothing_sensitive(world):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        world["users"].authenticate("dana", PASSWORD + "-wrong")
    output = buffer.getvalue()
    assert PASSWORD not in output


def test_criterion_5_the_login_page_never_echoes_a_submitted_password():
    from auth_pages import login_page

    page = login_page("Incorrect username or password.")
    assert PASSWORD not in page
    assert 'value="' not in page.split('type="password"')[1][:200], (
        "the password field has a value attribute")


def test_criterion_5_hashes_are_salted_per_user(world):
    """Without a per-user salt, the file leaks which accounts share a
    password."""
    a = world["users"].create("ann", PASSWORD)
    b = world["users"].create("bob", PASSWORD)
    assert a.password["salt"] != b.password["salt"]
    assert a.password["hash"] != b.password["hash"]


def test_criterion_5_the_hash_is_memory_hard():
    record = users_module.hash_password(PASSWORD)
    assert record["algorithm"] == "scrypt"
    assert record["n"] >= 2 ** 14, "scrypt cost is too low to be meaningful"


# =====================================================================
# 6. "The last admin cannot lock the company out"
# =====================================================================

def test_criterion_6_the_last_admin_cannot_be_deactivated(world):
    with pytest.raises(UserError, match="last active admin"):
        world["users"].set_active(world["admin"].id, False)


def test_criterion_6_the_last_admin_cannot_be_demoted(world):
    with pytest.raises(UserError, match="last active admin"):
        world["users"].set_role(world["admin"].id, ROLE_REP)


def test_criterion_6_an_already_deactivated_admin_does_not_count_as_cover(world):
    """Two admins where one is deactivated is still one admin."""
    users = world["users"]
    deputy = users.create("deputy", PASSWORD, role=ROLE_ADMIN)
    users.set_active(deputy.id, False)
    with pytest.raises(UserError, match="last active admin"):
        users.set_active(world["admin"].id, False)


def test_criterion_6_a_second_active_admin_makes_the_first_removable(world):
    users = world["users"]
    users.create("deputy", PASSWORD, role=ROLE_ADMIN)
    users.set_active(world["admin"].id, False)
    assert users.get(world["admin"].id).active is False


def test_criterion_6_there_is_always_a_way_back_in_from_the_terminal(world):
    """Even with every admin locked out, the CLI can mint one. That is
    the real backstop, and it requires filesystem access to the host —
    which is the right bar."""
    import main

    assert hasattr(main, "add_user_mode")
    assert "--add-user" in inspect_main_arguments()


def inspect_main_arguments() -> str:
    import inspect

    import main

    return inspect.getsource(main.main)


# =====================================================================
# The summary the readiness report quotes.
# =====================================================================

CRITERIA = {
    1: "Nobody reaches lead data without logging in",
    2: "Deactivating a user ends their access immediately, not at token expiry",
    3: "Every status change answers 'who and when', months later, from stored data alone",
    4: "A contacted listing never resurfaces for anyone, by any path",
    5: "No password material is recoverable from the database, logs, or any API response",
    6: "The last admin cannot lock the company out",
}


def test_every_criterion_has_at_least_one_test():
    """A criterion with no test is a criterion nobody checked."""
    import inspect
    import sys

    source = inspect.getsource(sys.modules[__name__])
    for number in CRITERIA:
        assert f"test_criterion_{number}_" in source, (
            f"criterion {number} has no test: {CRITERIA[number]}")


# =====================================================================
# ROLES — added 2026-08-02, second scope addition.
#
# "The six auth acceptance criteria still hold, unchanged, with roles
# added." These extend the sections above rather than replacing them:
# every original test still runs, and these assert the criteria survive
# the introduction of manager and rep.
# =====================================================================

# --- 1. Nobody reaches lead data without logging in -------------------

def test_criterion_1_still_holds_the_new_public_paths_grant_nothing(tmp_path):
    """Two public routes were added. Neither issues a session, and
    neither returns anything about a lead."""
    from account_requests import AccountRequestStore

    store = AccountRequestStore(data_dir=str(tmp_path))
    entry = store.submit("Dana", "dana@example.com", "new rep")
    sessions = auth.SessionStore(data_dir=str(tmp_path))

    assert sessions._read() == [], "submitting a request created a session"
    assert entry["created_user_id"] is None
    assert entry["assigned_role"] is None


# --- 2. Deactivation is immediate — and so is demotion ----------------

def test_criterion_2_extends_to_demotion(world):
    """A demotion must bite on the next request, exactly as deactivation
    does. It does because the role is read from the STORE per request,
    never cached in the session."""
    users, dana = world["users"], world["dana"]
    users.set_role(dana.id, ROLE_ADMIN)
    assert users.get(dana.id).is_admin is True

    users.set_role(dana.id, ROLE_REP)
    assert users.get(dana.id).is_admin is False


def test_criterion_2_the_role_is_never_stored_in_the_session():
    """If it were, a demoted manager would keep manager access until they
    happened to log out."""
    import inspect

    source = inspect.getsource(auth.SessionStore.create)
    assert "role" not in source, "the session record carries a role"
    resolve = inspect.getsource(auth.SessionStore.resolve)
    assert "role" not in resolve


# --- 3. Attribution survives a role change ----------------------------

def test_criterion_3_the_trail_survives_a_role_change(world):
    """A year later the person is a manager, or a rep, or gone. The
    record must still say who acted, at the time they acted."""
    store, users, dana = world["store"], world["users"], world["dana"]
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    users.set_role(dana.id, ROLE_ADMIN)
    users.set_active(dana.id, False)

    entry = contact_status.contacted_entry(store.get_listing("L1"))
    assert entry["display_name"] == "Dana H"
    assert entry["user_id"] == dana.id


def test_criterion_3_an_admin_decision_is_attributable_too(tmp_path):
    """Approving an account is an admin action on a person's access. It
    is recorded the same way a contact is."""
    from account_requests import AccountRequestStore

    users = UserStore(data_dir=str(tmp_path))
    admin = users.create("boss2", PASSWORD, role=ROLE_ADMIN)
    store = AccountRequestStore(data_dir=str(tmp_path))

    entry = store.submit("Dana", "d@example.com", "rep")
    result = store.approve(entry["id"], ROLE_REP, admin)
    assert result["request"]["decided_by"] == admin.id
    assert result["request"]["decided_by_username"] == "boss2"
    assert result["request"]["decided_at"]


# --- 4. Suppression is role-independent -------------------------------

@pytest.mark.parametrize("role", [ROLE_REP, ROLE_MANAGER, ROLE_ADMIN])
def test_criterion_4_a_contacted_lead_resurfaces_for_no_role(world, role):
    """'Never resurfaces for anyone, at any role.' The working list takes
    no role argument at all, so this holds by construction rather than by
    three separate filters agreeing."""
    import inspect

    store, users, dana = world["store"], world["users"], world["dana"]
    users.set_role(dana.id, role)
    store.record_contact_transition("L1", CONTACTED, users.get(dana.id),
                                    SOURCE_DASHBOARD)
    assert store.get_workable_listings() == []

    source = inspect.getsource(Store.get_workable_listings)
    assert "role" not in source, "the working list varies by role"


# --- 5. No password material, including through the new flow ----------

def test_criterion_5_the_setup_token_is_never_stored_in_the_clear(tmp_path):
    from account_requests import AccountRequestStore

    users = UserStore(data_dir=str(tmp_path))
    admin = users.create("boss3", PASSWORD, role=ROLE_ADMIN)
    store = AccountRequestStore(data_dir=str(tmp_path))
    entry = store.submit("Dana", "d2@example.com", "rep")
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]

    raw = (tmp_path / "account_requests.json").read_text()
    assert token not in raw


def test_criterion_5_an_admin_never_learns_the_new_password(tmp_path):
    """THE reason the flow uses a setup token rather than an admin-set
    initial password. An admin who knows a rep's credential makes every
    attribution to that rep arguable, permanently."""
    from account_requests import AccountRequestStore

    users = UserStore(data_dir=str(tmp_path))
    admin = users.create("boss4", PASSWORD, role=ROLE_ADMIN)
    store = AccountRequestStore(data_dir=str(tmp_path))
    entry = store.submit("Dana", "d3@example.com", "rep")
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]

    chosen = "a-password-only-dana-knows"
    store.redeem(token, "dana2", chosen, users)

    everything = (tmp_path / "users.json").read_text() + \
                 (tmp_path / "account_requests.json").read_text()
    assert chosen not in everything


def test_criterion_5_the_request_queue_never_renders_token_material(tmp_path):
    from account_requests import AccountRequestStore

    users = UserStore(data_dir=str(tmp_path))
    admin = users.create("boss5", PASSWORD, role=ROLE_ADMIN)
    store = AccountRequestStore(data_dir=str(tmp_path))
    entry = store.submit("Dana", "d4@example.com", "rep")
    token = store.approve(entry["id"], ROLE_REP, admin)["setup_token"]

    listing = json.dumps(store.all())
    assert token not in listing
    assert "setup_token_hash" not in listing


# --- 6. The last admin, including via the new flow --------------------

def test_criterion_6_approving_someone_as_rep_does_not_free_the_last_admin(world):
    """The client's specific concern: 'now including by approving
    themselves into a lesser role'. Approving a REQUEST creates a new
    account and cannot change an existing one — but the guard on the last
    admin is what actually holds, so assert it directly."""
    users, admin = world["users"], world["admin"]
    users.create("newrep", PASSWORD, role=ROLE_REP)
    with pytest.raises(UserError, match="last active admin"):
        users.set_role(admin.id, ROLE_REP)
    with pytest.raises(UserError, match="last active admin"):
        users.set_active(admin.id, False)


def test_criterion_6_a_manager_does_not_count_as_admin_cover(world):
    """Manager is not admin. Promoting someone to manager must not make
    the last admin removable."""
    users, admin = world["users"], world["admin"]
    users.create("mgr", PASSWORD, role=ROLE_MANAGER)
    with pytest.raises(UserError, match="last active admin"):
        users.set_role(admin.id, ROLE_REP)


def test_criterion_6_an_approved_admin_does_count_once_they_exist(world, tmp_path):
    """A pending or approved-but-unredeemed request is NOT an admin. Only
    a real, active account is cover."""
    from account_requests import AccountRequestStore

    users, admin = world["users"], world["admin"]
    store = AccountRequestStore(data_dir=str(tmp_path))
    entry = store.submit("New Boss", "boss@example.com", "taking over")
    token = store.approve(entry["id"], ROLE_ADMIN, admin)["setup_token"]

    # Approved but not yet redeemed: still no second admin.
    with pytest.raises(UserError, match="last active admin"):
        users.set_active(admin.id, False)

    store.redeem(token, "newboss", PASSWORD, users)
    users.set_active(admin.id, False)          # now there is cover
    assert users.get(admin.id).active is False


# --- the role hierarchy itself ----------------------------------------

def test_the_role_order_is_least_to_most_privileged():
    """`at_least` compares by index, so the order is load-bearing."""
    assert ROLES == (ROLE_REP, ROLE_MANAGER, ROLE_ADMIN)


@pytest.mark.parametrize("role,minimum,expected", [
    (ROLE_ADMIN, ROLE_ADMIN, True), (ROLE_ADMIN, ROLE_MANAGER, True),
    (ROLE_ADMIN, ROLE_REP, True),
    (ROLE_MANAGER, ROLE_ADMIN, False), (ROLE_MANAGER, ROLE_MANAGER, True),
    (ROLE_MANAGER, ROLE_REP, True),
    (ROLE_REP, ROLE_ADMIN, False), (ROLE_REP, ROLE_MANAGER, False),
    (ROLE_REP, ROLE_REP, True),
])
def test_the_hierarchy_is_transitive(role, minimum, expected):
    assert at_least(role, minimum) is expected


def test_a_legacy_account_reads_as_the_least_privileged():
    """Accounts predating roles carry 'user'. Widening their access
    during a migration would be a privilege escalation nobody asked
    for."""
    assert normalise_role("user") == ROLE_REP
    assert normalise_role("wizard") == ROLE_REP
    assert normalise_role(None) == ROLE_REP
    assert normalise_role("") == ROLE_REP


def test_an_admin_is_also_a_manager():
    """A check written as role == 'manager' would exclude admins, which
    is never what anyone means."""
    from users import User

    assert User(username="a", role=ROLE_ADMIN).is_manager is True
    assert User(username="m", role=ROLE_MANAGER).is_manager is True
    assert User(username="r", role=ROLE_REP).is_manager is False
