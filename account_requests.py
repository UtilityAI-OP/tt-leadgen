"""
Account requests: the only unauthenticated write in the system.

THE SHAPE
---------
Someone submits a name, an email and a reason from the login page. It
lands in a PENDING queue. An admin approves (assigning a role) or denies.
Approval mints a single-use, expiring setup token; the requester uses it
to set their own password, and only then does an account exist.

A PENDING REQUEST GRANTS NOTHING
--------------------------------
No session, no partial view, no read of any kind. A request is a row in a
queue, not a degraded account. There is deliberately no code path here
that creates a User — `approve()` returns a token and marks the request
approved; `redeem()` is what creates the account, and it requires the
token.

WHY A SETUP TOKEN AND NOT AN ADMIN-SET PASSWORD
-----------------------------------------------
Both were considered. Neither can be emailed — this system has no mail
capability and "no send path" is a standing design principle — so under
either scheme an admin hands something to the person out of band.

The deciding argument is ATTRIBUTION. If an admin sets the initial
password, the admin knows a credential that person will log in with. The
entire point of this feature set is that `contact_history` answers "who
messaged this seller" defensibly. An admin who knows a rep's password
makes that answer arguable, and it stays arguable forever because nobody
can prove the rep changed it.

With a setup token the admin never learns the password. The token is
shown to the admin exactly once, at approval, for them to pass on. It is:

  * 256 bits from `secrets.token_urlsafe` — nothing to guess
  * stored as a SHA-256 hash, never in the clear, so a leaked
    requests.json does not hand out accounts
  * SINGLE USE, consumed atomically under the store lock
  * expiring, 48 hours by default

SHA-256 rather than scrypt for the token specifically: scrypt exists to
make LOW-ENTROPY human passwords expensive to brute force. A 256-bit
random value has no brute-force surface, and hashing it slowly would only
slow down the legitimate redemption.

DENIAL IS RECORDED
------------------
A denied request is kept, with who denied it and when, and the email
enters a cooldown. Silently dropping it would mean the same person
re-requests forever with nobody able to see it had already been refused.

RATE LIMITING
-------------
The submit endpoint is unauthenticated AND writes to storage. That
combination is how a public form becomes a denial-of-service, and how a
disk fills. `RateLimiter` caps per-IP and global submissions in a sliding
window, persisted so a restart does not reset the budget.

See tests/test_account_requests.py.
"""
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from filelock_compat import FileLock
from paths import DATA_DIR
from users import ROLES, UserError, normalise_role

REQUESTS_FILENAME = "account_requests.json"
RATE_FILENAME = "request_rate.json"

PENDING = "pending"
APPROVED = "approved"
DENIED = "denied"
REDEEMED = "redeemed"
STATES = (PENDING, APPROVED, DENIED, REDEEMED)

SETUP_TOKEN_TTL = timedelta(hours=48)

# A denied email cannot immediately re-request. Long enough that a loop is
# pointless, short enough that a genuine mistake is recoverable without an
# admin editing JSON.
DENIAL_COOLDOWN = timedelta(days=30)

MAX_REASON_LENGTH = 500
MAX_NAME_LENGTH = 100

# Deliberately permissive: the goal is to reject obvious junk and bound
# the length, not to adjudicate RFC 5322. An address that passes this and
# is still wrong simply never gets used, because the admin hands the token
# over in person.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")


class RequestError(ValueError):
    """A request operation was refused. Safe to show to the submitter."""


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def requests_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, REQUESTS_FILENAME)


# --- rate limiting -----------------------------------------------------

