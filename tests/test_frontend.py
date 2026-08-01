"""
The dashboard's HTML and JavaScript, checked without a browser.

WHAT THIS CLOSES. Until now no automated check rendered a single page. A
missing brace in a <script>, a fetch() to a renamed route, or a
getElementById for a deleted element would all have shipped green — and
the dashboard is the only part of this system the client's non-technical
staff ever touch.

WHAT IT DOES NOT CLOSE. This cannot see layout, cannot click, and does
not execute the JavaScript. A button wired to the wrong handler, a
CSS rule that hides a control, or a logic error inside a function all
pass here. The manual checklist in docs/CLICK_TEST.md covers those, and
it exists because this file cannot.

Two halves:
  * The audit finds nothing on the real pages.
  * Each check DEMONSTRABLY CATCHES an injected fault — otherwise "no
    findings" would be indistinguishable from "no checking".
"""
import re
import socket
import threading
import time

import pytest
import requests
import uvicorn

import frontend_audit


# =====================================================================
# 1. The real pages are clean
# =====================================================================

@pytest.fixture(scope="module")
def report():
    return frontend_audit.audit()


def test_the_audit_finds_nothing(report):
    assert report["findings"] == [], "\n".join(
        f"[{f['kind']}] {f['page']}: {f['detail']}" for f in report["findings"])


def test_a_real_javascript_parser_was_used(report):
    """The structural fallback is much weaker. If node is missing on this
    machine, say so loudly rather than reporting a clean run that was
    barely checked."""
    if report["js_parser"] != "node --check":
        pytest.skip("node is not installed; JS was only structurally scanned. "
                    "Install Node to get real parsing.")


def test_every_page_is_audited(report):
    """A page added without being registered here is a page nobody
    checks."""
    expected = {
        "settings (/settings)", "setup (/setup)", "users (/users)",
        "login (/login)", "login with error (/login?error=bad)",
        "request account (/request-account)", "request account sent",
        "request account error",
        "set password (/setup-password)", "set password error",
        "set password done",
        # Rendered at BOTH roles: the admin nav is a conditional branch,
        # and a page audited in only one state is half audited.
        "dashboard (/) as admin", "dashboard (/) as rep",
    }
    assert set(report["pages"]) == expected, (
        "a page was added or removed without updating the audit — "
        "frontend_audit.collect_pages()")


def test_every_page_has_content(report):
    for name, info in report["pages"].items():
        assert info["bytes"] > 2000, f"{name} rendered only {info['bytes']} bytes"


# =====================================================================
# 2. Each check catches an injected fault
#
# Without these, a checker that silently matched nothing would look
# identical to a clean codebase.
# =====================================================================

def test_it_catches_a_javascript_syntax_error():
    broken = "<html><body><script>function go() { if (x) { return 1; }</script></body></html>"
    findings, _ = frontend_audit.check_js_syntax(
        "test", frontend_audit.extract_scripts(broken))
    assert any(f.kind == "js-syntax" for f in findings)


def test_it_catches_an_unterminated_string():
    broken = "<html><body><script>var a = 'oops;\nvar b = 2;</script></body></html>"
    findings, _ = frontend_audit.check_js_syntax(
        "test", frontend_audit.extract_scripts(broken))
    assert any(f.kind == "js-syntax" for f in findings)


def test_it_catches_an_unclosed_tag():
    broken = "<html><body><div id='a'><span>text</div></body></html>"
    findings, _ = frontend_audit.check_html_structure("test", broken)
    assert any(f.kind == "html-structure" for f in findings)


def test_it_catches_a_duplicate_id():
    broken = "<html><body><div id='dup'></div><p id='dup'></p></body></html>"
    findings, _ = frontend_audit.check_html_structure("test", broken)
    assert any(f.kind == "duplicate-id" for f in findings)


def test_it_catches_a_reference_to_a_missing_id():
    scripts = ["document.getElementById('ghost').textContent = 'x';"]
    findings = frontend_audit.check_id_references("test", scripts, {"real"})
    assert any(f.kind == "missing-id" for f in findings)


