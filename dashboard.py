import json
import os
import sys
import threading
import time
import webbrowser
from datetime import datetime
from typing import Dict
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)
from pydantic import BaseModel
import uvicorn
from listing_provider import ListingProvider
from store import Store
from telegram_client import TelegramClient
from odoo_client import OdooClient, OdooStageError
from drafting import Drafter
from ironvalue_client import IronValueClient
import ironvalue_client
import image_cache
from pipeline import run_fetch_and_score
from exceptions import ScanAborted
from config import REFRESH_INTERVAL_MINUTES
from search_config import (load_config, save_config, InvalidSearchConfigError,
                           SearchConfig, RUN_FREQUENCIES, RUNS_PER_DAY,
                           US_STATES, DEFAULT_COST_PER_RECORD)
from run_stats import record_run_stats, record_run_error, last_run, recent_runs
from equipment_category import ALL_CATEGORIES, CATEGORY_LABELS
from premium import configured_rate, configured_cap, describe
from settings_page import SETTINGS_HTML
from setup_page import SETUP_HTML
from paths import BASE_DIR, DATA_DIR
import settings
import credentials
from credentials import MissingCredentialsError
import auth
import contact_status
from auth import require_admin, require_manager, require_user, current_user
from auth_pages import (IDENTITY_CSS, USERS_HTML, identity_strip, login_page,
                        request_account_page, set_password_page)
from users import ROLE_ADMIN, UserError, UserStore
import account_requests
from account_requests import AccountRequestStore, RateLimiter, RequestError
import admin_config
from admin_config import AdminConfigError, AdminConfigStore

app = FastAPI(title="Tractor Tuesday Dashboard")

# Status vocabulary is unified across both workers:
#   idle     — not running, last cycle fine (or never run)
#   running  — a fetch is in progress
#   paused   — user paused
#   error    — 3+ consecutive failures; surfaced visibly in the UI
FAILURE_THRESHOLD = 3
MAX_BACKOFF_MULTIPLIER = 8  # cap exponential backoff at interval * 8

REFRESH_STATE = {
    "status": "idle",
    "message": "No refresh started.",
    "last_run": None,
    "last_success": None,
    "record_count": 0,
    "next_refresh": None,
    "consecutive_failures": 0,
    "last_error": None,
}
refresh_lock = threading.Lock()
refresh_event = threading.Event()
pause_event = threading.Event()
refresh_thread = None

DATA_FILE = os.path.join(DATA_DIR, "listings.json")

_store = Store(data_dir=DATA_DIR)
_telegram = TelegramClient()
# The CRM/draft clients the CLI scan has always had. The dashboard path
# lacked them entirely, which is why "Run now" never reached Odoo.
_odoo = OdooClient()
_drafter = Drafter()
_ironvalue = IronValueClient()
_users = UserStore(data_dir=DATA_DIR)
auth.set_stores(auth.SessionStore(data_dir=DATA_DIR), _users)
_requests = AccountRequestStore(data_dir=DATA_DIR)
_rate = RateLimiter(data_dir=DATA_DIR)
_admin_config = AdminConfigStore(data_dir=DATA_DIR)
admin_config.set_store(_admin_config)


# Nav shown only to admins. HIDING THESE IS PRESENTATION, NOT SECURITY —
# every one of these routes independently refuses a non-admin with 403.
# Both exist because they solve different problems: the route check is the
# control, and hiding the link stops a rep clicking something that will
# only reject them.
# Shown beside the score-threshold field. The number is provisional and
# calibrated against pre-fix data (config.SCORE_THRESHOLD, HANDOVER_SOURCE 13.3).
# Shipping the field WITHOUT this would let an admin change it unaware;
# shipping the warning without the audit log would mean nobody could
# reconstruct why it changed. Neither ships alone.
THRESHOLD_WARNING = (
    "This number is PROVISIONAL. It was calibrated against 431 archived "
    "listings collected under the broken geo-targeting — all sub-$25,000, "
    "none near the buyer's premium cap. That is not the market this system "
    "scans: one live run surfaced $215,000 and $185,000 machines, which "
    "saturate the cap and score the full 60. On real inventory the score "
    "distribution shifts upward and this value will be too low. Re-set it "
    "from the first clean yield run, and say in the reason what you "
    "observed."
)

ADMIN_NAV = """
            <a class="refresh-btn" href="/settings" style="text-decoration:none">
                <i class="fas fa-sliders-h"></i> SETTINGS
            </a>
            <a class="refresh-btn" href="/setup" style="text-decoration:none">
                <i class="fas fa-key"></i> SETUP
            </a>
            <a class="refresh-btn" href="/users" style="text-decoration:none">
                <i class="fas fa-users"></i> USERS
            </a>"""


def _page(html: str, user) -> str:
    """Render a page template for `user`.

    The identity strip is filled server-side, in the first paint.
    Fetching it with JS would let a page render while "who am I" is still
    blank — and someone can act in that window, which is exactly the
    ambiguity this is meant to remove.
    """
    is_admin = getattr(user, "is_admin", False)
    # The empty-state call to action. A rep offered an "Open settings"
    # button gets a 403 for following an instruction the page gave them,
    # which reads as a broken tool rather than a permission boundary.
    # They are told who can fix it instead.
    setup_cta = (
        '<a href="/settings" class="refresh-btn" '
        'style="text-decoration:none; display:inline-block;">'
        '<i class="fas fa-sliders-h"></i> OPEN SETTINGS</a>'
        if is_admin else
        '<div style="font-size:13px; color:#6b5a1e; font-weight:600;">'
        'An administrator needs to set this up &mdash; ask one of them to '
        'open Search settings.</div>'
    )
    return (html.replace("__IDENTITY_CSS__", IDENTITY_CSS)
                .replace("__ADMIN_NAV__", ADMIN_NAV if is_admin else "")
                .replace("__SETUP_CTA__", setup_cta)
                .replace("__IDENTITY__", identity_strip(user)))


