"""
Sessions and route protection.

WHAT WAS CHOSEN, AND WHY
------------------------
**Server-side opaque sessions**, not signed JWT/cookie payloads.

A 256-bit random token from `secrets.token_urlsafe` goes in an
`HttpOnly; SameSite=Lax` cookie. The session record lives on disk in
`data/sessions.json`. The cookie carries no data — only the handle.

The idiomatic FastAPI alternative is Starlette's `SessionMiddleware`,
which signs a cookie with `itsdangerous`. It was not chosen because:

  * **Revocation.** A signed cookie is valid until it expires, wherever
    it is. Deactivating a user cannot log them out. For a tool whose
    entire purpose is a defensible record of who did what, "we removed
    their account but their session still works for a week" is the wrong
    answer. Server-side sessions are revoked by deleting a row, and
    deactivating a user kills their sessions immediately.
  * **No new dependency.** `secrets` and `hmac` are standard library.
    Everything else in this project is JSON files under a file lock, and
    a session table is the same shape as the rest.
  * **Nothing is in the cookie.** No user id, no role, no expiry to
    tamper with. The only thing an attacker gets from the cookie is a
    random string that the server may already have deleted.

THE TRADE-OFF, STATED. Server-side sessions do not survive a process
restart unless persisted (they are, to disk) and do not scale across
multiple processes without shared storage. That matches the
architecture: one FastAPI process, one data directory. If this ever runs
multi-process, sessions move to whatever the listings move to, at the
same time, for the same reason.

WHY NOT A THIRD-PARTY AUTH LIBRARY. This is a handful of accounts at one
company behind a login, with no public signup, no password reset email,
no OAuth, no MFA requirement. fastapi-users or Authlib would add a
dependency and a data model larger than the feature.

See tests/test_auth.py.
"""
import json
import os
import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse

from filelock_compat import FileLock
from paths import DATA_DIR
from users import ROLE_ADMIN, ROLE_MANAGER, ROLE_REP, User, UserStore, at_least

SESSIONS_FILENAME = "sessions.json"
COOKIE_NAME = "tt_session"

# Absolute lifetime: a session dies this long after login no matter what.
SESSION_MAX_AGE = timedelta(hours=12)
# Idle lifetime: a session dies this long after its last request.
SESSION_IDLE_TIMEOUT = timedelta(hours=2)

# Endpoints reachable without a session. Deliberately short, and
# deliberately a allowlist rather than a denylist: a new route is
# protected by default, so forgetting to add one to a list cannot leak it.
PUBLIC_PATHS = frozenset({
    "/login", "/logout", "/health",
    # The account request flow. Unauthenticated by necessity — the whole
    # point is that the person has no account yet. Neither grants any
    # access: /request-account writes a queue row and nothing else, and
    # /setup-password requires a single-use token that an admin issued.
    "/request-account", "/setup-password",
})

# Path prefixes that serve DATA rather than pages. An unauthenticated
# request to one of these gets a JSON 401; everything else gets a
# redirect to the login form.
#
# Decided by PATH, not by the Accept header. The header is a client
# hint: `requests` sends `*/*`, curl sends nothing useful, and a fetch()
# sends whatever the caller set. Keying off it meant a plain GET / could
# return a JSON 401 instead of a login page, depending on the client —
# which is exactly the kind of thing that works in a browser and fails
# for the one person using something else.
DATA_PATH_PREFIXES = ("/api/", "/data/", "/control/")


def sessions_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, SESSIONS_FILENAME)