def test_it_does_not_flag_an_id_created_by_the_script_itself():
    """The regression that made this checker trustworthy. The dashboard
    builds its detail drawer with a template literal containing
    id="draftText", then reads it back. The first version of this audit
    called that a dangling reference. A checker that cries wolf is a
    checker people switch off."""
    scripts = ["""
        el.innerHTML = `<div class="draft-box" id="draftText">${draft}</div>`;
        const t = document.getElementById('draftText').textContent;
    """]
    assert frontend_audit.check_id_references("test", scripts, set()) == []


def test_it_catches_a_fetch_to_a_route_that_does_not_exist():
    routes = {"/api/runs": {"GET"}}
    parser = frontend_audit._StructureParser()
    findings = frontend_audit.check_endpoints(
        "test", ["fetch('/api/renamed').then(r => r.json());"], "", routes, parser)
    assert any(f.kind == "dead-fetch" for f in findings)


def test_it_catches_a_form_posting_to_a_nonexistent_route():
    html = "<html><body><form method='post' action='/nope'></form></body></html>"
    _, parser = frontend_audit.check_html_structure("test", html)
    findings = frontend_audit.check_endpoints("test", [], html, {"/login": {"POST"}},
                                              parser)
    assert any(f.kind == "dead-form" for f in findings)


def test_it_catches_a_form_posting_to_a_get_only_route():
    """A form that posts to a GET-only route 405s at the worst moment."""
    html = "<html><body><form method='post' action='/setup'></form></body></html>"
    _, parser = frontend_audit.check_html_structure("test", html)
    findings = frontend_audit.check_endpoints("test", [], html, {"/setup": {"GET"}},
                                              parser)
    assert any(f.kind == "dead-form" for f in findings)


def test_it_catches_a_dead_internal_link():
    html = '<html><body><a href="/gone">x</a></body></html>'
    _, parser = frontend_audit.check_html_structure("test", html)
    findings = frontend_audit.check_endpoints("test", [], html, {"/": {"GET"}}, parser)
    assert any(f.kind == "dead-link" for f in findings)


def test_it_does_not_flag_external_links():
    html = ('<html><body><a href="https://example.com/x">x</a>'
            '<a href="#top">t</a></body></html>')
    _, parser = frontend_audit.check_html_structure("test", html)
    assert frontend_audit.check_endpoints("test", [], html, {"/": {"GET"}}, parser) == []


def test_path_parameter_routes_match():
    routes = {"/api/users/{user_id}/role": {"POST"}}
    assert frontend_audit.route_matches("/api/users/abc123/role", routes)
    assert not frontend_audit.route_matches("/api/users/abc123/nope", routes)


# =====================================================================
# 3. Every route really answers, over real HTTP, through the middleware
# =====================================================================