def _client_ip(request: Request) -> str:
    """Best-effort client address for rate limiting.

    X-Forwarded-For is honoured because this sits behind a proxy in any
    real deployment, but it is CLIENT-SUPPLIED and trivially forged. It
    is therefore only ever used to make the per-IP limit finer-grained —
    the global limit, which no header can influence, is what actually
    bounds the damage.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return getattr(request.client, "host", "unknown") or "unknown"


# --- authentication ---------------------------------------------------

@app.middleware("http")
async def require_session(request: Request, call_next):
    """Gate every route behind a session, by DEFAULT.

    An allowlist, not a denylist (auth.PUBLIC_PATHS). A route added later
    is protected until someone consciously exempts it, so the failure
    mode of forgetting is a locked door rather than an open one — the
    opposite of decorating each handler, where forgetting silently
    exposes it.

    Browser navigations get a redirect to /login; anything else gets a
    401 with JSON, so a fetch() does not silently receive an HTML login
    page and try to parse it as data.
    """
    path = request.url.path
    if auth.is_public_path(path):
        return await call_next(request)

    if auth.current_user(request) is None:
        if auth.wants_json(path) or request.method != "GET":
            return JSONResponse(
                content={"error": "Sign in to continue.", "login_url": "/login"},
                status_code=401)
        nxt = request.url.path
        if request.url.query:
            nxt += "?" + request.url.query
        return RedirectResponse(f"/login?next={quote(nxt, safe='')}",
                                status_code=303)

    return await call_next(request)


@app.get("/health")
def health():
    """Unauthenticated liveness probe. Reports nothing about the data —
    only that the process is up, so it is safe to leave open."""
    return JSONResponse(content={"status": "ok"})


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/", error: str = None):
    if auth.current_user(request) is not None:
        return RedirectResponse(next if next.startswith("/") else "/",
                                status_code=303)
    messages = {
        "bad": "Incorrect username or password.",
        "bootstrap": "No accounts exist yet. Create the first administrator "
                     "with: python main.py --add-user <name> --admin",
    }
    return HTMLResponse(content=login_page(messages.get(error), next))


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = form.get("password") or ""
    next_path = form.get("next") or "/"
    if not next_path.startswith("/") or next_path.startswith("//"):
        # Never redirect to an absolute or protocol-relative URL supplied
        # in a form field — that is an open redirect.
        next_path = "/"

    user = _users.authenticate(username, password)
    if user is None:
        # One message for every failure mode: unknown user, wrong
        # password, deactivated account. Distinguishing them tells an
        # attacker which usernames exist.
        return RedirectResponse(
            f"/login?error=bad&next={quote(next_path, safe='')}",
            status_code=303)

    response = RedirectResponse(next_path, status_code=303)
    auth.issue_session(response, user.id)
    _users.record_login(user.id)
    return response


@app.get("/logout")
@app.post("/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=303)
    auth.clear_session(request, response)
    return response


@app.get("/request-account", response_class=HTMLResponse)
def request_account_form(sent: bool = False, error: str = None):
    """Public. Grants nothing — it renders a form."""
    messages = {
        "rate": "Too many requests from this address. Try again later, or ask "
                "someone at the company to add you directly.",
    }
    return HTMLResponse(content=request_account_page(
        error=messages.get(error, error), sent=sent))


@app.post("/request-account")
async def request_account_submit(request: Request):
    """The ONLY unauthenticated write in the system.

    Rate limited before anything is parsed or stored, because the cost we
    are bounding is the write itself.
    """
    try:
        _rate.check_and_record(_client_ip(request))
    except RequestError as e:
        return HTMLResponse(content=request_account_page(error=str(e)),
                            status_code=429)

    form = await request.form()
    try:
        _requests.submit(name=form.get("name"), email=form.get("email"),
                         reason=form.get("reason"))
    except RequestError as e:
        return HTMLResponse(content=request_account_page(error=str(e)),
                            status_code=400)
    return RedirectResponse("/request-account?sent=true", status_code=303)


@app.get("/setup-password", response_class=HTMLResponse)
def setup_password_form(token: str = ""):
    """Public, but useless without a valid single-use token.

    Served no-store: the token is in the URL, and a cached copy of this
    page on a shared machine would be a usable credential lying around.
    """
    try:
        pending = _requests.peek_token(token)
    except RequestError as e:
        return HTMLResponse(content=set_password_page(error=str(e)),
                            status_code=400,
                            headers={"Cache-Control": "no-store"})
    return HTMLResponse(
        content=set_password_page(token=token, name=pending.get("name"),
                                  role=pending.get("assigned_role")),
        headers={"Cache-Control": "no-store"})


@app.post("/setup-password")
async def setup_password_submit(request: Request):
    form = await request.form()
    token = form.get("token") or ""
    password = form.get("password") or ""
    confirm = form.get("confirm") or ""

    def again(message, status_code=400):
        try:
            pending = _requests.peek_token(token)
        except RequestError as e:
            return HTMLResponse(content=set_password_page(error=str(e)),
                                status_code=400,
                                headers={"Cache-Control": "no-store"})
        return HTMLResponse(
            content=set_password_page(token=token, name=pending.get("name"),
                                      role=pending.get("assigned_role"),
                                      error=message),
            status_code=status_code, headers={"Cache-Control": "no-store"})

    if password != confirm:
        # The token is NOT consumed here — a mistyped confirmation must
        # not cost someone their setup link.
        return again("Those passwords do not match.")

    try:
        _requests.redeem(token=token, username=form.get("username"),
                         password=password, user_store=_users)
    except RequestError as e:
        return again(str(e))
    return HTMLResponse(content=set_password_page(done=True),
                        headers={"Cache-Control": "no-store"})


# --- request queue (admin only) ---------------------------------------

@app.get("/api/requests")
def api_requests(user=Depends(require_admin)):
    return JSONResponse(content={"requests": _requests.all()})


@app.post("/api/requests/{request_id}/approve")
async def api_approve_request(request_id: str, request: Request,
                              user=Depends(require_admin)):
    """Approve and mint the setup token.

    The ROLE comes from the admin's payload, never from the request row —
    the requester had no way to express one in the first place.
    """
    payload = await request.json()
    try:
        result = _requests.approve(request_id, payload.get("role"), user)
    except RequestError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    # The plaintext token is returned exactly once, to the approving
    # admin, and is never stored or logged.
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/requests/{request_id}/deny")
async def api_deny_request(request_id: str, request: Request,
                           user=Depends(require_admin)):
    payload = await request.json()
    try:
        result = _requests.deny(request_id, user, payload.get("reason"))
    except RequestError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content={"ok": True, "request": result})


@app.post("/api/requests/{request_id}/reissue")
def api_reissue_request(request_id: str, user=Depends(require_admin)):
    try:
        result = _requests.reissue(request_id, user)
    except RequestError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


# --- admin configuration ----------------------------------------------

@app.get("/api/admin-config")
def api_admin_config(user=Depends(require_admin)):
    """Current values, their source, and the change history.

    `source` distinguishes "an admin decided this" from "nobody has
    decided yet, so it is the documented default" — which is the
    difference between a number someone owns and a number someone
    inherited.
    """
    return JSONResponse(content={
        "settings": _admin_config.all(),
        "history": _admin_config.history(limit=25),
        "threshold_warning": THRESHOLD_WARNING,
        "premium_description": describe(),
    })


@app.post("/api/admin-config")
async def api_save_admin_config(request: Request, user=Depends(require_admin)):
    """Save one setting. Validated, attributed, and recorded.

    One field per call, deliberately. A bulk save would either apply a
    single reason to several unrelated changes or record none at all, and
    the audit entry is the point.
    """
    payload = await request.json()
    try:
        entry = _admin_config.set(
            field=payload.get("field"), value=payload.get("value"),
            user=user, reason=payload.get("reason"))
    except AdminConfigError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content={"ok": True, "entry": entry})


@app.get("/api/excluded-sellers")
def api_get_excluded_sellers(user=Depends(require_admin)):
    """Get the current list of excluded seller names."""
    excluded = admin_config.excluded_seller_names()
    return JSONResponse(content={"excluded_sellers": excluded})


@app.post("/api/excluded-sellers")
async def api_set_excluded_sellers(request: Request, user=Depends(require_admin)):
    """Update the list of excluded seller names.
    
    Request body should contain:
    {
        "sellers": ["Seller A", "Seller B", ...],
        "reason": "Optional reason for the change"
    }
    """
    payload = await request.json()
    sellers = payload.get("sellers", [])
    reason = payload.get("reason", "Excluded sellers updated")
    
    try:
        entry = _admin_config.set(
            field="excluded_seller_names",
            value=sellers,
            user=user,
            reason=reason)
    except AdminConfigError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    
    return JSONResponse(content={
        "ok": True,
        "excluded_sellers": admin_config.excluded_seller_names(),
        "entry": entry
    })


@app.get("/api/me")
def api_me(user=Depends(require_user)):
    return JSONResponse(content=user.public())


# --- user management (admin only) -------------------------------------

@app.get("/users", response_class=HTMLResponse)
def users_page(user=Depends(require_admin)):
    return HTMLResponse(content=_page(USERS_HTML, user))


@app.get("/api/users")
def api_users(user=Depends(require_admin)):
    return JSONResponse(content={"users": [u.public() for u in _users.all()]})


@app.post("/api/users")
async def api_create_user(request: Request, user=Depends(require_admin)):
    payload = await request.json()
    try:
        created = _users.create(
            username=payload.get("username"),
            password=payload.get("password") or "",
            role=payload.get("role", "user"),
            display_name=payload.get("display_name"),
        )
    except UserError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content=created.public())


@app.post("/api/users/{user_id}/active")
async def api_set_active(user_id: str, request: Request,
                         user=Depends(require_admin)):
    payload = await request.json()
    active = bool(payload.get("active"))
    try:
        _users.set_active(user_id, active)
    except UserError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    revoked = 0
    if not active:
        # Deactivation takes effect NOW, not when their cookie expires.
        # This is the reason sessions are server-side; see auth.py.
        revoked = auth.stores()[0].destroy_for_user(user_id)
    return JSONResponse(content={"ok": True, "sessions_revoked": revoked})


@app.post("/api/users/{user_id}/role")
async def api_set_role(user_id: str, request: Request,
                       user=Depends(require_admin)):
    payload = await request.json()
    try:
        _users.set_role(user_id, payload.get("role"))
    except UserError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content={"ok": True})


@app.post("/api/users/{user_id}/telegram")
async def api_set_telegram(user_id: str, request: Request,
                           user=Depends(require_admin)):
    payload = await request.json()
    try:
        _users.set_telegram_id(user_id, payload.get("telegram_user_id"))
    except UserError as e:
        return JSONResponse(content={"error": str(e)}, status_code=400)
    return JSONResponse(content={"ok": True})


# --- contact status (attribution) -------------------------------------

@app.get("/api/listings/{listing_id}/contact")
def api_contact_status(listing_id: str, user=Depends(require_user)):
    listing = _store.get_listing(listing_id)
    if listing is None:
        return JSONResponse(content={"error": "No such listing."},
                            status_code=404)
    return JSONResponse(content=contact_status.summarise(listing))


@app.post("/api/listings/{listing_id}/contact")
async def api_set_contact_status(listing_id: str, request: Request,
                                 user=Depends(require_user)):
    """Record a status transition, attributed to the signed-in user.

    The actor is taken from the SESSION, never from the request body. A
    caller cannot act on someone else's behalf, which is the property
    that makes the attribution trail worth anything.

    RE-APPROACH GATE
    ----------------
    Approaching a seller who has been approached before is refused with
    409 unless the caller passes {"confirm_reapproach": true}.

    This exists because un-approach (CONTACTED -> NEW) removed the
    structural guarantee that a contacted seller could never be
    re-alerted. This system messages farmers; a second unsolicited
    contact carries TCPA/DNC exposure and is a real harm to a real
    person. The gate makes the second approach a deliberate act by a
    named operator who has been shown who contacted them and when,
    rather than something that happens by misclick.

    The refusal carries the prior-contact detail so the client can show
    it. It is enforced HERE, on the server, not only in the browser —
    the Telegram path and any future caller hit the same gate.
    """
    payload = await request.json()

    if payload.get("state") == contact_status.CONTACTED:
        listing = _store.get_listing(listing_id)
        if listing is None:
            return JSONResponse(content={"error": "No such listing."},
                                status_code=404)
        warning = contact_status.prior_contact_warning(listing)
        if warning and not payload.get("confirm_reapproach"):
            return JSONResponse(
                content={"error": warning["message"],
                         "requires_confirmation": True,
                         "prior_contact": warning},
                status_code=409)

    try:
        entry = _store.record_contact_transition(
            listing_id,
            to_state=payload.get("state"),
            user=user,
            source=contact_status.SOURCE_DASHBOARD,
            note=payload.get("note"),
            # The store refuses a re-approach by default; the check
            # above has already shown this operator who was contacted
            # and when, so an explicit confirmation passes it through.
            allow_reapproach=bool(payload.get("confirm_reapproach")),
        )
    except contact_status.InvalidTransition as e:
        return JSONResponse(content={"error": str(e)}, status_code=409)
    return JSONResponse(content={"ok": True, "entry": entry})


@app.post("/api/listings/{listing_id}/unapproach")
def api_unapproach(listing_id: str, user=Depends(require_user)):
    """Reverse an approach: move CONTACTED back to NEW.

    Added at the client's request, alongside auto-archive-on-approach.
    Marking a lead approached now archives it, so an operator who
    clicked the wrong row needs one action that puts it back — this is
    that action, and store.record_contact_transition reverses the
    auto-archive in the same lock.

    The reversal is ATTRIBUTED and APPENDED, never erased: the history
    keeps the original CONTACTED entry and gains a CONTACTED->NEW entry
    naming whoever undid it. See contact_status.ALLOWED_TRANSITIONS for
    why this transition exists and what it costs.

    A listing archived by hand is NOT restored by this — only an archive
    this system applied on approach. Un-approaching is not a general
    unarchive; /api/listings/{id}/unarchive is.
    """
    try:
        entry = _store.record_contact_transition(
            listing_id,
            to_state=contact_status.NEW,
            user=user,
            source=contact_status.SOURCE_DASHBOARD,
            note="Un-approached from the dashboard.",
        )
    except contact_status.InvalidTransition as e:
        return JSONResponse(content={"error": str(e)}, status_code=409)
    return JSONResponse(content={"ok": True, "entry": entry})


@app.get("/media/listing/{listing_id}/{index}")
def api_listing_image(listing_id: str, index: int, user=Depends(require_user)):
    """Serve OUR copy of a listing photo.

    Nothing in the UI points at fbcdn any more. Those URLs are signed
    and expire in about four days, which is why every photo in the
    delivered store was broken: the browser was hotlinking a URL that
    had died weeks earlier, with no onerror handler, so it rendered as
    an empty box.

    This serves the bytes copied at scan time (image_cache). If we have
    no copy, it returns a JSON error naming WHY rather than a bare 404,
    so the caller can show the reason instead of a blank.

    Falling back to fetching the source URL on demand would be pointless
    here — if we have no copy, the signed URL that would have produced
    one has almost certainly expired too.
    """
    listing = _store.get_listing(listing_id)
    if listing is None:
        return JSONResponse(content={"error": "No such listing."},
                            status_code=404)

    state = image_cache.listing_image_state(listing)
    ids = state["ids"]
    if not ids or index < 0 or index >= len(ids):
        return JSONResponse(
            content={"error": state["message"] or "No photo available.",
                     "state": state["state"]},
            status_code=404)

    path = image_cache.path_for_id(ids[index])
    if not path or not os.path.exists(path):
        return JSONResponse(
            content={"error": "Photo copy is missing from storage.",
                     "state": image_cache.FETCH_FAILED},
            status_code=404)

    # Our own copies are immutable and content-addressed, so they can be
    # cached hard by the browser.
    #
    # nosniff + an inline Content-Disposition are belt and braces on top
    # of image_cache.ALLOWED_CONTENT_TYPES, which already refuses to
    # store anything but jpg/png/webp/gif (notably NOT svg, which is
    # script-bearing). Together they mean a stored file cannot be
    # content-sniffed into executing as HTML in our own origin, and the
    # filename a browser would save is our 40-hex cache id rather than
    # anything the source host chose.
    return FileResponse(path, headers={
        "Cache-Control": "public, max-age=604800, immutable",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition":
            'inline; filename="%s"' % os.path.basename(path),
    })


@app.post("/api/listings/{listing_id}/push_crm")
def api_push_crm(listing_id: str, user=Depends(require_manager)):
    """Manually push ANY listing to the CRM, from the dashboard button.

    Deliberately reuses crm_routing.push_to_crm — the same audited path a
    scan uses — instead of talking to Odoo directly, so suppression
    stamps (crm_push_suppressed), dedup (crm_pushed_at) and the origin
    trail all stay intact no matter what triggered the push.

    No score threshold is required — an operator can pick any listing.
    Changed from score-gated on 2026-08-08 at the operator's request:
    scans no longer auto-push (see pipeline.process_listing), so this is
    now the only path a listing reaches Odoo through.

    If the listing has no draft yet, one is generated here on demand via
    the real Drafter — which always runs drafting.validate_draft
    internally (falling back to the safe labelled template on any
    rejection) — so content rules are never bypassed, only deferred to
    push time instead of scan time.
    """
    listing = _store.get_listing(listing_id)
    if listing is None:
        return JSONResponse(content={"error": "No such listing."}, status_code=404)

    if listing.get("archived"):
        return JSONResponse(
            content={"error": "This listing is archived. Unarchive it first."},
            status_code=409)

    if not _odoo.is_configured:
        return JSONResponse(content={"error": "Odoo is not configured."},
                            status_code=409)

    score = listing.get("score") or 0
    reasons = listing.get("score_reasons", [])
    draft = listing.get("draft_at_alert")
    draft_source = listing.get("draft_source_at_alert")

    if not draft:
        import crm_routing
        draft, draft_source = crm_routing._draft(_drafter, listing, score, reasons)
        if not draft:
            return JSONResponse(
                content={"error": "Draft generation failed — see server log."},
                status_code=409)
        if not _store.is_alerted(listing_id):
            _store.mark_alerted(listing_id, score, draft, draft_source=draft_source)

    import crm_routing
    result = crm_routing.push_to_crm(listing, score, draft, _store, _odoo,
                                     entry_point="dashboard_manual")
    return JSONResponse(content={"ok": result in ("pushed", "already_pushed"),
                                 "result": result})


class ReasonBody(BaseModel):
    reason: str = ""


class BulkIdsBody(BaseModel):
    ids: list[str] = []
    reason: str = ""


@app.post("/api/listings/{listing_id}/archive")
def api_archive_listing(listing_id: str, body: ReasonBody = ReasonBody(),
                        user=Depends(require_manager)):
    """Soft-archive a listing: hidden from the workable list, can never
    alert or push to CRM again, until unarchived. Never deletes the
    record — see store.archive_listing.

    NO REASON IS REQUIRED. The 10-character minimum this endpoint used to
    enforce was removed at the client's request: archiving is a routine
    tidying action, not an operational setting change, and demanding a
    sentence for it made operators type filler. Who archived it and when
    are still recorded on every archive; `reason` is now accepted if sent
    and simply stored as null if not.

    `body` remains optional-but-typed rather than being deleted, so any
    caller still POSTing {"reason": "..."} keeps working.

    Fixed 2026-08-08: the body parameter was previously a bare `dict`,
    which FastAPI does not reliably parse as a JSON request body,
    producing a server error whose non-JSON response made the browser's
    resp.json() throw — surfacing to the operator as a misleading
    'Network error' instead of the real cause. A proper pydantic model
    (ReasonBody) fixes this.
    """
    reason = (body.reason or "").strip() or None
    ok = _store.archive_listing(listing_id, user, reason)
    if not ok:
        return JSONResponse(content={"error": "No such listing."}, status_code=404)
    return JSONResponse(content={"ok": True})


@app.post("/api/listings/{listing_id}/unarchive")
def api_unarchive_listing(listing_id: str, user=Depends(require_manager)):
    """Reverse api_archive_listing."""
    ok = _store.unarchive_listing(listing_id, user)
    if not ok:
        return JSONResponse(content={"error": "No such listing."}, status_code=404)
    return JSONResponse(content={"ok": True})


@app.delete("/api/listings/{listing_id}")
def api_delete_listing(listing_id: str, body: ReasonBody,
                       user=Depends(require_manager)):
    """Permanently delete one listing. Unlike archive, this is NOT
    reversible from the dashboard. A minimal record (id, title, who,
    when, why) is appended to data/deleted_listings_audit.json BEFORE
    the listing is removed, so there is still a trace of what existed
    and why it was removed — matching this codebase's general stance
    against silent, untraceable data loss — even though the full
    listing record itself is gone. Requires a reason."""
    reason = body.reason.strip()
    if len(reason) < 10:
        return JSONResponse(
            content={"error": "A reason of at least 10 characters is required."},
            status_code=400)
    ok = _store.delete_listing(listing_id, user, reason)
    if not ok:
        return JSONResponse(content={"error": "No such listing."}, status_code=404)
    return JSONResponse(content={"ok": True})


@app.post("/api/listings/bulk_delete")
def api_bulk_delete_listings(body: BulkIdsBody, user=Depends(require_manager)):
    """Permanently delete several listings at once. Same audit trail and
    same reason requirement as api_delete_listing, applied per listing."""
    reason = body.reason.strip()
    if len(reason) < 10:
        return JSONResponse(
            content={"error": "A reason of at least 10 characters is required."},
            status_code=400)
    if not body.ids:
        return JSONResponse(content={"error": "No listing ids given."},
                            status_code=400)
    deleted = []
    missing = []
    for listing_id in body.ids:
        if _store.delete_listing(listing_id, user, reason):
            deleted.append(listing_id)
        else:
            missing.append(listing_id)
    return JSONResponse(content={"ok": True, "deleted": deleted, "missing": missing})


def normalise_seller(name) -> str:
    """Canonical form of a seller name for comparison.

    Case-folded, with runs of whitespace collapsed, so "Bob's  Equipment"
    and "bob's equipment" are the same seller and a stray double space
    typed into the admin field does not silently stop matching.
    """
    if not name:
        return ""
    return " ".join(str(name).split()).casefold()


def _is_seller_excluded(listing: Dict, excluded_sellers_normalised) -> bool:
    """Is this listing's seller on the excluded list?

    IDENTITY ONLY. This deliberately does NOT search the description.
    The previous version did, with a bidirectional substring test:

        if excluded in seller_lower or seller_lower in excluded

    which meant excluding a seller called "Kyle" dropped every listing
    whose description merely mentioned "kyle", and the reversed arm made
    a short entry match almost everything. Exclusion is a statement about
    WHO posted a listing, so it is decided on the seller field alone and
    compared whole, never as a substring.

    `seller_name` is unpopulated on the delivered snapshot, so this
    correctly excludes nothing there rather than guessing from prose.
    """
    seller = normalise_seller(listing.get("seller_name"))
    if not seller:
        return False
    return seller in excluded_sellers_normalised


def _apply_seller_exclusion(listings):
    """Drop listings posted by an excluded seller.

    Applied at every point lead rows leave the server, so the filter can
    never again be live on one endpoint and absent from the one the UI
    actually loads.
    """
    excluded = admin_config.excluded_seller_names()
    if not excluded:
        return listings
    normalised = {normalise_seller(n) for n in excluded}
    normalised.discard("")
    if not normalised:
        return listings
    return [l for l in listings if not _is_seller_excluded(l, normalised)]


@app.get("/api/listings/workable")
def api_workable(user=Depends(require_user)):
    """Active listings nobody has acted on. The team's working list.
    Excludes any listings from sellers on the excluded list."""
    listings = _apply_seller_exclusion(_store.get_workable_listings())
    return JSONResponse(content={"count": len(listings), "listings": listings})

# Embedded sample data (fallback)
SAMPLE_DATA = [
    {
        "id": "sample1",
        "title": "John Deere 4450 Tractor",
        "price": 18500,
        "location": "Grand Island, NE",
        "description": "1985 John Deere 4450, 4200 hours, runs great.",
        "url": "https://facebook.com/marketplace/item/sample1",
        "first_seen": "2026-07-20T14:30:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 82,
        "score_reasons": ["Est. buyer's premium $925", "Equipment type: tractor", "Price dropped"],
        "price_history": [
            {"old_price": None, "new_price": 18500, "timestamp": "2026-07-20T14:30:00"},
            {"old_price": 18500, "new_price": 17500, "timestamp": "2026-07-21T10:00:00"}
        ],
        "draft_at_alert": "Nice John Deere 4450 — that's a solid deal at $18,500 vs market $32,500. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    },
    {
        "id": "sample2",
        "title": "Case IH 7120 Magnum",
        "price": 32000,
        "location": "Hastings, NE",
        "description": "1990 Case IH 7120, 5600 hours, 4x4.",
        "url": "https://facebook.com/marketplace/item/sample2",
        "first_seen": "2026-07-19T09:15:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 65,
        "score_reasons": ["Est. buyer's premium $1,600", "Equipment type: tractor", "No price drops"],
        "price_history": [
            {"old_price": None, "new_price": 32000, "timestamp": "2026-07-19T09:15:00"}
        ],
        "draft_at_alert": "Nice Case IH 7120 in Hastings. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    },
    {
        "id": "sample3",
        "title": "Kubota M7060",
        "price": 41500,
        "location": "Kearney, NE",
        "description": "2020 Kubota M7060, 320 hours, like new.",
        "url": "https://facebook.com/marketplace/item/sample3",
        "first_seen": "2026-07-18T16:45:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 91,
        "score_reasons": ["Est. buyer's premium $2,075", "Equipment type: tractor", "Price dropped"],
        "price_history": [
            {"old_price": None, "new_price": 45000, "timestamp": "2026-07-18T16:45:00"},
            {"old_price": 45000, "new_price": 41500, "timestamp": "2026-07-20T08:30:00"}
        ],
        "draft_at_alert": "Nice Kubota M7060 — that's a solid deal at $41,500 vs market $64,000. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    }
]

def _annotate_states(listings):
    """Attach an explicit reason to every valuation and photo.

    THE RULE THIS ENFORCES: no data-source failure reaches the browser as
    a null for the UI to render as an empty cell. Each listing leaves
    here carrying `valuation_state` and `image_state`, each of which
    names which situation applies and carries a sentence saying so.

    Computed server-side rather than in the browser because only the
    server knows whether IronValue is configured at all — the single
    most useful distinction for the operator, and one the client could
    never work out from a null.
    """
    configured = _ironvalue.is_configured
    for listing in listings:
        if not isinstance(listing, dict):
            continue
        listing["valuation_state"] = ironvalue_client.listing_valuation_state(
            listing, configured=configured)
        listing["image_state"] = image_cache.listing_image_state(listing)
        # Survives un-approach, because contact_history does. A lead
        # moved back to NEW still shows that this seller has been
        # messaged before — see contact_status.prior_contacts.
        listing["prior_contact"] = contact_status.prior_contact_warning(listing)
    return listings


@app.get("/data/listings.json")
def get_listings():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    # Seller exclusion belongs HERE, not only on
                    # /api/listings/workable. loadData() in the page below
                    # fetches these /data routes, and nothing in the UI
                    # calls workable at all — so the filter used to live
                    # solely on the endpoint nobody called, and an admin
                    # could exclude a seller and still see every listing
                    # they had posted, in the main table, on every poll.
                    data = _apply_seller_exclusion(data)
                    data = _annotate_states(data)
                return JSONResponse(content=data)
        except Exception as exc:
            return JSONResponse(content={"error": f"Unable to read cached listings: {exc}"}, status_code=500)

    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"error": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content=SAMPLE_DATA)

    return JSONResponse(content={"error": "No cached actual data yet. Call /data/refresh."}, status_code=404)

def _fetch_and_store(keyword: str = None, limit: int = None) -> dict:
    """Fetch listings and run them through the SAME pipeline main.py's CLI
    scan uses (in-market enforcement, content filters, store -> valuate ->
    score -> Telegram alert -> Odoo push), so the dashboard never drifts
    out of sync with the CLI scan again.

    `keyword`/`limit` are ignored — targeting comes from the persisted
    search config, and a missing or invalid config aborts the run.
    """
    # CREDENTIAL GATE, FIRST — same gate the CLI scan applies, before any
    # client is constructed and before a single billable request. Raises
    # MissingCredentialsError naming every offending key; callers surface
    # that message rather than retrying.
    credentials.enforce("dashboard scan")
    # STAGE GATE. Proves the configured entry stage exists on the live
    # instance, not merely that a number was typed into .env. Raises
    # OdooStageError; the caller surfaces the message.
    _odoo.assert_stage_ok()
    provider = ListingProvider()
    config = load_config()
    stats = run_fetch_and_score(
        provider, _store, _ironvalue, telegram=_telegram,
        stop_check=lambda: pause_event.is_set() or refresh_event.is_set(),
        # Without these a dashboard-triggered scan alerted on Telegram but
        # never created a single Odoo opportunity — the CRM push existed
        # only in main.py's CLI path. Same clients, same routing, both ways.
        odoo=_odoo, drafter=_drafter,
        config=config,
    )
    record_run_stats(stats, data_dir=DATA_DIR)
    return stats

def _record_success(stats) -> None:
    """Record a completed run. `stats` is the pipeline's yield dict."""
    stats = stats or {}
    with refresh_lock:
        REFRESH_STATE.update({
            "status": "idle",
            "message": "Refresh complete.",
            "last_success": datetime.utcnow().isoformat(),
            "record_count": stats.get("fetched", 0),
            # The four yield counts the client needs to see: paying for
            # `fetched` but only `in_market` is usable.
            "fetched": stats.get("fetched", 0),
            "in_market": stats.get("in_market", 0),
            "out_of_state": stats.get("out_of_state", 0),
            "unparseable_location": stats.get("unparseable_location", 0),
            "rejected_states": stats.get("rejected_states", {}),
            "next_refresh": None,
            "consecutive_failures": 0,
            "last_error": None,
        })