class SessionStore:
    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or DATA_DIR
        self.path = sessions_path(self.data_dir)
        self.lock_path = os.path.join(self.data_dir, ".sessions.lock")
        os.makedirs(self.data_dir, exist_ok=True)

    def _lock(self):
        return FileLock(self.lock_path)

    def _read(self) -> List[Dict]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            # Unlike the user file, a corrupt session file is safe to
            # discard: the worst outcome is everyone logs in again.
            return []

    def _write(self, rows: List[Dict]) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2)
        os.replace(tmp, self.path)

    def create(self, user_id: str) -> str:
        """Issue a session and return its token.

        The token is generated here and stored verbatim. It is a
        high-entropy random value with no structure, so there is nothing
        to guess and nothing to forge — unlike a signed payload, where
        the security rests on the signing key staying secret.
        """
        token = secrets.token_urlsafe(32)
        now = datetime.now()
        with self._lock():
            rows = self._prune(self._read())
            rows.append({
                "token": token,
                "user_id": user_id,
                "created_at": now.isoformat(),
                "last_seen_at": now.isoformat(),
            })
            self._write(rows)
        return token

    def resolve(self, token: Optional[str]) -> Optional[str]:
        """Return the user id for a live session, refreshing its idle
        clock. None for absent, unknown, idle-expired or aged-out."""
        if not token:
            return None
        now = datetime.now()
        with self._lock():
            rows = self._prune(self._read())
            for row in rows:
                if secrets.compare_digest(row.get("token", ""), token):
                    row["last_seen_at"] = now.isoformat()
                    self._write(rows)
                    return row.get("user_id")
            self._write(rows)
        return None

    def destroy(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock():
            rows = [r for r in self._read()
                    if not secrets.compare_digest(r.get("token", ""), token)]
            self._write(rows)

    def destroy_for_user(self, user_id: str) -> int:
        """Revoke every session belonging to a user.

        This is what makes deactivation immediate. Without it, removing a
        user would leave them working the lead list until their cookie
        happened to expire.
        """
        with self._lock():
            rows = self._read()
            keep = [r for r in rows if r.get("user_id") != user_id]
            removed = len(rows) - len(keep)
            self._write(keep)
            return removed

    @staticmethod
    def _prune(rows: List[Dict]) -> List[Dict]:
        now = datetime.now()
        live = []
        for row in rows:
            try:
                created = datetime.fromisoformat(row["created_at"])
                seen = datetime.fromisoformat(row["last_seen_at"])
            except (KeyError, ValueError, TypeError):
                continue   # unparseable session is not a valid session
            if now - created > SESSION_MAX_AGE:
                continue
            if now - seen > SESSION_IDLE_TIMEOUT:
                continue
            live.append(row)
        return live


# --- FastAPI wiring ----------------------------------------------------

_sessions = SessionStore()
_users = UserStore()


def set_stores(sessions: SessionStore, users: UserStore) -> None:
    """Point the dependencies at different stores. Tests use this to run
    against a tmp_path instead of the real data directory."""
    global _sessions, _users
    _sessions = sessions
    _users = users


def stores():
    return _sessions, _users


def issue_session(response, user_id: str) -> str:
    token = _sessions.create(user_id)
    response.set_cookie(
        COOKIE_NAME, token,
        httponly=True,          # unreadable from JavaScript
        samesite="lax",         # not sent on cross-site POSTs
        max_age=int(SESSION_MAX_AGE.total_seconds()),
        path="/",
        # `secure` is NOT set: this tool is deployed on a private network
        # over plain HTTP as often as not, and a Secure cookie would
        # silently never be sent, locking everyone out with no error.
        # Set it in the reverse proxy when serving over HTTPS.
    )
    return token


def clear_session(request: Request, response) -> None:
    _sessions.destroy(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME, path="/")


def current_user(request: Request) -> Optional[User]:
    """The signed-in user, or None. Never raises — use for optional auth."""
    user_id = _sessions.resolve(request.cookies.get(COOKIE_NAME))
    if not user_id:
        return None
    user = _users.get(user_id)
    if user is None or not user.active:
        # The account was removed or deactivated mid-session. Treat the
        # session as dead immediately rather than at cookie expiry.
        return None
    return user


def require_user(request: Request) -> User:
    """FastAPI dependency: a live session, or 401."""
    user = current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to continue.",
            headers={"Location": "/login"},
        )
    return user


def require_role(minimum: str):
    """Build a dependency demanding at least `minimum`.

    The role is read from the STORE on every request, via require_user ->
    current_user, never from the session or the cookie. So a demotion
    takes effect on the very next request, exactly as deactivation does —
    if the role were cached in the session, a demoted manager would keep
    manager access until they happened to log out.

    403, never a redirect. A redirect to login would tell an unauthorised
    but authenticated user that the page exists and that they merely need
    "better" credentials. Refusing outright says only that they may not
    have it.
    """
    def dependency(request: Request) -> User:
        user = require_user(request)
        if not at_least(user.role, minimum):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(f"This page requires the {minimum} role. "
                        f"You are signed in as {user.username} "
                        f"({user.role})."),
            )
        return user
    return dependency


def require_admin(request: Request) -> User:
    """FastAPI dependency: a live session belonging to an admin, or 403."""
    return require_role(ROLE_ADMIN)(request)


def require_manager(request: Request) -> User:
    return require_role(ROLE_MANAGER)(request)


def is_public_path(path: str) -> bool:
    """True for the few endpoints reachable without a session.

    An ALLOWLIST, deliberately. Any route added later is protected until
    someone consciously names it here, so the failure mode of forgetting
    is a locked door rather than an open one.
    """
    if path in PUBLIC_PATHS:
        return True
    return path.startswith("/static/")


def wants_json(path: str) -> bool:
    """True when an unauthenticated request should get a JSON 401 rather
    than a redirect to the login form.

    A fetch() that silently received an HTML login page would fail while
    parsing it, with an error mentioning JSON — sending whoever debugs it
    in entirely the wrong direction.
    """
    return path.startswith(DATA_PATH_PREFIXES)