def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """A real uvicorn server on a real port.

    Route functions could be called directly, but that skips the
    authentication middleware — which is exactly the layer most likely to
    break a page. This exercises the whole stack, including cookies.
    """
    import auth
    import dashboard
    from users import UserStore

    data_dir = tmp_path_factory.mktemp("live")
    users = UserStore(data_dir=str(data_dir))
    sessions = auth.SessionStore(data_dir=str(data_dir))
    auth.set_stores(sessions, users)
    dashboard._users = users
    users.create("tester", "correct-horse-battery", role="admin")

    port = _free_port()
    config = uvicorn.Config(dashboard.app, host="127.0.0.1", port=port,
                            log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            requests.get(base + "/health", timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.05)
    else:                                          # pragma: no cover
        pytest.fail("the dashboard server never came up")

    yield base
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def signed_in(live_server):
    session = requests.Session()
    response = session.post(f"{live_server}/login",
                            data={"username": "tester",
                                  "password": "correct-horse-battery"},
                            allow_redirects=False)
    assert response.status_code == 303, "login did not succeed"
    assert "tt_session" in session.cookies
    return session


HTML_PAGES = ["/", "/settings", "/setup", "/users", "/login"]
JSON_ENDPOINTS = ["/api/setup", "/api/runs", "/api/config", "/api/premium",
                  "/api/me", "/api/users", "/api/listings/workable",
                  "/control/status", "/data/refresh_status"]


@pytest.mark.parametrize("path", HTML_PAGES)
def test_every_page_returns_200_with_real_content(signed_in, live_server, path):
    """Not merely 'not a 500'. A page that 200s with 40 bytes is broken
    in a way that only a length check catches."""
    response = signed_in.get(live_server + path, timeout=10)
    assert response.status_code == 200, f"{path} returned {response.status_code}"
    assert len(response.content) > 2000, (
        f"{path} returned only {len(response.content)} bytes")
    body = response.text.lower()
    assert "<html" in body and "</html>" in body, f"{path} is not a complete page"
    assert "traceback" not in body, f"{path} rendered a traceback"


@pytest.mark.parametrize("path", JSON_ENDPOINTS)
def test_every_json_endpoint_answers(signed_in, live_server, path):
    response = signed_in.get(live_server + path, timeout=10)
    assert response.status_code in (200, 400, 404), (
        f"{path} returned {response.status_code}")
    response.json()          # raises if the body is not JSON


def test_no_page_leaks_a_credential_or_a_session_token(signed_in, live_server):
    """Every rendered page, checked for the things that must never appear
    in one."""
    token = signed_in.cookies.get("tt_session")
    for path in HTML_PAGES:
        body = signed_in.get(live_server + path, timeout=10).text
        assert token not in body, f"{path} rendered the session token"
        assert "correct-horse-battery" not in body, f"{path} rendered a password"
        # HASH MATERIAL, not the word "scrypt" — the Users page correctly
        # explains that passwords are hashed with scrypt, and banning the
        # word would forbid documenting the thing that keeps them safe.
        assert '"salt"' not in body, f"{path} rendered a password salt"
        assert '"hash"' not in body, f"{path} rendered a password hash"
        assert not re.search(r"\b[0-9a-f]{32,}\b", body), (
            f"{path} rendered a long hex string — possible hash or salt")
        for marker in ("BRIGHT_DATA_API_KEY=", "ODOO_API_KEY=", "sk-"):
            assert marker not in body, f"{path} rendered {marker!r}"


# --- the failure paths their staff will actually hit ------------------

def test_an_unauthenticated_page_redirects_to_login(live_server):
    response = requests.get(live_server + "/", allow_redirects=False, timeout=10)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_an_unauthenticated_api_call_gets_json_not_an_html_login_page(live_server):
    """A fetch() that silently received an HTML login page would fail
    while parsing, with an error naming JSON — which sends whoever
    debugs it in entirely the wrong direction."""
    response = requests.get(live_server + "/api/runs",
                            headers={"accept": "application/json"}, timeout=10)
    assert response.status_code == 401
    assert response.json()["login_url"] == "/login"


def test_a_bad_login_returns_to_the_form_without_echoing_the_password(live_server):
    response = requests.post(live_server + "/login",
                             data={"username": "tester", "password": "wrong-password"},
                             allow_redirects=False, timeout=10)
    assert response.status_code == 303
    assert "error=bad" in response.headers["location"]
    page = requests.get(live_server + "/login?error=bad", timeout=10).text
    assert "wrong-password" not in page
    assert "Incorrect username or password" in page


def _ensure_rep():
    """Create the rep account if it is not already there.

    Each test creates what it needs rather than inheriting it from
    whichever test happened to run first — an order-dependent test passes
    vacuously when run alone, which is how a real assertion goes
    unnoticed.
    """
    import dashboard

    from users import UserError

    try:
        dashboard._users.create("worker", "correct-horse-battery", role="rep")
    except UserError:
        pass          # already exists


def test_a_non_admin_is_refused_every_admin_page(live_server):
    """403, not a redirect and not a rendered page with greyed buttons.
    A redirect would tell them the page exists and imply they merely need
    to re-authenticate."""
    import dashboard

    _ensure_rep()
    session = requests.Session()
    session.post(f"{live_server}/login",
                 data={"username": "worker", "password": "correct-horse-battery"},
                 allow_redirects=False, timeout=10)

    for path in ("/users", "/settings", "/setup",
                 "/api/users", "/api/requests"):
        response = session.get(live_server + path, allow_redirects=False,
                               timeout=10)
        assert response.status_code == 403, (
            f"{path} returned {response.status_code} to a rep, not 403")
        assert "<html" not in response.text.lower(), (
            f"{path} rendered a page to a rep instead of refusing")


def test_a_non_admin_cannot_write_config_or_decide_requests(live_server):
    """Reading is one thing; the write endpoints are the control."""
    _ensure_rep()
    session = requests.Session()
    session.post(f"{live_server}/login",
                 data={"username": "worker", "password": "correct-horse-battery"},
                 allow_redirects=False, timeout=10)
    assert session.post(live_server + "/api/config", json={}, timeout=10
                        ).status_code == 403
    assert session.post(live_server + "/api/requests/x/approve",
                        json={"role": "admin"}, timeout=10).status_code == 403
    assert session.post(live_server + "/api/users", json={}, timeout=10
                        ).status_code == 403


def test_the_nav_hides_admin_links_from_a_rep_and_shows_them_to_an_admin(live_server):
    """Hiding is presentation; the 403 above is the control. Both are
    tested because they solve different problems — a rep should not be
    invited to click something that will only reject them."""
    _ensure_rep()
    rep = requests.Session()
    rep.post(f"{live_server}/login",
             data={"username": "worker", "password": "correct-horse-battery"},
             allow_redirects=False, timeout=10)
    rep_html = rep.get(live_server + "/", timeout=10).text
    assert 'href="/settings"' not in rep_html
    assert 'href="/users"' not in rep_html

    admin = requests.Session()
    admin.post(f"{live_server}/login",
               data={"username": "tester", "password": "correct-horse-battery"},
               allow_redirects=False, timeout=10)
    admin_html = admin.get(live_server + "/", timeout=10).text
    assert 'href="/settings"' in admin_html
    assert 'href="/users"' in admin_html


def test_a_demotion_takes_effect_on_the_very_next_request(live_server):
    """The role is read from the store per request, never cached in the
    session — so a demotion bites immediately, exactly as deactivation
    does."""
    import dashboard

    victim = dashboard._users.create("tempadmin", "correct-horse-battery",
                                     role="admin")
    session = requests.Session()
    session.post(f"{live_server}/login",
                 data={"username": "tempadmin", "password": "correct-horse-battery"},
                 allow_redirects=False, timeout=10)
    assert session.get(live_server + "/users", timeout=10).status_code == 200

    dashboard._users.set_role(victim.id, "rep")

    assert session.get(live_server + "/users", timeout=10).status_code == 403, (
        "a demoted admin kept access until their session expired")
    # ...and they are still signed in, just with less.
    assert session.get(live_server + "/api/me", timeout=10).status_code == 200


def test_a_scan_with_no_search_config_is_refused_with_a_reason(signed_in, live_server):
    """The state a fresh install is in. It must say what to do, not 500."""
    response = signed_in.post(live_server + "/data/refresh", timeout=10)
    assert response.status_code == 400
    body = response.json()
    assert body["status"] in ("unconfigured", "disabled")
    assert body["message"], "refused with no explanation"


def test_the_settings_page_rejects_a_state_name_as_a_city(signed_in, live_server):
    """THE original defect, exercised through the real HTTP API."""
    response = signed_in.post(
        live_server + "/api/config",
        json={"search_cities": [{"city": "Nebraska", "state": "NE"}],
              "allowed_states": ["NE"], "keywords": ["tractor"],
              "excluded_keywords": [], "score_threshold": 58,
              "limit_per_input": 25, "run_frequency": "daily", "enabled": True},
        timeout=10)
    assert response.status_code == 400
    assert "is a US state, not a city" in response.json()["error"]


def test_an_invalid_config_is_refused_with_the_field_named(signed_in, live_server):
    response = signed_in.post(
        live_server + "/api/config",
        json={"search_cities": [{"city": "Grand Island", "state": "NE"}],
              "allowed_states": ["NE"], "keywords": ["tractor"],
              "excluded_keywords": [], "price_min": 90000, "price_max": 5000,
              "score_threshold": 58, "limit_per_input": 25,
              "run_frequency": "daily", "enabled": True},
        timeout=10)
    assert response.status_code == 400
    assert "price_min" in response.json()["error"]


def test_an_odoo_error_on_the_setup_page_is_reported_not_raised(signed_in, live_server):
    """ODOO_URL points nowhere in the test environment. The stage reader
    must say so, not 500."""
    response = signed_in.get(live_server + "/api/setup/odoo_stages", timeout=30)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["message"], "an unreachable Odoo produced no explanation"


def test_logging_out_ends_access_immediately(live_server):
    session = requests.Session()
    session.post(f"{live_server}/login",
                 data={"username": "tester", "password": "correct-horse-battery"},
                 allow_redirects=False, timeout=10)
    assert session.get(live_server + "/api/me", timeout=10).status_code == 200
    session.get(live_server + "/logout", allow_redirects=False, timeout=10)
    assert session.get(live_server + "/api/me", timeout=10).status_code == 401


# =====================================================================
# 4. The account request flow, over real HTTP, submitting actual data.
#
# The login form was broken and no test caught it, because no test had
# ever POSTED a form. Every form in the system is now submitted for real,
# through the middleware, with the data a browser would send.
# =====================================================================

@pytest.fixture
def clean_requests(tmp_path_factory):
    """Point the app's request queue and rate limiter at a fresh dir."""
    import dashboard

    from account_requests import AccountRequestStore, RateLimiter

    data_dir = tmp_path_factory.mktemp("requests")
    dashboard._requests = AccountRequestStore(data_dir=str(data_dir))
    dashboard._rate = RateLimiter(data_dir=str(data_dir))
    return dashboard._requests


def test_the_whole_request_flow_over_http(live_server, signed_in, clean_requests):
    """Anonymous submit -> admin approves -> anonymous redeem -> sign in."""
    # 1. The form is reachable with no session at all.
    assert requests.get(live_server + "/request-account", timeout=10).status_code == 200

    # 2. A real form POST, as a browser sends it.
    submitted = requests.post(
        live_server + "/request-account", allow_redirects=False, timeout=10,
        data={"name": "Dana H", "email": "dana@example.com",
              "reason": "New sales rep starting Monday."})
    assert submitted.status_code == 303
    assert "sent=true" in submitted.headers["location"]

    # 3. It granted nothing: no session cookie came back.
    assert not submitted.cookies

    # 4. The admin sees it pending.
    queue = signed_in.get(live_server + "/api/requests", timeout=10).json()["requests"]
    pending = [r for r in queue if r["email"] == "dana@example.com"]
    assert len(pending) == 1 and pending[0]["state"] == "pending"
    assert pending[0]["assigned_role"] is None, "a requester cannot pick a role"

    # 5. The admin approves, assigning the role, and gets the token once.
    approval = signed_in.post(
        live_server + f"/api/requests/{pending[0]['id']}/approve",
        json={"role": "rep"}, timeout=10)
    assert approval.status_code == 200
    assert approval.headers.get("cache-control") == "no-store"
    token = approval.json()["setup_token"]

    # 6. Approving twice is refused.
    assert signed_in.post(
        live_server + f"/api/requests/{pending[0]['id']}/approve",
        json={"role": "admin"}, timeout=10).status_code == 400

    # 7. The setup page is reachable anonymously WITH the token.
    page = requests.get(live_server + f"/setup-password?token={token}", timeout=10)
    assert page.status_code == 200
    assert page.headers.get("cache-control") == "no-store", (
        "the token is in the URL; this page must not be cached")

    # ...and useless without one.
    assert requests.get(live_server + "/setup-password", timeout=10).status_code == 400
    assert requests.get(live_server + "/setup-password?token=made-up",
                        timeout=10).status_code == 400

    # 8. Redeem, with a real form POST.
    created = requests.post(
        live_server + "/setup-password", timeout=10,
        data={"token": token, "username": "danah",
              "password": "correct-horse-battery",
              "confirm": "correct-horse-battery"})
    assert created.status_code == 200
    assert "Account created" in created.text

    # 9. The token is single use.
    replay = requests.post(
        live_server + "/setup-password", timeout=10,
        data={"token": token, "username": "danah2",
              "password": "correct-horse-battery",
              "confirm": "correct-horse-battery"})
    assert replay.status_code == 400
    assert "already been used" in replay.text

    # 10. The new account works, at the role the ADMIN chose.
    session = requests.Session()
    assert session.post(live_server + "/login",
                        data={"username": "danah",
                              "password": "correct-horse-battery"},
                        allow_redirects=False, timeout=10).status_code == 303
    assert session.get(live_server + "/", timeout=10).status_code == 200
    assert session.get(live_server + "/settings", timeout=10).status_code == 403


def test_mismatched_confirmation_does_not_burn_the_token(live_server, signed_in,
                                                         clean_requests):
    """A typo must not cost someone their setup link."""
    requests.post(live_server + "/request-account", timeout=10,
                  data={"name": "Sam", "email": "sam@example.com", "reason": "rep"})
    queue = signed_in.get(live_server + "/api/requests", timeout=10).json()["requests"]
    rid = next(r["id"] for r in queue if r["email"] == "sam@example.com")
    token = signed_in.post(live_server + f"/api/requests/{rid}/approve",
                           json={"role": "rep"}, timeout=10).json()["setup_token"]

    mismatched = requests.post(
        live_server + "/setup-password", timeout=10,
        data={"token": token, "username": "sam", "password": "correct-horse-battery",
              "confirm": "different-password-xx"})
    assert mismatched.status_code == 400
    assert "do not match" in mismatched.text

    # Still usable.
    retried = requests.post(
        live_server + "/setup-password", timeout=10,
        data={"token": token, "username": "sam",
              "password": "correct-horse-battery",
              "confirm": "correct-horse-battery"})
    assert "Account created" in retried.text


def test_a_denied_request_cannot_immediately_re_request(live_server, signed_in,
                                                        clean_requests):
    requests.post(live_server + "/request-account", timeout=10,
                  data={"name": "Nope", "email": "nope@example.com", "reason": "x"})
    queue = signed_in.get(live_server + "/api/requests", timeout=10).json()["requests"]
    rid = next(r["id"] for r in queue if r["email"] == "nope@example.com")
    assert signed_in.post(live_server + f"/api/requests/{rid}/deny",
                          json={"reason": "Not staff."}, timeout=10).status_code == 200

    again = requests.post(live_server + "/request-account", timeout=10,
                          data={"name": "Nope", "email": "nope@example.com",
                                "reason": "please"})
    assert again.status_code == 400
    assert "not approved" in again.text

    # The denial is RECORDED, not dropped.
    queue = signed_in.get(live_server + "/api/requests", timeout=10).json()["requests"]
    denied = next(r for r in queue if r["email"] == "nope@example.com")
    assert denied["state"] == "denied"
    assert denied["decided_by_username"] == "tester"
    assert denied["denial_reason"] == "Not staff."


def test_the_request_endpoint_is_rate_limited(live_server, clean_requests):
    """The only unauthenticated POST that writes. Unbounded, it is how a
    public form becomes a denial-of-service and how a disk fills."""
    import dashboard

    from account_requests import RateLimiter

    dashboard._rate = RateLimiter(data_dir=clean_requests.data_dir, per_ip=2)

    codes = []
    for i in range(4):
        response = requests.post(
            live_server + "/request-account", allow_redirects=False, timeout=10,
            data={"name": f"P{i}", "email": f"p{i}@example.com", "reason": "x"})
        codes.append(response.status_code)

    assert 429 in codes, f"never rate limited: {codes}"
    assert codes[0] == 303, "the first legitimate request was blocked"


def test_a_bad_request_submission_is_refused_with_a_reason(live_server, clean_requests):
    for payload, fragment in [
        ({"name": "", "email": "a@b.co", "reason": "x"}, "name is required"),
        ({"name": "A", "email": "not-an-email", "reason": "x"}, "email address"),
        ({"name": "A", "email": "a@b.co", "reason": ""}, "why you need access"),
    ]:
        response = requests.post(live_server + "/request-account", timeout=10,
                                 data=payload)
        assert response.status_code == 400
        assert fragment in response.text


def test_no_request_page_leaks_a_token_into_a_cacheable_response(live_server,
                                                                 signed_in,
                                                                 clean_requests):
    """The token travels in a URL. Every response that carries it must be
    no-store, or it sits in a shared browser's cache as a live
    credential."""
    requests.post(live_server + "/request-account", timeout=10,
                  data={"name": "Cache", "email": "cache@example.com", "reason": "x"})
    queue = signed_in.get(live_server + "/api/requests", timeout=10).json()["requests"]
    rid = next(r["id"] for r in queue if r["email"] == "cache@example.com")
    approval = signed_in.post(live_server + f"/api/requests/{rid}/approve",
                              json={"role": "rep"}, timeout=10)
    token = approval.json()["setup_token"]

    assert approval.headers.get("cache-control") == "no-store"
    page = requests.get(live_server + f"/setup-password?token={token}", timeout=10)
    assert page.headers.get("cache-control") == "no-store"

    # The queue listing must never carry the token or its hash.
    listing = signed_in.get(live_server + "/api/requests", timeout=10).text
    assert token not in listing
    assert "setup_token_hash" not in listing


# =====================================================================
# 5. The role tiers, over real HTTP.
#
# rep      — works leads, sees everyone's attribution history
# manager  — the above, plus scan control and run stats
# admin    — the above, plus configuration and accounts
# =====================================================================

def _ensure_manager():
    import dashboard

    from users import UserError

    try:
        dashboard._users.create("leadmgr", "correct-horse-battery",
                                role="manager")
    except UserError:
        pass


def _session(live_server, username):
    session = requests.Session()
    response = session.post(live_server + "/login",
                            data={"username": username,
                                  "password": "correct-horse-battery"},
                            allow_redirects=False, timeout=10)
    assert response.status_code == 303, f"{username} could not sign in"
    return session


MANAGER_ONLY = ["/api/runs"]
MANAGER_ONLY_POST = ["/control/pause", "/control/resume", "/data/refresh"]


@pytest.mark.parametrize("path", MANAGER_ONLY)
def test_a_rep_cannot_read_run_stats(live_server, path):
    """Spend and yield are manager-and-up: they are the numbers that say
    whether the money is being well spent."""
    _ensure_rep()
    assert _session(live_server, "worker").get(
        live_server + path, timeout=10).status_code == 403


@pytest.mark.parametrize("path", MANAGER_ONLY_POST)
def test_a_rep_cannot_control_the_scan(live_server, path):
    """Running a scan spends the client's money. Not a rep-level
    decision."""
    _ensure_rep()
    assert _session(live_server, "worker").post(
        live_server + path, timeout=10).status_code == 403


@pytest.mark.parametrize("path", MANAGER_ONLY)
def test_a_manager_can_read_run_stats(live_server, path):
    _ensure_manager()
    assert _session(live_server, "leadmgr").get(
        live_server + path, timeout=10).status_code == 200


def test_a_manager_can_pause_and_resume(live_server):
    _ensure_manager()
    session = _session(live_server, "leadmgr")
    assert session.post(live_server + "/control/pause", timeout=10).status_code == 200
    assert session.post(live_server + "/control/resume", timeout=10).status_code == 200


def test_a_manager_still_cannot_reach_configuration_or_accounts(live_server):
    """The distinction that makes manager a real tier: sees the team's
    work and controls the scan, cannot change configuration or
    accounts."""
    _ensure_manager()
    session = _session(live_server, "leadmgr")
    for path in ("/settings", "/setup", "/users", "/api/users",
                 "/api/requests", "/api/admin-config"):
        assert session.get(live_server + path, timeout=10).status_code == 403, (
            f"a manager reached {path}")


def test_every_role_can_see_everyones_attribution_history(live_server):
    """Moved down to rep deliberately. Hiding it makes 'has anyone
    already contacted this seller?' invisible to the person most likely
    to ask — which is how a farmer gets messaged twice by two reps."""
    _ensure_rep()
    _ensure_manager()
    for username in ("worker", "leadmgr", "tester"):
        session = _session(live_server, username)
        response = session.get(live_server + "/api/listings/workable", timeout=10)
        assert response.status_code == 200, f"{username} cannot see leads"


def test_every_role_can_read_the_scan_status(live_server):
    """A rep needs to know whether a scan is running before wondering why
    nothing is new. Reading status is not controlling it."""
    _ensure_rep()
    session = _session(live_server, "worker")
    assert session.get(live_server + "/control/status", timeout=10).status_code == 200
    assert session.get(live_server + "/data/refresh_status",
                       timeout=10).status_code == 200


# --- admin configuration over HTTP ------------------------------------

def test_only_an_admin_reaches_the_config_endpoints(live_server):
    _ensure_rep()
    _ensure_manager()
    for username in ("worker", "leadmgr"):
        session = _session(live_server, username)
        assert session.get(live_server + "/api/admin-config",
                           timeout=10).status_code == 403
        assert session.post(live_server + "/api/admin-config",
                            json={"field": "score_threshold", "value": 90,
                                  "reason": "x" * 40},
                            timeout=10).status_code == 403


def test_the_config_endpoint_returns_the_threshold_warning(signed_in, live_server):
    """The warning ships WITH the field. One without the other is the
    failure the client named."""
    body = signed_in.get(live_server + "/api/admin-config", timeout=10).json()
    assert "PROVISIONAL" in body["threshold_warning"]
    assert "$215,000" in body["threshold_warning"]
    assert body["settings"]["score_threshold"]["reason_required"] is True


def test_changing_the_threshold_without_a_reason_is_refused(signed_in, live_server):
    response = signed_in.post(live_server + "/api/admin-config",
                              json={"field": "score_threshold", "value": 70},
                              timeout=10)
    assert response.status_code == 400
    assert "requires a written reason" in response.json()["error"]


@pytest.mark.parametrize("field,value,fragment", [
    ("score_threshold", 500, "between 0 and 100"),
    ("score_threshold", -5, "between 0 and 100"),
    ("buyers_premium_rate", -0.05, "greater than 0"),
    ("buyers_premium_rate", 5, "0.05, not 5"),
    ("buyers_premium_cap", -100, "greater than 0"),
])
def test_a_bad_admin_value_is_refused_with_the_field_named(signed_in, live_server,
                                                           field, value, fragment):
    """'A bad value is refused with the field named, never a silently
    broken scan.'"""
    response = signed_in.post(
        live_server + "/api/admin-config",
        json={"field": field, "value": value, "reason": "a" * 40}, timeout=10)
    assert response.status_code == 400
    error = response.json()["error"]
    assert field in error
    assert fragment in error


def test_a_valid_change_is_saved_and_recorded(signed_in, live_server):
    reason = "Recalibrated from the first clean yield run, run_id yield-001."
    response = signed_in.post(
        live_server + "/api/admin-config",
        json={"field": "score_threshold", "value": 62, "reason": reason},
        timeout=10)
    assert response.status_code == 200
    entry = response.json()["entry"]
    assert entry["new_value"] == 62
    assert entry["username"] == "tester"
    assert entry["reason"] == reason

    body = signed_in.get(live_server + "/api/admin-config", timeout=10).json()
    assert body["settings"]["score_threshold"]["value"] == 62
    assert body["settings"]["score_threshold"]["source"] == "admin"
    assert any(h["reason"] == reason for h in body["history"])


def test_an_empty_category_list_with_enforcement_on_is_refused(signed_in, live_server):
    """It would discard every listing. Refused by the search config's own
    validation, exercised here through the real HTTP path."""
    response = signed_in.post(
        live_server + "/api/config",
        json={"search_cities": [{"city": "Grand Island", "state": "NE"}],
              "allowed_states": ["NE"], "keywords": ["tractor"],
              "excluded_keywords": [], "score_threshold": 58,
              "limit_per_input": 25, "run_frequency": "daily", "enabled": True,
              "equipment_categories": [], "require_known_category": True},
        timeout=10)
    assert response.status_code == 400
    assert "discard every listing" in response.json()["error"]