def _refresh_interval_seconds() -> int:
    """Poll cadence from the active config's run_frequency.

    Falls back to config.REFRESH_INTERVAL_MINUTES only when NO valid
    search config exists — in which case the worker is not going to scan
    anyway, it just needs a sane sleep before rechecking.
    """
    try:
        freq = load_config().run_frequency
    except InvalidSearchConfigError:
        return REFRESH_INTERVAL_MINUTES * 60
    return int(86400 / RUNS_PER_DAY[freq])


def _record_failure(exc: Exception) -> int:
    """Increment the consecutive-failure counter and surface a visible
    error state once it crosses FAILURE_THRESHOLD. Returns the new count."""
    with refresh_lock:
        count = REFRESH_STATE.get("consecutive_failures", 0) + 1
        REFRESH_STATE["consecutive_failures"] = count
        REFRESH_STATE["last_error"] = str(exc)[:200]
        if count >= FAILURE_THRESHOLD:
            REFRESH_STATE["status"] = "error"
            REFRESH_STATE["message"] = (
                f"Refresh failing — {count} consecutive failures. "
                f"Last error: {str(exc)[:120]}"
            )
        else:
            REFRESH_STATE["status"] = "idle"
            REFRESH_STATE["message"] = f"Fetch failed ({count}/{FAILURE_THRESHOLD}): {str(exc)[:100]}"
        return count


def _periodic_refresh_worker():
    while not refresh_event.is_set():
        refresh_interval = _refresh_interval_seconds()

        if pause_event.is_set():
            with refresh_lock:
                REFRESH_STATE["status"] = "paused"
                REFRESH_STATE["message"] = "Search paused."
            refresh_event.wait(5)
            continue

        # An absent/invalid config, or one switched off, must not scan —
        # and must say so rather than failing silently.
        try:
            cfg = load_config()
        except InvalidSearchConfigError as e:
            with refresh_lock:
                REFRESH_STATE["status"] = "unconfigured"
                REFRESH_STATE["message"] = f"No valid search configuration: {e}"
                REFRESH_STATE["last_error"] = str(e)[:200]
            _interruptible_wait(refresh_interval)
            continue

        if not cfg.enabled:
            with refresh_lock:
                REFRESH_STATE["status"] = "disabled"
                REFRESH_STATE["message"] = "Search is disabled in settings."
            _interruptible_wait(refresh_interval)
            continue

        print("[Scheduler] Running periodic Bright Data refresh...")
        with refresh_lock:
            REFRESH_STATE["status"] = "running"
            REFRESH_STATE["message"] = "Fetching fresh Bright Data snapshot..."
            REFRESH_STATE["last_run"] = datetime.utcnow().isoformat()

        try:
            stats = _fetch_and_store()
        except ScanAborted:
            # Clean pause during polling — not a failure, don't count it.
            print("[Scheduler] Refresh paused mid-fetch.")
            with refresh_lock:
                REFRESH_STATE["status"] = "paused"
                REFRESH_STATE["message"] = "Search paused."
            continue
        except Exception as e:
            count = _record_failure(e)
            record_run_error(str(e), data_dir=DATA_DIR)
            print(f"[Scheduler] Bright Data fetch failed ({count}): {e}")
            # Exponential backoff, capped, so a persistent outage doesn't
            # hammer the API every interval.
            backoff = refresh_interval * min(MAX_BACKOFF_MULTIPLIER, 2 ** (count - 1))
            _interruptible_wait(backoff)
            continue

        _record_success(stats)
        print(f"[Scheduler] Refresh complete: {stats.get('fetched', 0)} fetched, "
              f"{stats.get('in_market', 0)} in-market")
        _interruptible_wait(refresh_interval)

def _interruptible_wait(total_seconds: int, step: int = 5):
    """Wait in small steps so a pause or shutdown request takes effect
    within `step` seconds instead of blocking for the full interval."""
    elapsed = 0
    while elapsed < total_seconds:
        if refresh_event.is_set() or pause_event.is_set():
            return
        refresh_event.wait(min(step, total_seconds - elapsed))
        elapsed += step

def _start_background_refresh():
    global refresh_thread
    if refresh_thread is None or not refresh_thread.is_alive():
        refresh_event.clear()
        refresh_thread = threading.Thread(target=_periodic_refresh_worker, daemon=True)
        refresh_thread.start()
        print(f"[Dashboard] Background refresh thread started ({REFRESH_INTERVAL_MINUTES}-minute interval)")

def _refresh_worker(keyword: str = None, limit: int = None):
    try:
        stats = _fetch_and_store()
        _record_success(stats)
    except ScanAborted:
        with refresh_lock:
            REFRESH_STATE["status"] = "paused"
            REFRESH_STATE["message"] = "Search paused."
    except Exception as exc:
        _record_failure(exc)
        record_run_error(str(exc), data_dir=DATA_DIR)

@app.post("/data/refresh")
def refresh_listings(user=Depends(require_manager)):
    """Run now. Targeting comes from the saved config — this endpoint
    takes no search parameters, so a scan can never be triggered with
    values that were never validated."""
    # Checked here, before ListingProvider() is constructed. Constructing
    # it would also fail on a missing Bright Data key, but this route
    # would report it as a generic "unable to initialize" — losing the
    # name of the key that is actually missing, which is the only part
    # the operator needs.
    try:
        credentials.enforce("dashboard Run now")
    except MissingCredentialsError as e:
        return JSONResponse(
            content={"status": "unconfigured", "message": str(e),
                     "missing": [p["key"] for p in credentials.status()["problems"]],
                     "setup_url": "/setup"},
            status_code=400,
        )

    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        return JSONResponse(
            content={"status": "unconfigured", "message": str(e)}, status_code=400
        )

    if not config.enabled:
        return JSONResponse(
            content={"status": "disabled",
                     "message": "Search is disabled in Settings. Enable it to run a scan."},
            status_code=409,
        )

    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"status": "error", "message": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content={"status": "mock", "message": "Mock mode enabled."}, status_code=400)

    if pause_event.is_set():
        return JSONResponse(content={"status": "paused", "message": "Search is paused. Resume to refresh."}, status_code=409)

    with refresh_lock:
        if REFRESH_STATE["status"] == "running":
            return JSONResponse(content={"status": "running", "message": "Refresh already in progress."})
        REFRESH_STATE.update({"status": "running", "message": "Refresh started.", "last_run": datetime.utcnow().isoformat()})

    thread = threading.Thread(target=_refresh_worker, daemon=True)
    thread.start()
    return JSONResponse(content={"status": "started", "message": "Refresh job started."})

@app.post("/control/pause")
def pause_search(user=Depends(require_manager)):
    pause_event.set()
    with refresh_lock:
        REFRESH_STATE["status"] = "paused"
        REFRESH_STATE["message"] = "Search paused."
    return JSONResponse(content={"status": "paused"})

@app.post("/control/resume")
def resume_search(user=Depends(require_manager)):
    pause_event.clear()
    with refresh_lock:
        REFRESH_STATE["status"] = "idle"
        REFRESH_STATE["message"] = "Search resumed."
    return JSONResponse(content={"status": "resumed"})

@app.get("/control/status")
def control_status():
    return JSONResponse(content={"paused": pause_event.is_set()})

@app.get("/data/refresh_status")
def refresh_status():
    with refresh_lock:
        return JSONResponse(content=dict(REFRESH_STATE))

@app.get("/data/live_listings.json")
def get_live_listings():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    # Seller exclusion belongs HERE, not only on
                    # /api/listings/workable. loadData() in the page below
                    # fetches these /data routes, and nothing in the UI
                    # calls workable at all — so the filter used to live
                    # solely on the endpoint nobody called, and an admin
                    # could exclude a seller and still see every listing
                    # they had posted, in the main table, on every poll.
                    data = _apply_seller_exclusion(data)
                    data = _annotate_states(data)
                return JSONResponse(content=data)
        except Exception as exc:
            return JSONResponse(content={"error": f"Unable to read cached listings: {exc}"}, status_code=500)

    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"error": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content=SAMPLE_DATA)

    return JSONResponse(content={"error": "No cached actual data yet. Call /data/refresh."}, status_code=404)

# ---------------------------------------------------------------- settings

def _category_options():
    """Category keys plus human labels for the settings form."""
    return [{"key": k, "label": CATEGORY_LABELS[k]} for k in ALL_CATEGORIES]


@app.get("/api/config")
def api_get_config():
    """Current config + cost estimate. `configured: false` when none has
    been saved yet — the UI must show an empty form, never invented
    defaults that would look like real targeting."""
    try:
        config = load_config()
    except InvalidSearchConfigError as e:
        return JSONResponse(content={
            "configured": False,
            "error": str(e),
            "states": sorted(US_STATES.keys()),
            "run_frequencies": list(RUN_FREQUENCIES),
            "categories": _category_options(),
            "default_cost_per_record": DEFAULT_COST_PER_RECORD,
        })
    return JSONResponse(content={
        "configured": True,
        "config": config.to_dict(),
        "estimate": config.cost_estimate(),
        "states": sorted(US_STATES.keys()),
        "run_frequencies": list(RUN_FREQUENCIES),
        "categories": _category_options(),
        "default_cost_per_record": DEFAULT_COST_PER_RECORD,
    })