class RateLimiter:
    """Sliding-window cap on the unauthenticated submit endpoint.

    Two limits, because they stop different things:
      * PER IP — one person hammering the form
      * GLOBAL — a distributed flood, or one person behind a changing
        address. Without it, per-IP limiting is trivially bypassed.

    Persisted, so restarting the process does not hand an attacker a
    fresh budget.
    """

    def __init__(self, data_dir: Optional[str] = None,
                 per_ip: int = 3, per_ip_window: timedelta = timedelta(hours=1),
                 global_limit: int = 20,
                 global_window: timedelta = timedelta(hours=1)):
        self.data_dir = data_dir or DATA_DIR
        self.path = os.path.join(self.data_dir, RATE_FILENAME)
        self.lock_path = os.path.join(self.data_dir, ".rate.lock")
        self.per_ip = per_ip
        self.per_ip_window = per_ip_window
        self.global_limit = global_limit
        self.global_window = global_window
        os.makedirs(self.data_dir, exist_ok=True)

    def _read(self) -> List[Dict]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write(self, rows: List[Dict]) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=2)
        os.replace(tmp, self.path)

    def check_and_record(self, ip: str) -> None:
        """Record one attempt, or raise RequestError if over a limit.

        Records BEFORE deciding, inside the lock, so two concurrent
        submissions cannot both see themselves as under the cap.
        """
        now = datetime.now()
        ip = (ip or "unknown").strip() or "unknown"
        with FileLock(self.lock_path):
            rows = self._read()
            cutoff = now - max(self.per_ip_window, self.global_window)
            rows = [r for r in rows if _after(r.get("at"), cutoff)]

            ip_recent = [r for r in rows if r.get("ip") == ip
                         and _after(r.get("at"), now - self.per_ip_window)]
            all_recent = [r for r in rows
                          if _after(r.get("at"), now - self.global_window)]

            rows.append({"ip": ip, "at": now.isoformat()})
            self._write(rows)

            if len(ip_recent) >= self.per_ip:
                raise RequestError(
                    "Too many requests from this address. Try again later, "
                    "or ask someone at the company to add you directly.")
            if len(all_recent) >= self.global_limit:
                raise RequestError(
                    "The request form is temporarily unavailable. Ask "
                    "someone at the company to add you directly.")


def _after(timestamp: Optional[str], cutoff: datetime) -> bool:
    try:
        return datetime.fromisoformat(timestamp) > cutoff
    except (TypeError, ValueError):
        return False


# --- the request store -------------------------------------------------