@app.post("/api/config")
async def api_save_config(request: Request, user=Depends(require_admin)):
    """Validate and persist. Invalid input never reaches disk, and the
    error names the offending field."""
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(content={"ok": False, "error": "Request body was not valid JSON."}, status_code=400)
    try:
        config = save_config(payload, data_dir=DATA_DIR)
    except InvalidSearchConfigError as e:
        return JSONResponse(content={"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse(content={
        "ok": True,
        "config": config.to_dict(),
        "estimate": config.cost_estimate(),
    })


@app.post("/api/config/estimate")
async def api_estimate(request: Request):
    """Live cost estimate for unsaved form values.

    Validates first: an estimate computed from invalid targeting would be
    a number that looks authoritative and means nothing.
    """
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(content={"ok": False, "error": "Request body was not valid JSON."}, status_code=400)
    try:
        config = SearchConfig.validated(payload)
    except InvalidSearchConfigError as e:
        return JSONResponse(content={"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse(content={"ok": True, "estimate": config.cost_estimate()})


@app.get("/api/premium")
def api_premium():
    """Current buyer's-premium terms, so the UI cannot drift from the
    server-side calculation that feeds Odoo's expected_revenue."""
    return JSONResponse(content={
        "rate": configured_rate(),
        "cap": configured_cap(),
        "description": describe(),
    })


@app.get("/api/runs")
def api_runs(user=Depends(require_manager)):
    """Last run + recent history, including the four yield counts."""
    last = last_run(data_dir=DATA_DIR)
    payload = {"last_run": last, "recent": recent_runs(limit=10, data_dir=DATA_DIR)}
    if last and last.get("fetched"):
        try:
            rate = load_config().cost_per_record
        except InvalidSearchConfigError:
            rate = DEFAULT_COST_PER_RECORD
        spend = last["fetched"] * rate
        usable = last.get("in_market", 0)
        payload["last_run_cost"] = {
            "spend": round(spend, 4),
            "in_market": usable,
            # The number that matters: they pay per fetched record but
            # only in-market ones are usable.
            "cost_per_usable_listing": round(spend / usable, 4) if usable else None,
        }
    with refresh_lock:
        payload["refresh_state"] = dict(REFRESH_STATE)
    return JSONResponse(content=payload)


@app.get("/api/setup")
def api_setup():
    """Credential status for the Setup page.

    RETURNS BOOLEANS AND GUIDANCE TEXT ONLY. No value from the
    environment is read into this response — not in full, not truncated,
    not masked. credentials.status() is written so that leaking one is
    not possible from here; do not add a field that carries a value, and
    do not add a "test the key" endpoint that echoes what it was given.
    """
    return JSONResponse(content=credentials.status())


@app.get("/api/setup/odoo_stages")
def api_setup_odoo_stages():
    """List the crm.stage records on the configured Odoo instance.

    This is the one place the operator can discover the id ODOO_STAGE_ID
    needs, without leaving the app. It requires the four Odoo credentials
    to already be present; when they are not, it says so rather than
    returning an empty list, because "no stages" and "could not ask" are
    different facts.

    Read-only: search_read on crm.stage. It creates nothing.
    """
    result = OdooClient().verify_stage()
    # verify_stage never raises and never returns a credential value.
    return JSONResponse(content=result)


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(user=Depends(require_admin)):
    """Admin only. It lists every credential slot and reads crm.stage off
    the live instance — configuration surface, not lead work."""
    return HTMLResponse(content=_page(SETUP_HTML, user))


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(user=Depends(require_admin)):
    """ADMIN ONLY, and refused rather than hidden.

    A non-admin who navigates here by URL gets 403. Not a redirect: a
    redirect to login tells them the page exists and implies they merely
    need to re-authenticate. Not a rendered page with greyed-out buttons
    either — that is presentation, and the values would still be in the
    HTML they were served.
    """
    return HTMLResponse(content=_page(SETTINGS_HTML, user))


@app.get("/", response_class=HTMLResponse)
async def dashboard(user=Depends(require_user)):
    html_content = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Tractor Tuesday · Dashboard</title>
    <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.0/css/all.min.css" />
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: 'Public Sans', system-ui, sans-serif;
            background: #ede7da;
            color: #1c1a16;
            min-height: 100vh;
            padding: 0 0 48px;
        }
        .tt-plate { font-family: 'Bebas Neue', sans-serif; letter-spacing: 0.04em; }
        .tt-row:hover { background: #f5f1e6 !important; }
        .tt-input, .tt-select {
            font-family: 'Public Sans', sans-serif;
            border: 1px solid #c9c0a6;
            background: #fbf9f1;
            border-radius: 3px;
            padding: 8px 10px;
            font-size: 13px;
            color: #1c1a16;
        }
        .tt-input:focus, .tt-select:focus { outline: none; border-color: #2f5d34; }
        .tt-btn {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            border-radius: 3px;
            cursor: pointer;
        }
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-thumb { background: #c9c0a6; border-radius: 4px; }
        .container { max-width: 1180px; margin: 0 auto; padding: 0 28px; }

        /* header plate */
        .header-plate {
            background: #211f1b;
            border-bottom: 4px solid #2f5d34;
            padding: 20px 28px;
        }
        .header-inner {
            max-width: 1180px;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 14px;
        }
        .header-brand {
            display: flex;
            align-items: center;
            gap: 14px;
        }
        .header-brand svg {
            width: 38px;
            height: 38px;
        }
        .header-brand .title {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 26px;
            color: #f5f2e8;
            line-height: 1;
        }
        .header-brand .sub {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #9c9483;
            margin-top: 3px;
            letter-spacing: 0.03em;
        }
        .live-badge {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            background: #2f5d34;
            color: #eaf2e7;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            font-weight: 600;
            padding: 5px 11px;
            border-radius: 3px;
            letter-spacing: 0.04em;
        }
        .live-badge .dot {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background: #8ce28a;
            display: inline-block;
        }
        .refresh-btn {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            background: #f5f2e8;
            color: #211f1b;
            border: 1px solid #f5f2e8;
            padding: 7px 13px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            border-radius: 3px;
            cursor: pointer;
        }
        .refresh-btn:active { transform: scale(0.97); }
        .refresh-status {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #9c9483;
            margin-left: 8px;
        }

        /* stats grid */
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 1px;
            background: #c9c0a6;
            border: 1px solid #c9c0a6;
            margin-top: 22px;
        }
        .stat-item {
            background: #fbf9f1;
            padding: 16px 20px;
            background-image: repeating-linear-gradient(90deg, transparent, transparent 7px, rgba(28,26,22,0.035) 7px, rgba(28,26,22,0.035) 8px);
            background-position: bottom;
            background-size: 100% 6px;
            background-repeat: no-repeat;
        }
        .stat-label {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            font-weight: 600;
            letter-spacing: 0.06em;
        }
        .stat-value {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 34px;
            margin-top: 2px;
        }

        /* controls */
        .controls {
            display: flex;
            gap: 10px;
            flex-wrap: wrap;
            align-items: center;
            margin: 18px 0;
            background: #fbf9f1;
            border: 1px solid #ddd6c4;
            padding: 12px 14px;
        }
        .search-wrap {
            position: relative;
            flex: 1 1 220px;
        }
        .search-wrap i {
            position: absolute;
            left: 10px;
            top: 50%;
            transform: translateY(-50%);
            color: #8c8672;
        }
        .search-wrap input {
            width: 100%;
            padding-left: 30px;
        }
        .status-toggle {
            display: flex;
            border: 1px solid #c9c0a6;
            border-radius: 3px;
            overflow: hidden;
        }
        .status-toggle button {
            padding: 8px 14px;
            border: none;
            border-right: 1px solid #c9c0a6;
            background: #fbf9f1;
            color: #3a362c;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            cursor: pointer;
        }
        .status-toggle button:last-child { border-right: none; }
        .status-toggle button.active {
            background: #211f1b;
            color: #f5f2e8;
        }

        /* table */
        .table-wrap {
            border: 1px solid #ddd6c4;
            background: #fbf9f1;
        }
        .table-header {
            display: grid;
            grid-template-columns: 100px 64px minmax(0, 2fr) 1fr 1fr 1fr 1fr 130px 128px 128px 200px;
            padding: 10px 16px;
            background: #f0ebdc;
            border-bottom: 1px solid #ddd6c4;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 600;
            color: #8c8672;
            letter-spacing: 0.05em;
        }
        .table-row {
            display: grid;
            grid-template-columns: 100px 64px minmax(0, 2fr) 1fr 1fr 1fr 1fr 130px 128px 128px 200px;
            padding: 12px 16px;
            border-bottom: 1px solid #eee9db;
            border-left: 4px solid #8c8672;
            cursor: pointer;
            align-items: center;
            transition: background 0.1s;
        }
        .table-row:last-child { border-bottom: none; }
        .table-row .id-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #8c8672;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            padding-right: 6px;
        }
        .table-row .equip-title {
            font-weight: 600;
            font-size: 13.5px;
        }
        .table-row .equip-detail {
            font-size: 11.5px;
            color: #8c8672;
            margin-top: 1px;
        }
        .table-row .equip-meta {
            display: flex;
            gap: 10px;
            font-size: 11px;
            color: #8c8672;
            margin-top: 3px;
        }
        .table-row .equip-meta i {
            width: 10px;
            margin-right: 2px;
        }
        .table-row .price-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            font-weight: 600;
        }
        /* Buyer's premium. Renamed from .value-col, which was left over
           from a deleted "estimated market value" column and no longer
           described what it holds. */
        .table-row .premium-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            color: #5a5647;
        }
        .table-row .ironvalue-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            color: #5a5647;
            cursor: help;
        }
        /* Equipment category. Renamed from .delta-col, left over from a
           deleted "delta vs estimated value" column. */
        .table-row .category-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            font-weight: 700;
        }

        /* A valuation we do not have is never blank — it renders as a
           short label saying which situation applies, with the full
           sentence on hover. See ironvalue_client.listing_valuation_state. */
        .missing-note {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.03em;
            padding: 2px 6px;
            border-radius: 3px;
            cursor: help;
            white-space: nowrap;
        }
        .missing-note.not_configured { background: #f6e2d4; color: #8c3222; }
        .missing-note.lookup_failed  { background: #f6e2d4; color: #8c3222; }
        .missing-note.insufficient_data { background: #efead9; color: #7a6a3a; }
        .missing-note.no_comparables { background: #efead9; color: #8c8672; }
        .missing-note.not_checked    { background: #eee9db; color: #8c8672; }
        .missing-note.blocked_url    { background: #efead9; color: #8c8672; }
        .missing-note.source_gone    { background: #efead9; color: #8c8672; }
        .missing-note.fetch_failed   { background: #f6e2d4; color: #8c3222; }
        .missing-note.not_fetched    { background: #eee9db; color: #8c8672; }
        .missing-note.no_source      { background: #eee9db; color: #8c8672; }
        .missing-note.not_an_image   { background: #f6e2d4; color: #8c3222; }

        /* Photo thumbnail in the row. Serves OUR copy via /media/listing;
           never fbcdn. */
        .table-row .photo-col {
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .row-thumb {
            width: 52px;
            height: 40px;
            object-fit: cover;
            border-radius: 3px;
            border: 1px solid #e0d9c4;
            background: #f3efe2;
        }
        .row-thumb-missing {
            width: 52px;
            height: 40px;
            border-radius: 3px;
            border: 1px dashed #c9c0a6;
            background: #f3efe2;
            color: #8c8672;
            font-size: 15px;
            display: flex;
            align-items: center;
            justify-content: center;
            cursor: help;
        }

        .table-row .status-badge {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 700;
            letter-spacing: 0.04em;
            padding: 3px 9px;
            border-radius: 3px;
            cursor: help;
        }
        /* The two lifecycle states, renamed for a non-technical reader.
           `active: true` in the data model means "we still believe this
           machine is for sale"; `active: false` means it is not. The
           class names keep the data-model words so the CSS still matches
           the field; only the LABELS changed. */
        .status-badge.active { background: #e4ede1; color: #2f5d34; }
        .status-badge.inactive { background: #efead9; color: #8c8672; }

        /* A lead whose seller has been approached before. Deliberately
           the loudest thing in the row: re-contacting the same farmer
           carries TCPA/DNC exposure. */
        .action-btn.reapproach-warn {
            background: #8c3222;
            border-color: #8c3222;
            color: #fbf9f1;
            font-weight: 700;
        }
        .prior-contact-panel {
            margin-top: 10px;
            padding: 12px 14px;
            border: 1px solid #8c3222;
            border-left-width: 4px;
            border-radius: 4px;
            background: #f9ece6;
            font-size: 12px;
            color: #5a2318;
            line-height: 1.65;
        }
        .prior-contact-panel b { color: #8c3222; }

        .state-legend {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            margin-top: 10px;
            line-height: 1.7;
        }
        .state-legend b { color: #5a5647; }

        .table-row .contact-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            color: #3a362c;
        }
        .table-row .contact-col.empty { color: #c9c0a6; }

        .action-col {
            display: flex;
            flex-direction: column;
            gap: 5px;
        }
        .action-btn {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            border-radius: 3px;
            border: 1px solid #c9c0a6;
            background: #fbf9f1;
            color: #3a362c;
            padding: 4px 8px;
            cursor: pointer;
            white-space: nowrap;
        }
        .action-btn:hover:not(:disabled) { background: #f0ebdc; }
        .action-btn:disabled { cursor: default; opacity: 0.75; }
        .action-btn-danger {
            border-color: #8a2f2f; color: #8a2f2f;
        }
        .action-btn-danger:hover:not(:disabled) {
            background: #f6e6e6;
        }
        .bulk-select-box {
            margin-right: 6px;
            vertical-align: middle;
        }
        .action-btn.approached-done {
            background: #e4ede1; border-color: #2f5d34; color: #2f5d34;
        }
        .action-btn.crm-done {
            background: #e4ede1; border-color: #2f5d34; color: #2f5d34;
        }
        .action-btn.crm-suppressed {
            background: #f3e1db; border-color: #8c3222; color: #8c3222;
        }

        /* toast notifications */
        .toast-stack {
            position: fixed;
            bottom: 20px;
            right: 20px;
            z-index: 999;
            display: flex;
            flex-direction: column;
            gap: 8px;
        }
        .toast {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            padding: 10px 16px;
            border-radius: 3px;
            color: #f5f2e8;
            background: #2f5d34;
            box-shadow: 0 2px 10px rgba(0,0,0,0.2);
            max-width: 320px;
        }
        .toast.error { background: #8c3222; }

        .empty-state {
            padding: 40px 16px;
            text-align: center;
            color: #8c8672;
            font-size: 13px;
        }

        /* drawer */
        .drawer-overlay {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(20, 18, 14, 0.45);
            z-index: 40;
        }
        .drawer-overlay.open { display: block; }
        .drawer {
            position: fixed;
            top: 0;
            right: -420px;
            width: min(420px, 100vw);
            height: 100%;
            background: #fbf9f1;
            border-left: 1px solid #c9c0a6;
            z-index: 41;
            overflow-y: auto;
            padding: 22px 24px 40px;
            transition: right 0.25s ease;
        }
        .drawer.open { right: 0; }
        .drawer .drawer-close {
            background: none;
            border: none;
            cursor: pointer;
            color: #8c8672;
            font-size: 18px;
        }
        .drawer .drawer-header {
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
        }
        .drawer .wo-id {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            letter-spacing: 0.05em;
        }
        .drawer .brand-label {
            display: inline-block;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 700;
            letter-spacing: 0.04em;
            margin-bottom: 4px;
        }
        .drawer .title-large {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 26px;
        }
        .drawer .drawer-thumb {
            display: block;
            width: 100%;
            max-height: 220px;
            object-fit: cover;
            border-radius: 4px;
            margin-top: 10px;
            cursor: zoom-in;
            border: 1px solid #ddd6c4;
        }
        /* Secondary photos. Previously every photo but the first was
           discarded at capture; image_cache now keeps up to 6. */
        .drawer .gallery-strip {
            display: flex;
            gap: 6px;
            margin-top: 6px;
            overflow-x: auto;
            padding-bottom: 4px;
        }
        .drawer .gallery-thumb {
            width: 72px;
            height: 56px;
            object-fit: cover;
            border-radius: 3px;
            border: 1px solid #ddd6c4;
            cursor: zoom-in;
            flex: 0 0 auto;
        }
        .drawer .drawer-photo-missing {
            margin-top: 10px;
            padding: 14px;
            border: 1px dashed #c9c0a6;
            border-radius: 4px;
            background: #f7f4e9;
            font-size: 12px;
            color: #5a5647;
            line-height: 1.6;
        }
        .drawer .drawer-photo-missing .missing-note {
            display: inline-block;
            margin-bottom: 6px;
        }
        .drawer .listing-link {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            margin-top: 10px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            color: #2f5d34;
            text-decoration: none;
        }
        .drawer .listing-link:hover { text-decoration: underline; }
        .lightbox-overlay {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(10, 9, 6, 0.85);
            z-index: 60;
            align-items: center;
            justify-content: center;
            cursor: zoom-out;
        }
        .lightbox-overlay.open { display: flex; }
        .lightbox-overlay img {
            max-width: 90vw;
            max-height: 90vh;
            border-radius: 4px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.5);
        }
        .drawer .sub-detail {
            font-size: 12.5px;
            color: #8c8672;
            margin-top: 2px;
        }
        .drawer .section-title {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            letter-spacing: 0.05em;
            border-bottom: 1px solid #ddd6c4;
            padding-bottom: 6px;
            margin-bottom: 8px;
        }
        .drawer .inspection-item {
            display: flex;
            gap: 8px;
            font-size: 13px;
            padding: 5px 0;
        }
        .drawer .inspection-item i {
            margin-top: 2px;
            flex-shrink: 0;
            color: #2f5d34;
        }
        .drawer .history-item {
            display: flex;
            justify-content: space-between;
            font-size: 13px;
            padding: 5px 0;
            font-family: 'IBM Plex Mono', monospace;
        }
        .drawer .history-item .note { color: #8c8672; }
        .drawer .draft-box {
            background: #f0ebdc;
            border: 1px solid #ddd6c4;
            border-radius: 3px;
            padding: 12px 14px;
            font-size: 13px;
            line-height: 1.55;
            font-family: 'IBM Plex Mono', monospace;
            white-space: pre-wrap;
        }
        .drawer .copy-btn {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11.5px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            color: #3a362c;
            background: #efead9;
            border: 1px solid #c9c0a6;
            border-radius: 3px;
            padding: 6px 12px;
            cursor: pointer;
            transition: 0.1s;
        }
        .drawer .copy-btn.copied {
            color: #2f5d34;
            background: #e4ede1;
            border-color: #2f5d34;
        }
        .drawer .copy-btn i { font-size: 12px; }

        /* gauge inline */
        .gauge-wrap {
            display: flex;
            align-items: center;
            gap: 8px;
        }
        .gauge-wrap .score-number {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 20px;
            font-weight: 800;
            line-height: 1;
        }
        .gauge-wrap .score-label {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 9.5px;
            font-weight: 700;
            letter-spacing: 0.06em;
            padding: 1px 7px;
            border-radius: 3px;
            text-transform: uppercase;
            white-space: nowrap;
        }

        @media (max-width: 640px) {
            .container { padding: 0 16px; }
            .header-inner { flex-direction: column; align-items: stretch; }
            .table-header, .table-row {
                grid-template-columns: 60px 56px 1fr 1fr 1fr 1fr 1fr 100px 90px 110px 150px;
                font-size: 10px;
                padding: 8px 10px;
            }
            .table-row .equip-meta { flex-wrap: wrap; }
            .drawer { width: 100%; padding: 16px; }
            .stats-grid { grid-template-columns: 1fr 1fr; }
        }
    __IDENTITY_CSS__
    </style>
</head>
<body>

<div class="header-plate">
    <div class="header-inner">
        <div class="header-brand">
            <svg viewBox="0 0 38 38" fill="none">
                <rect x="1" y="1" width="36" height="36" rx="3" stroke="#7FA377" stroke-width="1.5" />
                <circle cx="12" cy="26" r="6.5" stroke="#EFEAD9" stroke-width="2" />
                <circle cx="27" cy="27.5" r="4" stroke="#EFEAD9" stroke-width="2" />
                <path d="M8 20 L11 12 L20 12 L22 17 L27 17" stroke="#EFEAD9" stroke-width="2" fill="none" stroke-linejoin="round" />
                <path d="M20 12 L20 17" stroke="#EFEAD9" stroke-width="2" />
            </svg>
            <div>
                <div class="title">TRACTOR TUESDAY</div>
                <div class="sub">MARKETPLACE DEAL SCANNER — FACEBOOK MARKETPLACE</div>
            </div>
        </div>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span class="live-badge">
                <span class="dot"></span> LIVE
            </span>
            <span id="refreshStatus" class="refresh-status">Ready</span>
            <button class="refresh-btn" id="pauseBtn" onclick="togglePause()">
                <i class="fas fa-pause" id="pauseIcon"></i> <span id="pauseLabel">PAUSE</span>
            </button>
            <button class="refresh-btn" onclick="refreshData()">
                <i class="fas fa-sync-alt" id="refreshIcon"></i> REFRESH
            </button>
            __ADMIN_NAV__
            __IDENTITY__
        </div>
    </div>
</div>

<div class="container">
    <!-- first-run: no search config saved yet. Not an error state — the
         system is working as designed, it just has not been told what to
         look for. -->
    <div id="setupNotice" style="display:none; background:#f7f0d8; border:1px solid #d9c98a;
         border-radius:4px; padding:20px 22px; margin-bottom:20px;">
        <div style="font-family:'Bebas Neue',sans-serif; font-size:22px; letter-spacing:.04em;
             color:#6b5a1e; margin-bottom:8px;">Set up your search</div>
        <div style="font-size:14px; color:#5d5647; line-height:1.6; margin-bottom:14px;">
            This system has not been told what to look for yet, so it has not run any scans.
            Choose your search area, keywords and price range, and it will start finding listings.
            <br><br>
            Nothing is pre-filled on purpose &mdash; a search nobody chose would look exactly
            like one you did.
        </div>
        __SETUP_CTA__
    </div>

    <!-- stats -->
    <div class="stats-grid" id="statsGrid"></div>

    <!-- controls -->
    <div class="controls">
        <div class="search-wrap">
            <i class="fas fa-search"></i>
            <input class="tt-input" id="searchInput" placeholder="Search title, brand, or location" oninput="filterTable()" />
        </div>
        <select class="tt-select" id="scoreFilter" onchange="filterTable()">
            <option value="0">Any score</option>
            <option value="50">Score 50+</option>
            <option value="65">Score 65+</option>
            <option value="80">Score 80+</option>
        </select>
        <div class="search-wrap" style="flex: 1 1 220px;">
            <i class="fas fa-ban"></i>
            <input class="tt-input" id="excludeIdsInput"
                   placeholder="Exclude listing IDs (comma-separated)"
                   oninput="filterTable()" title="Hide specific listings from this view without deleting them." />
        </div>
        <div class="status-toggle" id="statusToggle">
            <button class="active" data-status="all" onclick="setStatusFilter('all')">All</button>
            <button data-status="active" onclick="setStatusFilter('active')"
                    title="The seller's listing is still up, so the machine is believed to be for sale.">Still for sale</button>
            <button data-status="inactive" onclick="setStatusFilter('inactive')"
                    title="The seller marked it sold, or the listing has not been seen for 60 days.">Sold or removed</button>
            <button data-status="archived" onclick="setStatusFilter('archived')"
                    title="You put this lead aside. It stays here and can be restored at any time.">Put aside</button>
        </div>
        <button class="action-btn" id="bulkDeleteBtn" style="display:none;"
                onclick="bulkDeleteSelected()">DELETE SELECTED (<span id="bulkDeleteCount">0</span>)</button>
    </div>

    <!-- table -->
    <div class="table-wrap">
        <div class="table-header">
            <div>ID</div>
            <div>PHOTO</div>
            <div>EQUIPMENT</div>
            <div>LISTED</div>
            <div>EST. PREMIUM</div>
            <div>IRONVALUE</div>
            <div>CATEGORY</div>
            <div>CONTACT</div>
            <div>SCORE</div>
            <div>AVAILABILITY</div>
            <div>ACTIONS</div>
        </div>
        <div id="tableBody">
            <div class="empty-state">Loading listings...</div>
        </div>
    </div>

    <div class="toast-stack" id="toastStack"></div>

    <!-- The two lifecycle states, spelled out. They used to read
         ACTIVE/INACTIVE, which says nothing to someone who has not read
         the data model. -->
    <div class="state-legend">
        <b>STILL FOR SALE</b> — the seller's listing is still up, so the machine is believed to be available. Worth approaching.<br>
        <b>SOLD OR REMOVED</b> — the seller marked it sold, or nobody has seen the listing for 60 days. Not worth approaching.<br>
        <b>PUT ASIDE</b> — you archived this lead. It is hidden from the working list, never deleted, and can be restored at any time.
    </div>

    <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:#8c8672;text-align:center;margin-top:18px;letter-spacing:0.03em;">
        DATA FROM CACHED LISTINGS — <span id="recordCount">0</span> RECORDS SHOWN
    </div>
</div>

<!-- Drawer -->
<div class="drawer-overlay" id="drawerOverlay" onclick="closeDrawer()"></div>
<div class="drawer" id="drawer">
    <div class="drawer-header">
        <div class="wo-id" id="drawerId">WORK ORDER · —</div>
        <button class="drawer-close" onclick="closeDrawer()"><i class="fas fa-times"></i></button>
    </div>
    <div id="drawerContent"></div>
</div>

<!-- Image lightbox -->
<div class="lightbox-overlay" id="lightboxOverlay" onclick="closeImageLightbox()">
    <img id="lightboxImage" src="" alt="Listing photo (full size)" />
</div>

<script>
// ----- BRAND COLORS -----
// Keys are the canonical brand names the backend parser emits,
// so the color/label the UI shows always matches the brand actually used
// to value the machine.
const BRANDS = {
    "John Deere": "#367C2B",
    "Case IH": "#A6192E",
    "International Harvester": "#B01E23",
    "Kubota": "#E4720C",
    "New Holland": "#003DA5",
    "Massey Ferguson": "#8A1538",
    "Ford": "#00529B",
    "Fendt": "#1A7A3D",
    "CLAAS": "#2E6E3A",
    "AGCO": "#C8102E",
    "Versatile": "#D9622B",
    "Buhler": "#8A6414",
    "Steyr": "#B5121B",
    "Zetor": "#1D4E89",
    "SAME": "#6A4E9C",
    "Deutz-Fahr": "#2F6F2F"
};

// Read the brand parsed from the listing's own title/description.
// instead of re-guessing from the title with substring matching. Returns
// null when no brand could be identified in the seller's text.
// Buyer's premium, mirroring premium.py: a percentage of the asking
// price, capped. Terms are surfaced by /api/premium so this cannot drift
// from the server-side calculation used for Odoo's expected_revenue.
let PREMIUM_TERMS = {rate: 0.05, cap: 7500};
function premiumOf(price) {
    if (!price || price <= 0) return null;   // unknown, not zero
    const p = price * PREMIUM_TERMS.rate;
    return PREMIUM_TERMS.cap ? Math.min(p, PREMIUM_TERMS.cap) : p;
}

function brandOf(l) {
    return (l && l.make) ? l.make : null;
}

// ----- Fix 4: phone-number extraction (display only) -----
// Scans the listing's description for a phone number. This is purely a
// presentational convenience for the dashboard — it never writes back to
// `description`, and it is not wired into `drafting.py`'s outreach
// messages, which have their own, separately validated content rules.
//
// STRICTNESS IS THE POINT. The first version of this matched loose digit
// runs and was wrong on 4 of the 8 numbers it found across the 431 real
// listings: it welded a ZIP code to the following line (ZIP 76135 then
// a newline then 817-237, for a listing whose real number was
// 817-237-6641), returned an
// 8-digit stock number as a phone, and truncated 10-digit numbers to 9.
// A rep dialling a number we invented is worse than a rep seeing no
// number at all, so every rule below fails closed.
//
//   * Separators are space, dot, hyphen and asterisk ONLY — the class
//     excludes newlines, so a match can never span two lines and join
//     a postcode to the number beneath it. Asterisk is in the list
//     because sellers routinely obfuscate a number as 260*432*9438 to
//     get it past Facebook's filter; it is still held to every rule
//     below, so it cannot loosen what counts as a valid number.
//   * Exactly 10 digits, or 11 with a leading country code 1. Not
//     "7 or more".
//   * Must not sit inside a longer digit run: a digit either side
//     disqualifies it, which is what kills the 8-digit stock numbers.
//   * Must be structurally valid NANP — area code and exchange both
//     start 2-9, neither is an N11 service code (911, 411, 211...),
//     and the 555-01xx fictional range is rejected.
const PHONE_CANDIDATE = /(?:\\+?1[ .\\-*]?)?(?:\\(\\d{3}\\)|\\d{3})[ .\\-*]?\\d{3}[ .\\-*]?\\d{4}/g;

function isValidNanp(digits) {
    if (digits.length === 11 && digits[0] === '1') digits = digits.slice(1);
    if (digits.length !== 10) return null;
    const npa = digits.slice(0, 3);      // area code
    const nxx = digits.slice(3, 6);      // exchange
    const line = digits.slice(6);
    if (npa[0] < '2' || nxx[0] < '2') return null;      // both start 2-9
    if (npa.slice(1) === '11') return null;             // N11 service code
    if (nxx.slice(1) === '11') return null;
    if (nxx === '555' && line.slice(0, 2) === '01') return null;  // fictional
    return digits;
}

// Sellers put the number wherever they like — "John Deere 1025R. TLB.
// 817-237-6641" carries it in the TITLE and nowhere else. Both fields
// are searched, title first, because a number in the title was typed
// there deliberately as the contact route. Same validation either way.
function extractPhoneFrom(listing) {
    if (!listing) return null;
    return extractPhone(listing.title) || extractPhone(listing.description);
}

function extractPhone(text) {
    if (!text) return null;
    PHONE_CANDIDATE.lastIndex = 0;
    let m;
    while ((m = PHONE_CANDIDATE.exec(text)) !== null) {
        const before = m.index > 0 ? text[m.index - 1] : '';
        const after = text[m.index + m[0].length] || '';
        // Adjacent digits mean we have grabbed the middle of a longer
        // number (a VIN, a stock number, a ZIP run). Not a phone.
        if (/\\d/.test(before) || /\\d/.test(after)) continue;
        const digits = isValidNanp(m[0].replace(/\\D/g, ''));
        if (!digits) continue;
        // One canonical display form, so the column does not show four
        // different punctuations of the same thing.
        return '(' + digits.slice(0, 3) + ') ' + digits.slice(3, 6) + '-' + digits.slice(6);
    }
    return null;
}

// ----- toast notifications -----
function showToast(message, isError) {
    const stack = document.getElementById('toastStack');
    if (!stack) return;
    const el = document.createElement('div');
    el.className = 'toast' + (isError ? ' error' : '');
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => el.remove(), 4000);
}

// ----- Archive / unarchive -----
// Soft-archive only — never deletes the record. See store.archive_listing.
async function archiveListing(id, evt) {
    if (evt) evt.stopPropagation();
    const btn = evt ? evt.currentTarget : null;
    const isArchived = btn && btn.dataset.archived === 'true';
    if (!isArchived) {
        // No reason is asked for. The 10-character prompt that used to
        // block this action was removed at the client's request —
        // putting a lead aside is routine, and demanding a sentence for
        // it only produced filler text. Who did it and when are still
        // recorded server-side on every archive.
        if (btn) { btn.disabled = true; btn.textContent = 'PUTTING ASIDE…'; }
        try {
            const resp = await fetch(`/api/listings/${encodeURIComponent(id)}/archive`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({})
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data.error || 'Could not put this lead aside.', true);
                if (btn) { btn.disabled = false; btn.textContent = 'PUT ASIDE'; }
                return;
            }
            const l = listings.find(item => item.id === id);
            if (l) l.archived = true;
            showToast('Lead put aside.');
            renderTable();
        } catch (e) {
            showToast('Network error putting this lead aside.', true);
            if (btn) { btn.disabled = false; btn.textContent = 'PUT ASIDE'; }
        }
    } else {
        if (btn) { btn.disabled = true; btn.textContent = 'RESTORING…'; }
        try {
            const resp = await fetch(`/api/listings/${encodeURIComponent(id)}/unarchive`, {
                method: 'POST'
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data.error || 'Could not restore this lead.', true);
                if (btn) { btn.disabled = false; btn.textContent = 'RESTORE'; }
                return;
            }
            const l = listings.find(item => item.id === id);
            if (l) l.archived = false;
            showToast('Lead restored to the working list.');
            renderTable();
        } catch (e) {
            showToast('Network error restoring this lead.', true);
            if (btn) { btn.disabled = false; btn.textContent = 'RESTORE'; }
        }
    }
}

// ----- Delete (permanent) -----
async function deleteListing(id, evt) {
    if (evt) evt.stopPropagation();
    const l = listings.find(item => item.id === id);
    const label = l ? (l.title || id) : id;
    const reason = prompt(
        `Permanently delete "${label}"? This cannot be undone from the dashboard.\n` +
        `Reason (10+ characters):`);
    if (!reason || reason.trim().length < 10) {
        if (reason !== null) showToast('Reason must be at least 10 characters.', true);
        return;
    }
    try {
        const resp = await fetch(`/api/listings/${encodeURIComponent(id)}`, {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: reason.trim() })
        });
        const data = await resp.json();
        if (!resp.ok) {
            showToast(data.error || 'Could not delete listing.', true);
            return;
        }
        listings = listings.filter(item => item.id !== id);
        selectedForBulkDelete.delete(String(id));
        showToast('Listing deleted.');
        renderTable();
        renderStats();
        updateBulkDeleteButton();
    } catch (e) {
        showToast('Network error deleting listing.', true);
    }
}

// ----- Bulk delete -----
function onBulkSelectChange() {
    selectedForBulkDelete = new Set(
        Array.from(document.querySelectorAll('.bulk-select-box:checked'))
            .map(cb => cb.dataset.id)
    );
    updateBulkDeleteButton();
}

function updateBulkDeleteButton() {
    const btn = document.getElementById('bulkDeleteBtn');
    const count = document.getElementById('bulkDeleteCount');
    count.textContent = selectedForBulkDelete.size;
    btn.style.display = selectedForBulkDelete.size > 0 ? '' : 'none';
}

async function bulkDeleteSelected() {
    const ids = Array.from(selectedForBulkDelete);
    if (ids.length === 0) return;
    const reason = prompt(
        `Permanently delete ${ids.length} listing(s)? This cannot be undone from the dashboard.\n` +
        `Reason (10+ characters):`);
    if (!reason || reason.trim().length < 10) {
        if (reason !== null) showToast('Reason must be at least 10 characters.', true);
        return;
    }
    try {
        const resp = await fetch('/api/listings/bulk_delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids, reason: reason.trim() })
        });
        const data = await resp.json();
        if (!resp.ok) {
            showToast(data.error || 'Could not delete listings.', true);
            return;
        }
        listings = listings.filter(item => !data.deleted.includes(item.id));
        selectedForBulkDelete.clear();
        showToast(`${data.deleted.length} listing(s) deleted.` +
                  (data.missing.length ? ` ${data.missing.length} were already gone.` : ''));
        renderTable();
        renderStats();
        updateBulkDeleteButton();
    } catch (e) {
        showToast('Network error deleting listings.', true);
    }
}


async function markApproached(id, evt, confirmReapproach) {
    if (evt) evt.stopPropagation();
    const btn = evt ? evt.currentTarget : null;
    try {
        const resp = await fetch(`/api/listings/${encodeURIComponent(id)}/contact`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                state: 'CONTACTED',
                confirm_reapproach: !!confirmReapproach
            })
        });
        const data = await resp.json();
        // RE-APPROACH GATE. The server refuses a second approach on a
        // seller who has been contacted before until an operator
        // confirms it, and hands back who contacted them and when.
        //
        // This is not a UX nicety. Un-approach lets a lead return to
        // NEW, so nothing else stops the same farmer being messaged
        // twice, and a second unsolicited contact carries TCPA/DNC
        // exposure. The operator has to see the prior contact and
        // decide, by name.
        if (resp.status === 409 && data.requires_confirmation) {
            const p = data.prior_contact || {};
            const first = p.first || {};
            const recent = p.most_recent || {};
            const lines = [
                `⚠️  THIS SELLER HAS ALREADY BEEN APPROACHED.`,
                ``,
                `Approached ${p.times_contacted || 1} time(s).`,
                `First:       ${first.by || 'unknown'} on ${fmtWhen(first.at)}${first.via ? ' (via ' + first.via + ')' : ''}`,
            ];
            if (p.times_contacted > 1) {
                lines.push(`Most recent: ${recent.by || 'unknown'} on ${fmtWhen(recent.at)}${recent.via ? ' (via ' + recent.via + ')' : ''}`);
            }
            lines.push(
                ``,
                `Contacting the same person again may breach TCPA/DNC rules.`,
                `Only continue if this is genuinely a different conversation.`,
                ``,
                `Approach this seller again?`
            );
            if (!confirm(lines.join(String.fromCharCode(10)))) {
                showToast('Not approached. The earlier contact stands.');
                return;
            }
            return markApproached(id, null, true);
        }
        if (!resp.ok) {
            showToast(data.error || 'Could not mark as approached.', true);
            return;
        }
        const l = listings.find(item => item.id === id);
        // Marking approached now ALSO archives the lead server-side
        // (store.record_contact_transition), so the local copy has to
        // reflect both or the row stays in the working list until the
        // next poll.
        if (l) {
            l.contact_status = 'CONTACTED';
            l.archived = true;
            l.active = false;
            l.auto_archived_on_approach = true;
        }
        showToast('Marked as approached and put aside.');
        renderTable();
    } catch (e) {
        showToast('Network error marking as approached.', true);
    }
}

// ----- Un-approach -----
// Reverses markApproached, including the archive it triggered. The
// history is NOT erased: the server appends a CONTACTED->NEW entry
// naming who reversed it. See contact_status.ALLOWED_TRANSITIONS.
async function unapproachListing(id, evt) {
    if (evt) evt.stopPropagation();
    const btn = evt ? evt.currentTarget : null;
    if (btn) { btn.disabled = true; btn.textContent = 'UNDOING…'; }
    try {
        const resp = await fetch(`/api/listings/${encodeURIComponent(id)}/unapproach`, {
            method: 'POST'
        });
        const data = await resp.json();
        if (!resp.ok) {
            showToast(data.error || 'Could not un-approach this lead.', true);
            if (btn) { btn.disabled = false; btn.textContent = 'UN-APPROACH'; }
            return;
        }
        const l = listings.find(item => item.id === id);
        if (l) {
            l.contact_status = 'NEW';
            // Only an auto-archive is reversed; a manual archive stands.
            if (l.auto_archived_on_approach) {
                l.archived = false;
                l.auto_archived_on_approach = false;
            }
        }
        // Say plainly what un-approaching does NOT undo. The lead comes
        // back; the fact that a human messaged this farmer does not go
        // away, and the next approach will warn about it.
        showToast('Un-approached — back in the working list. The seller '
                  + 'still counts as contacted, and approaching again will warn you.');
        renderTable();
    } catch (e) {
        showToast('Network error un-approaching this lead.', true);
        if (btn) { btn.disabled = false; btn.textContent = 'UN-APPROACH'; }
    }
}

// ----- Fix 2: send to CRM -----
// Reuses the same audited push path a scan uses (crm_routing.push_to_crm
// via /api/listings/{id}/push_crm) rather than posting straight to Odoo
// from the browser, so suppression stamps, dedup and the origin trail
// stay intact regardless of what triggered the push.
async function sendToCrm(id, evt) {
    if (evt) evt.stopPropagation();
    const btn = evt ? evt.currentTarget : null;
    if (btn) { btn.disabled = true; btn.textContent = 'SENDING…'; }
    try {
        const resp = await fetch(`/api/listings/${encodeURIComponent(id)}/push_crm`, {
            method: 'POST'
        });
        const data = await resp.json();
        if (!resp.ok) {
            showToast(data.error || 'Could not send to CRM.', true);
            if (btn) { btn.disabled = false; btn.textContent = 'SEND TO CRM'; }
            return;
        }
        if (data.result === 'pushed') {
            showToast('Sent to CRM.');
            if (btn) { btn.textContent = 'IN CRM ✓'; btn.classList.add('crm-done'); }
        } else if (data.result === 'already_pushed') {
            showToast('Already in the CRM.');
            if (btn) { btn.textContent = 'IN CRM ✓'; btn.classList.add('crm-done'); btn.disabled = true; }
        } else if (data.result === 'suppressed') {
            showToast('CRM push is suppressed for this listing.', true);
            if (btn) { btn.textContent = 'SUPPRESSED'; btn.classList.add('crm-suppressed'); }
        } else {
            showToast('CRM push failed — it will retry on the next scan.', true);
            if (btn) { btn.disabled = false; btn.textContent = 'SEND TO CRM'; }
        }
    } catch (e) {
        showToast('Network error sending to CRM.', true);
        if (btn) { btn.disabled = false; btn.textContent = 'SEND TO CRM'; }
    }
}

// ----- HELPER FUNCTIONS -----
function currency(n) {
    if (n === undefined || n === null) return '—';
    return '$' + Math.round(n).toLocaleString();
}

// Listing text is scraped from Facebook and goes into title="..."
// attributes below; quote it so a description containing a quote mark
// cannot break out of the attribute.
function escapeAttr(s) {
    return String(s === undefined || s === null ? '' : s)
        .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function fmtWhen(iso) {
    if (!iso) return 'an unrecorded date';
    const d = new Date(iso);
    return isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
}

// Short labels for the reason a valuation is absent. The full sentence
// is on hover; these have to fit a table cell. Keys match
// ironvalue_client's status constants.
const VALUATION_LABELS = {
    not_configured:    'NOT CONFIGURED',
    insufficient_data: 'NEED MAKE/MODEL/YEAR',
    no_comparables:    'NO COMPARABLES',
    lookup_failed:     'LOOKUP FAILED',
    not_checked:       'NOT CHECKED',
};

// Same idea for photos.
const IMAGE_LABELS = {
    blocked_url:  'PHOTO BLOCKED',
    source_gone:  'PHOTO EXPIRED',
    fetch_failed: 'PHOTO FAILED',
    not_an_image: 'BAD PHOTO',
    no_source:    'NO PHOTO',
    not_fetched:  'NOT COPIED YET',
};

// Thumbnail for a table row. Always renders something: either our own
// copy of the photo, or a marker whose tooltip says why there isn't one.
// Never an empty cell, and never a fbcdn URL — those expire in ~4 days
// and every one in the delivered store was already dead.
function rowThumb(l) {
    const st = l.image_state || {};
    if (st.state === 'cached' && (st.ids || []).length) {
        return `<img class="row-thumb" loading="lazy"
                     src="/media/listing/${encodeURIComponent(l.id)}/0"
                     alt="Listing photo"
                     onerror="onThumbError(this)" />`;
    }
    const label = IMAGE_LABELS[st.state] || 'NO PHOTO';
    return `<div class="row-thumb-missing" title="${escapeAttr(st.message || label)}">
                <i class="fas fa-image-slash"></i><span style="font-size:9px;">✕</span>
            </div>`;
}

// A cached copy that fails to load anyway (deleted from storage, disk
// fault) must still not leave a blank square.
function onThumbError(img) {
    const holder = document.createElement('div');
    holder.className = 'row-thumb-missing';
    holder.title = 'The stored copy of this photo could not be loaded.';
    holder.textContent = '✕';
    img.replaceWith(holder);
}

// Contact history, shown whenever this seller has ever been approached
// — including after an un-approach, when the lead reads as NEW again.
//
// The drawer is where an operator decides whether to message someone,
// so this is where the prior contact has to be visible. It names the
// person and the date because "already contacted" is not actionable and
// "contacted by Dana on 12 Aug" is.
function priorContactPanel(l) {
    const p = l.prior_contact;
    if (!p) return '';
    const first = p.first || {};
    const recent = p.most_recent || {};
    const multi = (p.times_contacted || 1) > 1;
    const currentlyNew = (l.contact_status || 'NEW') === 'NEW';
    return `
    <div class="prior-contact-panel">
        <b>⚠ THIS SELLER HAS ALREADY BEEN APPROACHED${multi ? ' — ' + p.times_contacted + ' TIMES' : ''}.</b><br>
        First approached by <b>${escapeAttr(first.by || 'unknown')}</b> on ${fmtWhen(first.at)}${first.via ? ' (via ' + escapeAttr(first.via) + ')' : ''}.
        ${multi ? `<br>Most recently by <b>${escapeAttr(recent.by || 'unknown')}</b> on ${fmtWhen(recent.at)}.` : ''}
        ${currentlyNew ? `<br><br>This lead was un-approached, so it is back in the working list — but the seller was still contacted. Approaching again may breach TCPA/DNC rules. Only do so if this is genuinely a different conversation.` : ''}
    </div>`;
}

// The valuation panel in the drawer. Where the table cell has room only
// for a short label, this shows the full sentence — the operator opening
// a lead is the person who can act on "IRONVALUE_API_KEY is unset".
//
// No branch here produces a number IronValue did not return. An earlier
// version of this system generated market values from a hand-typed
// brand table and quoted them to sellers under IronValue's trademark;
// 19 leads were one step from going out with invented figures. If there
// is no real estimate, this says so in words and shows nothing else.
function drawerValuation(l) {
    const st = l.valuation_state || {};
    if (typeof st.estimate === 'number') {
        const iv = l.ironvalue || {};
        const range = (typeof iv.low === 'number' && typeof iv.high === 'number')
            ? `<div style="font-size:11.5px;color:#8c8672;margin-top:4px;">Range ${currency(iv.low)}–${currency(iv.high)}</div>` : '';
        const comps = iv.n_comparables
            ? `<div style="font-size:11.5px;color:#8c8672;">Based on ${iv.n_comparables} comparable sale(s).</div>` : '';
        const checked = l.ironvalue_checked_at
            ? `<div style="font-size:10.5px;color:#8c8672;margin-top:4px;">Looked up ${new Date(l.ironvalue_checked_at).toLocaleString()}.</div>` : '';
        return `<div style="font-family:'IBM Plex Mono',monospace;font-size:20px;color:#2f5d34;">${currency(st.estimate)}</div>
                ${range}${comps}${checked}
                <div style="font-size:10.5px;color:#8c8672;margin-top:6px;">IronValue's own estimate, as returned by their API.</div>`;
    }
    return `<div class="drawer-photo-missing">
                <div class="missing-note ${st.state || 'not_checked'}">${VALUATION_LABELS[st.state] || 'NOT CHECKED'}</div>
                <div>${escapeAttr(st.message || 'No valuation has been retrieved for this listing.')}</div>
            </div>`;
}

// Every photo we hold for a listing, not just the first. Bright Data
// returns up to 10 per listing (~5.5 on average) and only images[0] was
// ever kept before; image_cache now copies up to 6.
//
// When there are none, the drawer states WHY in words rather than
// showing nothing at all.
function drawerGallery(l) {
    const st = l.image_state || {};
    const ids = st.ids || [];
    if (st.state === 'cached' && ids.length) {
        const main = `<img src="/media/listing/${encodeURIComponent(l.id)}/0"
                           alt="Listing photo" class="drawer-thumb"
                           onerror="onThumbError(this)"
                           onclick="openImageLightbox('/media/listing/${encodeURIComponent(l.id)}/0')" />`;
        if (ids.length === 1) return main;
        const rest = ids.slice(1).map((_, i) => `
            <img src="/media/listing/${encodeURIComponent(l.id)}/${i + 1}"
                 alt="Listing photo ${i + 2}" class="gallery-thumb"
                 onerror="onThumbError(this)"
                 onclick="openImageLightbox('/media/listing/${encodeURIComponent(l.id)}/${i + 1}')" />`).join('');
        return main + `<div class="gallery-strip">${rest}</div>`;
    }
    const label = IMAGE_LABELS[st.state] || 'NO PHOTO';
    return `<div class="drawer-photo-missing">
                <div class="missing-note ${st.state || 'no_source'}">${label}</div>
                <div>${escapeAttr(st.message || 'No photo is available for this listing.')}</div>
            </div>`;
}

// APPROACHED / UN-APPROACH. Un-approach is offered only from CONTACTED:
// a lead that has RESPONDED or gone DEAD has demonstrably been
// contacted, and contact_status refuses those transitions.
function approachButton(l) {
    const state = l.contact_status || 'NEW';
    if (state === 'NEW') {
        // A lead back at NEW after an un-approach still carries its
        // contact history. Mark the button so the operator sees the
        // risk BEFORE clicking, not only in the confirm dialog.
        const prior = l.prior_contact;
        if (prior) {
            const by = (prior.first || {}).by || 'someone';
            return `<button class="action-btn reapproach-warn"
                            title="${escapeAttr('ALREADY APPROACHED ' + (prior.times_contacted || 1) + ' time(s) — first by ' + by + ' on ' + fmtWhen((prior.first || {}).at) + '. Re-approaching may breach TCPA/DNC rules.')}"
                            onclick="markApproached('${l.id}', event)">⚠ APPROACH AGAIN</button>`;
        }
        return `<button class="action-btn"
                        title="Records that you approached this seller, and puts the lead aside."
                        onclick="markApproached('${l.id}', event)">APPROACHED</button>`;
    }
    if (state === 'CONTACTED') {
        return `<button class="action-btn approached-done"
                        title="Undo. Moves this lead back to not-approached and restores it from Put aside."
                        onclick="unapproachListing('${l.id}', event)">UN-APPROACH</button>`;
    }
    return `<button class="action-btn approached-done" disabled
                    title="This lead is ${escapeAttr(state)} — further along than approached, so it cannot be un-approached.">${escapeAttr(state)} ✓</button>`;
}

function scoreBand(score) {
    if (score >= 75) return { label: 'strong', color: '#2F5D34', bg: '#E4EDE1' };
    if (score >= 55) return { label: 'fair', color: '#8A6414', bg: '#F4EAD1' };
    return { label: 'weak', color: '#8C3222', bg: '#F3E1DB' };
}

function daysAgo(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    const now = new Date();
    const diff = Math.floor((now - d) / (1000 * 60 * 60 * 24));
    if (diff === 0) return 'today';
    if (diff === 1) return '1 day';
    return diff + ' days';
}

// ----- GAUGE SVG -----
function renderGauge(score) {
    const band = scoreBand(score);
    const size = 50;
    const r = size/2 - 6;
    const cx = size/2, cy = size/2;
    const startAngle = -210;
    const sweep = 240;
    const angle = startAngle + (score/100)*sweep;
    const toXY = (deg) => {
        const rad = deg * Math.PI / 180;
        return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
    };
    const [sx, sy] = toXY(startAngle);
    const [ex, ey] = toXY(startAngle + sweep);
    const [nx, ny] = toXY(angle);
    const largeArc = (score/100 > 0.75) ? 1 : 0;
    return `
        <div class="gauge-wrap">
            <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="flex-shrink:0;">
                <circle cx="${cx}" cy="${cy}" r="${r+4}" fill="${band.bg}" />
                <path d="M ${sx} ${sy} A ${r} ${r} 0 1 1 ${ex} ${ey}" fill="none" stroke="#C9C0A6" stroke-width="5" stroke-linecap="round" />
                <path d="M ${sx} ${sy} A ${r} ${r} 0 ${largeArc} 1 ${nx} ${ny}" fill="none" stroke="${band.color}" stroke-width="5" stroke-linecap="round" />
                <line x1="${cx}" y1="${cy}" x2="${cx + (r-9)*Math.cos(angle*Math.PI/180)}" y2="${cy + (r-9)*Math.sin(angle*Math.PI/180)}" stroke="#1C1A16" stroke-width="2.5" stroke-linecap="round" />
                <circle cx="${cx}" cy="${cy}" r="3.5" fill="#1C1A16" />
            </svg>
            <div style="display:flex;flex-direction:column;align-items:flex-start;gap:2px;">
                <span class="score-number" style="color:${band.color};">${score}</span>
                <span class="score-label" style="color:${band.color};background:${band.bg};">${band.label}</span>
            </div>
        </div>
    `;
}

// ----- STATE -----
let listings = [];
let selectedForBulkDelete = new Set();
let currentStatus = 'all';
let currentScoreMin = 0;

// ----- RENDER -----
function renderStats() {
    const total = listings.length;
    const active = listings.filter(l => l.active !== false);
    const pipeline = active.reduce((s, l) => s + (l.price || 0) * 0.05, 0);
    const avg = total ? Math.round(listings.reduce((s,l) => s + (l.score || 0), 0) / total) : 0;
    document.getElementById('statsGrid').innerHTML = `
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-list"></i> TRACKED</div>
            <div class="stat-value" style="color:#1C1A16;">${total}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-check-circle"></i> ACTIVE</div>
            <div class="stat-value" style="color:#2F5D34;">${active.length}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-dollar-sign"></i> PIPELINE @ 5%</div>
            <div class="stat-value" style="color:#2F5D34;">${currency(pipeline)}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-star"></i> AVG SCORE</div>
            <div class="stat-value" style="color:#8A6414;">${avg}</div>
        </div>
    `;
}

function renderTable() {
    const search = document.getElementById('searchInput').value.toLowerCase();
    const scoreMin = parseInt(document.getElementById('scoreFilter').value) || 0;
    const status = currentStatus;
    // Fix 3: exclude specific listings by ID. There is no seller/user
    // account on a scraped listing to filter by (see dashboard note) —
    // this excludes by the listing's own id, which does exist.
    const excludeIds = document.getElementById('excludeIdsInput').value
        .split(',').map(s => s.trim()).filter(Boolean);

    let filtered = listings.filter(l => {
        const matchSearch = (l.title || '').toLowerCase().includes(search) ||
                            (l.location || '').toLowerCase().includes(search) ||
                            (l.id || '').toLowerCase().includes(search);
        const matchScore = (l.score || 0) >= scoreMin;
        // Archived listings only ever show under the dedicated
        // "Archived" tab — every other tab excludes them, so archiving
        // actually removes a listing from the working view instead of
        // just relabeling its button in place.
        if (status === 'archived') {
            return !!l.archived && matchSearch && matchScore;
        }
        if (l.archived) return false;
        const matchStatus = status === 'all' ? true :
                            (status === 'active' ? l.active !== false : l.active === false);
        const notExcluded = !excludeIds.includes(String(l.id));
        return matchSearch && matchScore && matchStatus && notExcluded;
    });

    // Highest score first, so the strongest deals are always at the top.
    filtered.sort((a, b) => (b.score || 0) - (a.score || 0));

    const tbody = document.getElementById('tableBody');
    if (filtered.length === 0) {
        tbody.innerHTML = `<div class="empty-state">No listings match your filters.</div>`;
        document.getElementById('recordCount').textContent = '0';
        return;
    }
    document.getElementById('recordCount').textContent = filtered.length;

    tbody.innerHTML = filtered.map(l => {
        const brand = brandOf(l) || 'Unknown';
        const brandColor = BRANDS[brand] || '#8c8672';
        const price = l.price || 0;
        // Estimated buyer's premium on the SELLER'S asking price, capped.
        // The old columns showed an internally-invented market value and a
        // "delta" against it; both have been removed along with the model
        // that produced them.
        const premium = premiumOf(price);
        // IronValue's real API response, or an explicit reason there
        // isn't one. `valuation_state` is computed server-side (see
        // dashboard._annotate_states) because only the server knows
        // whether IronValue is configured at all.
        //
        // A missing valuation NEVER renders as a blank or an em-dash.
        // The whole defect being fixed here was that four completely
        // different situations — no API key, not enough facts to ask,
        // IronValue has no comps, the call failed — all looked
        // identical to the operator, so nobody could tell a
        // misconfiguration from a machine IronValue has never seen.
        const iv = l.ironvalue;
        const ivState = l.valuation_state || {};
        let ironvalueCell;
        if (typeof ivState.estimate === 'number') {
            const rangeStr = (iv && typeof iv.low === 'number' && typeof iv.high === 'number')
                ? ` (range ${currency(iv.low)}–${currency(iv.high)})` : '';
            const compsStr = (iv && iv.n_comparables) ? `, ${iv.n_comparables} comparables` : '';
            ironvalueCell = `<div class="ironvalue-col" title="IronValue estimate${rangeStr}${compsStr}">${currency(ivState.estimate)}</div>`;
        } else {
            ironvalueCell = `<div class="ironvalue-col"><span class="missing-note ${ivState.state || 'not_checked'}" title="${escapeAttr(ivState.message || '')}">${VALUATION_LABELS[ivState.state] || 'NOT CHECKED'}</span></div>`;
        }
        const category = l.equipment_category || '—';
        // `active` in the data model means "we still believe this
        // machine is for sale". The labels say that in words; ACTIVE /
        // INACTIVE meant nothing to a non-technical reader.
        const activeStatus = l.active !== false ? 'active' : 'inactive';
        const statusLabel = l.active !== false ? 'STILL FOR SALE' : 'SOLD OR REMOVED';
        const statusTip = l.active !== false
            ? "The seller's listing is still up, so the machine is believed to be available."
            : 'The seller marked it sold, or the listing has not been seen for 60 days.';
        const firstSeen = l.first_seen;
        const posted = daysAgo(firstSeen);
        // build detail line from description or just title
        const detail = l.description ? l.description.substring(0, 60) : (l.title || '');
        const phone = extractPhoneFrom(l);
        const isApproached = l.contact_status && l.contact_status !== 'NEW';
        const isCrmPushed = !!l.crm_pushed_at;
        const isCrmSuppressed = !!l.crm_push_suppressed;
        return `
        <div class="table-row" style="border-left-color:${brandColor};" onclick="openDrawer('${l.id}')">
            <div class="id-col" onclick="event.stopPropagation()">
                <input type="checkbox" class="bulk-select-box" data-id="${l.id}"
                       ${selectedForBulkDelete.has(String(l.id)) ? 'checked' : ''}
                       onchange="onBulkSelectChange()" />
                <span title="${l.id || ''}">${l.id ? '#' + String(l.id).slice(-6) : '—'}</span>
            </div>
            <div class="photo-col">${rowThumb(l)}</div>
            <div>
                <div class="equip-title">${l.title || 'Untitled'}</div>
                <div class="equip-detail">${detail}</div>
                <div class="equip-meta">
                    <span><i class="fas fa-map-pin"></i> ${l.location || '—'}</span>
                    <span><i class="fas fa-clock"></i> ${posted}</span>
                </div>
            </div>
            <div class="price-col">${currency(price)}</div>
            <div class="premium-col">${premium === null ? '—' : currency(premium)}</div>
            ${ironvalueCell}
            <div class="category-col">${category}</div>
            <div class="contact-col ${phone ? '' : 'empty'}">${phone || '—'}</div>
            <div>${renderGauge(l.score || 0)}</div>
            <div><span class="status-badge ${activeStatus}" title="${escapeAttr(statusTip)}">${statusLabel}</span></div>
            <div class="action-col" onclick="event.stopPropagation()">
                ${approachButton(l)}
                <button class="action-btn ${isCrmPushed ? 'crm-done' : (isCrmSuppressed ? 'crm-suppressed' : '')}"
                        onclick="sendToCrm('${l.id}', event)" ${isCrmPushed ? 'disabled' : ''}>
                    ${isCrmPushed ? 'IN CRM ✓' : (isCrmSuppressed ? 'SUPPRESSED' : 'SEND TO CRM')}
                </button>
                <button class="action-btn ${l.archived ? 'archived-done' : ''}"
                        data-archived="${l.archived ? 'true' : 'false'}"
                        onclick="archiveListing('${l.id}', event)">
                    ${l.archived ? 'RESTORE' : 'PUT ASIDE'}
                </button>
                <button class="action-btn action-btn-danger"
                        onclick="deleteListing('${l.id}', event)">
                    DELETE
                </button>
            </div>
        </div>
        `;
    }).join('');
}

function filterTable() {
    renderTable();
}

function setStatusFilter(status) {
    currentStatus = status;
    document.querySelectorAll('#statusToggle button').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.status === status);
    });
    renderTable();
}

// ----- DRAWER -----
function openDrawer(id) {
    const l = listings.find(item => item.id === id);
    if (!l) return;
    const brand = brandOf(l) || 'Unknown';
    const brandColor = BRANDS[brand] || '#8c8672';
    const reasons = (l.score_reasons || []).map(r => `<div class="inspection-item"><i class="fas fa-check"></i> ${r}</div>`).join('') || '<div>No reasons recorded</div>';
    const history = (l.price_history || []).map(h => {
        const old = h.old_price ? currency(h.old_price) : 'Initial';
        const newP = currency(h.new_price);
        const isDrop = h.old_price && h.new_price < h.old_price;
        return `<div class="history-item"><span class="note">${old} → ${isDrop ? newP + ' ⬇' : newP}</span><span style="color:#8c8672;font-size:12px;">${new Date(h.timestamp).toLocaleString()}</span></div>`;
    }).join('') || '<div class="history-item">No price history</div>';
    const draft = l.draft_at_alert || 'No draft available. Run a scan to generate drafts.';

    document.getElementById('drawerId').textContent = 'WORK ORDER · ' + (l.id || '—');
    document.getElementById('drawerContent').innerHTML = `
        <div style="margin-top:6px;">
            <div class="brand-label" style="color:${brandColor};">${brand.toUpperCase()}</div>
            <div class="title-large">${l.title || 'Untitled'}</div>
            ${drawerGallery(l)}
            <div class="sub-detail">${l.description || ''} · ${l.location || '—'}</div>
            ${l.url ? `<a href="${l.url}" target="_blank" rel="noopener noreferrer" class="listing-link"><i class="fas fa-external-link-alt"></i> Open Marketplace listing</a>` : ''}
        </div>

        <div style="display:flex;gap:16px;align-items:center;margin:18px 0;">
            <div style="flex-shrink:0;">${renderGauge(l.score || 0)}</div>
            <div style="flex:1;">
                <div style="display:flex;justify-content:space-between;font-size:11.5px;color:#8c8672;">
                    <span>LISTED ${currency(l.price)}</span>
                    <span>EST. PREMIUM ${premiumOf(l.price) === null ? '—' : currency(premiumOf(l.price))}</span>
                </div>
                <div style="height:8px;background:#eee9db;border-radius:2px;margin-top:5px;position:relative;">
                    <div style="position:absolute;left:0;top:0;bottom:0;width:${premiumOf(l.price) === null ? 0 : Math.min(100, (premiumOf(l.price)/(PREMIUM_TERMS.cap||premiumOf(l.price)))*100)}%;background:#2f5d34;border-radius:2px;"></div>
                </div>
                <div style="font-size:10.5px;color:#8c8672;margin-top:4px;">
                    Estimate from the seller's asking price at ${(PREMIUM_TERMS.rate*100).toFixed(1)}%${PREMIUM_TERMS.cap ? ', capped at ' + currency(PREMIUM_TERMS.cap) : ''} — not a sale forecast.
                </div>
            </div>
        </div>

        ${priorContactPanel(l)}

        <div style="margin-bottom:18px;">
            <div class="section-title">AVAILABILITY</div>
            <div style="font-size:12px;color:#5a5647;line-height:1.6;">
                <span class="status-badge ${l.active !== false ? 'active' : 'inactive'}">${l.active !== false ? 'STILL FOR SALE' : 'SOLD OR REMOVED'}</span>
                <span style="margin-left:8px;">${l.active !== false
                    ? "The seller's listing is still up, so the machine is believed to be available."
                    : 'The seller marked it sold, or the listing has not been seen for 60 days.'}</span>
                ${l.archived ? `<div style="margin-top:6px;">This lead is <b>put aside</b>${l.auto_archived_on_approach ? ' automatically, because it was marked approached' : ''}. It is hidden from the working list and can be restored at any time.</div>` : ''}
            </div>
        </div>

        <div style="margin-bottom:18px;">
            <div class="section-title">IRONVALUE</div>
            ${drawerValuation(l)}
        </div>

        <div style="margin-bottom:18px;">
            <div class="section-title">INSPECTION NOTES</div>
            ${reasons}
        </div>

        <div style="margin-bottom:18px;">
            <div class="section-title">PRICE HISTORY</div>
            ${history}
        </div>

        <div>
            <div class="section-title">OUTREACH DRAFT</div>
            <div class="draft-box" id="draftText">${draft}</div>
            <div style="display:flex;gap:8px;margin-top:10px;">
                <button class="copy-btn" onclick="copyDraft()"><i class="fas fa-copy"></i> COPY DRAFT</button>
                <button class="copy-btn" onclick="copyUrl('${l.url || ''}')"><i class="fas fa-link"></i> COPY URL</button>
            </div>
        </div>
    `;

    document.getElementById('drawer').classList.add('open');
    document.getElementById('drawerOverlay').classList.add('open');
}

function closeDrawer() {
    document.getElementById('drawer').classList.remove('open');
    document.getElementById('drawerOverlay').classList.remove('open');
}

function openImageLightbox(url) {
    if (!url) return;
    document.getElementById('lightboxImage').src = url;
    document.getElementById('lightboxOverlay').classList.add('open');
}

function closeImageLightbox() {
    document.getElementById('lightboxOverlay').classList.remove('open');
    document.getElementById('lightboxImage').src = '';
}

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeImageLightbox();
});

function copyDraft() {
    const text = document.getElementById('draftText')?.textContent?.trim() || '';
    copyText(text);
}

function copyUrl(url) {
    copyText(url);
}

function copyText(text) {
    if (!text) { alert('Nothing to copy!'); return; }
    navigator.clipboard?.writeText(text).then(() => {
        alert('✅ Copied to clipboard!');
    }).catch(() => {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        alert('✅ Copied to clipboard!');
    });
}

// ----- LOAD / REFRESH -----
async function checkConfigured() {
    // An unconfigured install is a setup step, not a failure. Show the
    // setup panel and suppress the error-shaped messaging entirely.
    try {
        const resp = await fetch('/api/config');
        const d = await resp.json();
        const notice = document.getElementById('setupNotice');
        notice.style.display = d.configured ? 'none' : 'block';
        return d.configured;
    } catch (e) {
        return true;  // can't tell — don't show a misleading setup prompt
    }
}

async function loadPremiumTerms() {
    try {
        const r = await fetch('/api/premium');
        const d = await r.json();
        PREMIUM_TERMS = {rate: d.rate, cap: d.cap};
    } catch (e) { /* keep the built-in default */ }
}

async function loadData() {
    const configured = await checkConfigured();
    if (!configured) {
        setStatus('Not configured yet — open Settings to choose what to search for.');
        renderStats();
        renderTable();
        return;
    }
    try {
        const resp = await fetch('/data/listings.json');
        const data = await resp.json();
        if (resp.ok && Array.isArray(data)) {
            listings = data;
            setStatus(`Loaded ${data.length} cached listings.`);
        } else if (data?.status) {
            setStatus(`${data.status}: ${data.message || 'Starting live refresh...'}`);
            if (data.status === 'started' || data.status === 'running') {
                pollRefreshStatus();
            }
        } else {
            throw new Error(data?.error || 'Unexpected response');
        }
    } catch (e) {
        console.warn('Load failed:', e);
        setStatus('Unable to load cached listings. Click Refresh to try again.');
    }
    renderStats();
    renderTable();
}

async function refreshData() {
    const btn = document.getElementById('refreshIcon');
    btn.classList.add('fa-spin');
    setStatus('Starting live refresh...');
    try {
        const resp = await fetch('/data/refresh', { method: 'POST' });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.message || 'Refresh failed');
        if (data.status === 'started' || data.status === 'running') {
            pollRefreshStatus();
        } else {
            setStatus(data.message || 'Refresh started.');
        }
    } catch (e) {
        console.warn('Refresh failed:', e);
        setStatus('Refresh failed: ' + e.message);
    } finally {
        btn.classList.remove('fa-spin');
    }
}

let isPaused = false;

function setPauseButton(paused) {
    isPaused = paused;
    const icon = document.getElementById('pauseIcon');
    const label = document.getElementById('pauseLabel');
    if (paused) {
        icon.classList.remove('fa-pause');
        icon.classList.add('fa-play');
        label.textContent = 'RESUME';
        setStatus('Search paused.');
    } else {
        icon.classList.remove('fa-play');
        icon.classList.add('fa-pause');
        label.textContent = 'PAUSE';
    }
}

async function togglePause() {
    try {
        const resp = await fetch(isPaused ? '/control/resume' : '/control/pause', { method: 'POST' });
        const data = await resp.json();
        setPauseButton(data.status === 'paused');
    } catch (e) {
        console.warn('Pause/resume failed:', e);
    }
}

async function checkPauseState() {
    try {
        const resp = await fetch('/control/status');
        const data = await resp.json();
        setPauseButton(!!data.paused);
    } catch (e) {
        console.warn('Unable to check pause state:', e);
    }
}

async function pollRefreshStatus() {
    try {
        const resp = await fetch('/data/refresh_status');
        const data = await resp.json();
        setStatus(`${data.status}: ${data.message}`, data.status === 'error');
        if (data.status === 'running') {
            setTimeout(pollRefreshStatus, 1500);
        } else if (data.status === 'idle') {
            // terminal success state
            loadData();
        }
        // 'error' and 'paused' are terminal — stop polling, leave the
        // message visible.
    } catch (e) {
        console.warn('Status check failed:', e);
        setStatus('Unable to check refresh status.', true);
    }
}

function setStatus(message, isError) {
    const el = document.getElementById('refreshStatus');
    if (el) {
        el.textContent = message;
        el.style.color = isError ? '#d1493a' : '#9c9483';
        el.style.fontWeight = isError ? '700' : '400';
    }
}

// ----- KEYBOARD SHORTCUTS -----
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeDrawer();
});

// Lightweight background health check so a persistent refresh failure
// (3+ consecutive) surfaces in the badge even when the user isn't actively
// refreshing.
async function updateStatusBadge() {
    try {
        const resp = await fetch('/data/refresh_status');
        const data = await resp.json();
        if (data.status === 'error') {
            setStatus(`error: ${data.message}`, true);
        }
    } catch (e) {
        // ignore transient status-endpoint hiccups
    }
}

// ----- INIT -----
window.onload = () => { loadPremiumTerms().then(loadData); checkPauseState(); updateStatusBadge(); };
// auto-poll every 15 seconds
setInterval(loadData, 15000);
setInterval(updateStatusBadge, 15000);
</script>
</body>
</html>
    """
    return HTMLResponse(content=_page(html_content, user))

@app.on_event("startup")
async def startup_event():
    """Check credentials before anything can spend money.

    WHY THE SERVER STILL STARTS WHEN A CREDENTIAL IS MISSING: the Setup
    page is the diagnostic, and a server that refuses to bind is a server
    that cannot tell you what is wrong. So the process starts, /setup is
    reachable, and the thing that would cost money — the background
    refresh — is NOT started. It is not a degraded scan; it is no scan.

    The scan path is gated independently in _fetch_and_store(), so this
    is defence in depth rather than the only check: "Run now" fails with
    the same named-key error even if this hook were ever bypassed.
    """
    snapshot = credentials.status()
    for line in credentials.report_lines():
        print(f"[Dashboard] {line}")

    if not snapshot["ok"]:
        banner = "=" * 68
        print(f"\n{banner}")
        print("  NOT CONFIGURED — SCANNING IS DISABLED")
        print(banner)
        for problem in snapshot["problems"]:
            print(f"  * {problem['message']}")
        print(banner)
        print("  Fill these in in .env, then restart. The Setup page at")
        print("  The Setup page (/setup) shows the same list.")
        print(f"{banner}\n")
        with refresh_lock:
            REFRESH_STATE.update({
                "status": "error",
                "message": (
                    "Scanning disabled — missing credentials: "
                    + ", ".join(p["key"] for p in snapshot["problems"])
                    + ". See the Setup page."
                ),
                "last_error": "credentials",
            })
        return

    print("[Dashboard] Application startup hook: starting background refresh scheduler...")
    _start_background_refresh()

@app.on_event("shutdown")
async def shutdown_event():
    print("[Dashboard] Application shutdown hook: stopping background refresh scheduler...")
    refresh_event.set()

# Bind address and port. Defaults suit a laptop; both are settable so the
# app can sit behind a reverse proxy, in a container, or on a host where
# 8000 is taken — none of which should require a code edit.
#
# HOST defaults to 0.0.0.0 because the common deployment is a small server
# other people on the network reach. That is only safe because every route
# is behind a login (auth.py). Set TT_HOST=127.0.0.1 to bind loopback only.
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000


def _server_config():
    host = settings.get("TT_HOST", DEFAULT_HOST)
    raw_port = settings.get("TT_PORT", str(DEFAULT_PORT))
    try:
        port = int(str(raw_port).strip())
    except (TypeError, ValueError):
        raise SystemExit(
            f"TT_PORT must be a number, got {raw_port!r}. Unset it to use "
            f"{DEFAULT_PORT}.")
    if not 1 <= port <= 65535:
        raise SystemExit(f"TT_PORT must be between 1 and 65535, got {port}.")
    return host, port


def _should_open_browser() -> bool:
    """Whether to launch a browser at startup.

    Off on a headless machine. `webbrowser.open` on a server with no
    display writes noise to stderr or blocks on a text-mode browser, and
    the person starting it over SSH did not want a browser anyway.
    Explicit TT_OPEN_BROWSER wins either way.
    """
    explicit = settings.get("TT_OPEN_BROWSER")
    if explicit is not None:
        return str(explicit).strip().lower() in ("1", "true", "yes")
    if os.name == "posix" and sys.platform != "darwin":
        # Linux without a display server: no browser to open.
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def start_server():
    host, port = _server_config()
    shown = "localhost" if host in ("0.0.0.0", "127.0.0.1", "::") else host
    url = f"http://{shown}:{port}"

    print("=" * 50)
    print("  Tractor Tuesday Dashboard")
    print("=" * 50)
    print(f"Starting at {url}")
    if host == DEFAULT_HOST:
        print("  (bound on all interfaces; set TT_HOST=127.0.0.1 for "
              "loopback only)")
    print(f"Background Bright Data refresh every {REFRESH_INTERVAL_MINUTES} minutes")
    print("Press Ctrl-C to stop.")
    print()

    if _should_open_browser():
        # Convenience on a desktop: the person who double-clicked an app
        # icon expects a window, not a URL to type.
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=host, port=port)

if __name__ == "__main__":
    start_server()