class AccountRequestStore:
    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or DATA_DIR
        self.path = requests_path(self.data_dir)
        self.lock_path = os.path.join(self.data_dir, ".requests.lock")
        os.makedirs(self.data_dir, exist_ok=True)

    def _lock(self):
        return FileLock(self.lock_path)

    def _read(self) -> List[Dict]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            raise RequestError(
                f"{self.path} exists but could not be read. Refusing to "
                "continue: an unreadable queue must not be mistaken for an "
                "empty one, or pending requests would silently vanish.")

    def _write(self, rows: List[Dict]) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    # -- submit ---------------------------------------------------------

    def submit(self, name: str, email: str, reason: str,
               user_store=None) -> Dict:
        """Create a pending request. Grants nothing.

        `user_store`, when supplied, is checked so that an email already
        belonging to an account is refused — but see the note in the
        dashboard route about what the SUBMITTER is told, which is
        deliberately less than what is recorded.
        """
        name = (name or "").strip()
        email = (email or "").strip().lower()
        reason = (reason or "").strip()

        if not name or len(name) > MAX_NAME_LENGTH:
            raise RequestError(
                f"A name is required, up to {MAX_NAME_LENGTH} characters.")
        if not EMAIL_RE.match(email) or len(email) > 254:
            raise RequestError("That does not look like an email address.")
        if not reason:
            raise RequestError(
                "Please say briefly why you need access — an admin has to "
                "decide, and they will not guess.")
        if len(reason) > MAX_REASON_LENGTH:
            raise RequestError(
                f"Keep the reason under {MAX_REASON_LENGTH} characters.")

        with self._lock():
            rows = self._read()

            for row in rows:
                if row.get("email") != email:
                    continue
                if row.get("state") == PENDING:
                    raise RequestError(
                        "A request for that address is already waiting for "
                        "review.")
                if row.get("state") == APPROVED:
                    raise RequestError(
                        "That address has already been approved. Use the "
                        "setup link you were given, or ask an admin to "
                        "reissue it.")
                if row.get("state") == DENIED:
                    denied_at = row.get("decided_at")
                    if _after(denied_at, datetime.now() - DENIAL_COOLDOWN):
                        raise RequestError(
                            "A previous request for that address was not "
                            "approved. Please contact the company directly "
                            "rather than resubmitting.")

            entry = {
                "id": secrets.token_hex(8),
                "name": name,
                "email": email,
                "reason": reason,
                "state": PENDING,
                "submitted_at": datetime.now().isoformat(),
                # Filled in at approval/denial. An admin decision is
                # itself attributable — same principle as contact_status.
                "decided_by": None,
                "decided_by_username": None,
                "decided_at": None,
                "assigned_role": None,
                "denial_reason": None,
                "setup_token_hash": None,
                "setup_token_expires_at": None,
                "created_user_id": None,
            }
            rows.append(entry)
            self._write(rows)
        return _public(entry)

    # -- reads ----------------------------------------------------------

    def all(self) -> List[Dict]:
        return [_public(row) for row in self._read()]

    def pending(self) -> List[Dict]:
        return [_public(r) for r in self._read() if r.get("state") == PENDING]

    def get(self, request_id: str) -> Optional[Dict]:
        for row in self._read():
            if row.get("id") == request_id:
                return _public(row)
        return None

    # -- decisions ------------------------------------------------------

    def approve(self, request_id: str, role: str, admin) -> Dict:
        """Approve and mint a single-use setup token.

        Returns `{"request": ..., "setup_token": "..."}`. **The plaintext
        token is returned exactly once and is never stored.** If the admin
        loses it before passing it on, it has to be reissued — which is
        the correct trade: a token that could be re-read from storage
        would be a password an admin can look up.

        THE ROLE IS ASSIGNED HERE, by the admin. The requester never
        supplies one — `submit()` has no role parameter at all, so there
        is nothing to tamper with rather than something to ignore.
        """
        # Validate the RAW input before normalising. normalise_role() is
        # for reading STORED roles defensively — an unknown one reads as
        # the least privileged. Applying that to admin INPUT would turn a
        # typo ("amdin") into a silent downgrade to rep, and the admin
        # would never learn their approval did something else.
        raw = (role or "").strip().lower()
        if raw not in ROLES:
            raise RequestError(
                f"Role must be one of {', '.join(ROLES)}, got {role!r}.")
        role = normalise_role(raw)
        if admin is None:
            raise RequestError("An approval must be attributable to an admin.")

        token = secrets.token_urlsafe(32)
        expires = datetime.now() + SETUP_TOKEN_TTL

        with self._lock():
            rows = self._read()
            row = _find(rows, request_id)
            if row["state"] != PENDING:
                raise RequestError(
                    f"That request is already {row['state']}"
                    + _decided_by(row) + ".")
            row.update({
                "state": APPROVED,
                "assigned_role": role,
                "decided_by": admin.id,
                "decided_by_username": admin.username,
                "decided_at": datetime.now().isoformat(),
                "setup_token_hash": _hash_token(token),
                "setup_token_expires_at": expires.isoformat(),
            })
            self._write(rows)
            return {"request": _public(row), "setup_token": token,
                    "expires_at": expires.isoformat()}

    def deny(self, request_id: str, admin, reason: Optional[str] = None) -> Dict:
        """Deny, and RECORD it. Never deletes the row."""
        if admin is None:
            raise RequestError("A denial must be attributable to an admin.")
        with self._lock():
            rows = self._read()
            row = _find(rows, request_id)
            if row["state"] != PENDING:
                raise RequestError(
                    f"That request is already {row['state']}"
                    + _decided_by(row) + ".")
            row.update({
                "state": DENIED,
                "decided_by": admin.id,
                "decided_by_username": admin.username,
                "decided_at": datetime.now().isoformat(),
                "denial_reason": (reason or "").strip()[:MAX_REASON_LENGTH] or None,
            })
            self._write(rows)
            return _public(row)

    def reissue(self, request_id: str, admin) -> Dict:
        """Mint a fresh token for an already-approved request.

        The old token stops working immediately — the stored hash is
        replaced, not added to. An admin who lost a token has one way
        forward, and it invalidates what they lost.
        """
        if admin is None:
            raise RequestError("A reissue must be attributable to an admin.")
        token = secrets.token_urlsafe(32)
        expires = datetime.now() + SETUP_TOKEN_TTL
        with self._lock():
            rows = self._read()
            row = _find(rows, request_id)
            if row["state"] != APPROVED:
                raise RequestError(
                    f"Only an approved request can have a token reissued; "
                    f"that one is {row['state']}.")
            row["setup_token_hash"] = _hash_token(token)
            row["setup_token_expires_at"] = expires.isoformat()
            self._write(rows)
            return {"request": _public(row), "setup_token": token,
                    "expires_at": expires.isoformat()}

    # -- redemption -----------------------------------------------------

    def peek_token(self, token: str) -> Dict:
        """Validate a token WITHOUT consuming it, so the set-password page
        can be rendered before the password is chosen.

        Raises RequestError with a reason the holder can act on.
        """
        if not token:
            raise RequestError("No setup link was supplied.")
        digest = _hash_token(token)
        for row in self._read():
            if row.get("setup_token_hash") != digest:
                continue
            if row["state"] == REDEEMED:
                raise RequestError(
                    "This setup link has already been used. If that was not "
                    "you, tell an admin immediately.")
            if row["state"] != APPROVED:
                raise RequestError("This setup link is no longer valid.")
            if not _after(row.get("setup_token_expires_at"), datetime.now()):
                raise RequestError(
                    "This setup link has expired. Ask an admin to reissue it.")
            return _public(row)
        raise RequestError("This setup link is not valid.")

    def redeem(self, token: str, username: str, password: str,
               user_store) -> Dict:
        """Consume the token and create the account. Single use.

        The token is consumed and the account created under ONE lock
        acquisition. Two simultaneous redemptions of the same token
        cannot both succeed: the second finds the state already REDEEMED.
        """
        digest = _hash_token(token or "")
        with self._lock():
            rows = self._read()
            row = None
            for candidate in rows:
                if candidate.get("setup_token_hash") == digest:
                    row = candidate
                    break
            if row is None:
                raise RequestError("This setup link is not valid.")
            if row["state"] == REDEEMED:
                raise RequestError(
                    "This setup link has already been used. If that was not "
                    "you, tell an admin immediately.")
            if row["state"] != APPROVED:
                raise RequestError("This setup link is no longer valid.")
            if not _after(row.get("setup_token_expires_at"), datetime.now()):
                raise RequestError(
                    "This setup link has expired. Ask an admin to reissue it.")

            # Create the account first: if this raises (weak password,
            # duplicate username) the token must stay usable so the person
            # can try again. Consuming it first would burn the token on a
            # typo and require an admin to reissue.
            try:
                user = user_store.create(
                    username=username, password=password,
                    role=row["assigned_role"],
                    display_name=row.get("name"))
            except UserError as exc:
                raise RequestError(str(exc)) from exc

            row["state"] = REDEEMED
            # The hash is DELIBERATELY RETAINED. Erasing it would make a
            # replayed link indistinguishable from a made-up one, and
            # "this link has already been used — if that was not you,
            # tell an admin" is the only signal anyone gets that a setup
            # link leaked. Retaining it costs nothing: it is a hash, not
            # the token, and redemption is gated on `state` above — which
            # is checked before the expiry and before anything is
            # created.
            row["redeemed_at"] = datetime.now().isoformat()
            row["created_user_id"] = user.id
            self._write(rows)
            return {"request": _public(row), "user": user.public()}


def _find(rows: List[Dict], request_id: str) -> Dict:
    for row in rows:
        if row.get("id") == request_id:
            return row
    raise RequestError("No such request.")


def _decided_by(row: Dict) -> str:
    who = row.get("decided_by_username")
    when = row.get("decided_at")
    return f" ({who} at {when})" if who else ""


def _public(row: Dict) -> Dict:
    """The shape any API returns or any page renders.

    The token hash and its expiry are DROPPED. The hash is not directly
    usable, but publishing it would let anyone who saw the page confirm a
    guessed token offline, and there is no reason to publish it at all.
    """
    out = dict(row)
    out.pop("setup_token_hash", None)
    # "Live" means REDEEMABLE, which requires the state to still be
    # APPROVED. The hash is retained after redemption so a replay can be
    # identified (see redeem), so its presence alone is not enough.
    out["has_live_token"] = bool(
        row.get("state") == APPROVED
        and row.get("setup_token_hash")
        and _after(row.get("setup_token_expires_at"), datetime.now()))
    out.pop("setup_token_expires_at", None)
    return out
