"""
User accounts, password hashing, and the Telegram identity binding.

WHY THIS EXISTS
---------------
Several people work the same lead list. Until now nothing recorded WHO
did anything: a listing was "alerted" or "pushed", never "contacted by
Dana at 14:12". The referral fee depends on being able to answer "who
messaged this seller, and when" months after the fact, and that answer
has to come off the record rather than out of someone's memory.

This module owns identity. `contact_status.py` owns what identities DID.

PASSWORD STORAGE
----------------
scrypt (RFC 7914) via hashlib, from the standard library. Per-user random
salt, parameters stored alongside the hash so they can be raised later
without invalidating existing accounts.

Why not bcrypt/argon2: they are better-known but need a dependency, and
this is a handful of internal accounts behind a login on a small team's
network. scrypt at n=2**14 is memory-hard and vastly beyond what this
threat model needs. Why not PBKDF2: it is GPU-friendly and scrypt is not,
for the same amount of code.

NO PLAINTEXT ANYWHERE. A password is hashed in `set_password` and is
never stored, logged, echoed to a template, or returned by any function
in this module. `User.to_dict()` — the shape written to disk and the
shape any API returns — has no field that can carry one.

VERIFICATION IS CONSTANT-TIME. `hmac.compare_digest`, and an unknown
username still performs a full hash so that a wrong-user and a
wrong-password response take the same time.

See tests/test_users.py.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime
from typing import Dict, List, Optional

from paths import DATA_DIR
from filelock_compat import FileLock

USERS_FILENAME = "users.json"

ROLE_ADMIN = "admin"
ROLE_MANAGER = "manager"
ROLE_REP = "rep"

# Ordered least- to most-privileged. The order is load-bearing: `at_least`
# compares by index, so inserting a role in the wrong place silently
# changes what everyone can do.
ROLES = (ROLE_REP, ROLE_MANAGER, ROLE_ADMIN)

# The pre-roles account type. Accounts created before manager/rep existed
# carry "user"; they are read as `rep` — the least-privileged reading.
# Widening someone's access during a migration is not a migration, it is
# a privilege escalation nobody asked for.
LEGACY_ROLE_USER = "user"
ROLE_ALIASES = {LEGACY_ROLE_USER: ROLE_REP}


def normalise_role(role: str) -> str:
    """Map a stored role onto a current one. Unknown roles read as the
    least privileged, for the same reason as above."""
    role = (role or "").strip().lower()
    role = ROLE_ALIASES.get(role, role)
    return role if role in ROLES else ROLE_REP


def at_least(role: str, minimum: str) -> bool:
    """True when `role` is at or above `minimum` in the hierarchy."""
    return ROLES.index(normalise_role(role)) >= ROLES.index(minimum)

# scrypt parameters. n is the cost; raising it later is safe because every
# stored hash records the parameters it was created with.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16

MIN_PASSWORD_LENGTH = 12

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,30}$")


class UserError(ValueError):
    """A user-management operation was refused. The message is safe to
    show to whoever attempted it."""


def users_path(data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or DATA_DIR, USERS_FILENAME)


# --- password hashing --------------------------------------------------

def hash_password(password: str) -> Dict:
    """Return a self-describing hash record. Never returns the password."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise UserError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                             n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                             dklen=SCRYPT_DKLEN)
    return {
        "algorithm": "scrypt",
        "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "dklen": SCRYPT_DKLEN,
        "salt": salt.hex(),
        "hash": derived.hex(),
    }


def verify_password(password: str, record: Optional[Dict]) -> bool:
    """Constant-time check of `password` against a stored hash record.

    A missing or malformed record still performs a full scrypt derivation
    against a dummy salt before returning False, so "no such user" and
    "wrong password" cost the same wall-clock time and cannot be told
    apart by timing.
    """
    if not isinstance(record, dict) or record.get("algorithm") != "scrypt":
        _dummy_derive(password)
        return False
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
        derived = hashlib.scrypt(
            (password or "").encode("utf-8"), salt=salt,
            n=int(record["n"]), r=int(record["r"]), p=int(record["p"]),
            dklen=int(record["dklen"]))
    except (KeyError, ValueError, TypeError):
        _dummy_derive(password)
        return False
    return hmac.compare_digest(derived, expected)


def _dummy_derive(password) -> None:
    """Burn the same work as a real verification, so a nonexistent
    username is not detectable by response time."""
    hashlib.scrypt((password or "").encode("utf-8") if isinstance(password, str)
                   else b"", salt=b"\x00" * SALT_BYTES,
                   n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN)


# --- the user record ---------------------------------------------------

class User:
    def __init__(self, **kw):
        self.id: str = kw.get("id") or secrets.token_hex(8)
        self.username: str = kw["username"]
        self.display_name: str = kw.get("display_name") or kw["username"]
        self.role: str = normalise_role(kw.get("role", ROLE_REP))
        self.active: bool = kw.get("active", True)
        self.created_at: str = kw.get("created_at") or datetime.now().isoformat()
        self.password: Optional[Dict] = kw.get("password")
        # Telegram numeric user id, bound by an admin. See the module
        # docstring in telegram_identity.py for why this is explicit
        # rather than inferred.
        self.telegram_user_id: Optional[int] = kw.get("telegram_user_id")
        self.last_login_at: Optional[str] = kw.get("last_login_at")

    def to_dict(self) -> Dict:
        """The on-disk and over-the-wire shape.

        There is no plaintext field here and there must never be one. The
        `password` value is a scrypt record — salt and digest — which is
        not reversible."""
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "active": self.active,
            "created_at": self.created_at,
            "password": self.password,
            "telegram_user_id": self.telegram_user_id,
            "last_login_at": self.last_login_at,
        }

    def public(self) -> Dict:
        """The shape safe to return from an HTTP endpoint or render.

        Drops the password record entirely. Not redacted — absent. A
        redacted field is a field someone can accidentally un-redact.
        """
        data = self.to_dict()
        data.pop("password", None)
        return data

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def is_manager(self) -> bool:
        """Manager OR admin. Admins are supersets of managers — a check
        written as `role == "manager"` would exclude admins, which is
        never what anyone means."""
        return at_least(self.role, ROLE_MANAGER)

    def can(self, minimum: str) -> bool:
        return at_least(self.role, minimum)


# --- the store ---------------------------------------------------------

class UserStore:
    """Users on disk, guarded by the same file lock discipline as the
    listing store."""

    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or DATA_DIR
        self.path = users_path(self.data_dir)
        self.lock_path = os.path.join(self.data_dir, ".users.lock")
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
            # A corrupt user file must not silently become "no users",
            # which would look identical to a fresh install and let the
            # bootstrap path create a new admin. Refuse instead.
            raise UserError(
                f"{self.path} exists but could not be read. Refusing to "
                "continue: an unreadable user file must not be mistaken for "
                "an empty one. Restore it from backup.")

    def _write(self, rows: List[Dict]) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # -- reads ----------------------------------------------------------

    def all(self) -> List[User]:
        return [User(**row) for row in self._read()]

    def get(self, user_id: str) -> Optional[User]:
        for row in self._read():
            if row.get("id") == user_id:
                return User(**row)
        return None

    def by_username(self, username: str) -> Optional[User]:
        target = (username or "").strip().lower()
        for row in self._read():
            if row.get("username") == target:
                return User(**row)
        return None

    def by_telegram_id(self, telegram_user_id) -> Optional[User]:
        """The account bound to a Telegram numeric id, or None.

        None means "this Telegram user is not linked to an account", and
        the caller must refuse to record an action rather than attribute
        it to nobody. See telegram_identity.py.
        """
        if telegram_user_id is None:
            return None
        try:
            target = int(telegram_user_id)
        except (TypeError, ValueError):
            return None
        for row in self._read():
            if row.get("telegram_user_id") == target:
                return User(**row)
        return None

    def count(self) -> int:
        return len(self._read())

    # -- writes ---------------------------------------------------------

    def create(self, username: str, password: str, role: str = ROLE_REP,
               display_name: Optional[str] = None,
               telegram_user_id=None) -> User:
        username = (username or "").strip().lower()
        if not USERNAME_RE.match(username):
            raise UserError(
                "Username must be 2-31 characters: lowercase letters, digits, "
                "dot, underscore or hyphen, starting with a letter or digit.")
        if role not in ROLES:
            raise UserError(f"Role must be one of {', '.join(ROLES)}.")
        # Hash BEFORE taking the lock: scrypt is deliberately slow and
        # holding a global write lock for it would serialise every other
        # store operation behind account creation.
        password_record = hash_password(password)
        with self._lock():
            rows = self._read()
            if any(r.get("username") == username for r in rows):
                raise UserError(f"A user named {username!r} already exists.")
            user = User(username=username, role=role,
                        display_name=display_name or username,
                        password=password_record,
                        telegram_user_id=_coerce_telegram_id(telegram_user_id))
            if user.telegram_user_id is not None:
                _assert_telegram_id_free(rows, user.telegram_user_id, None)
            rows.append(user.to_dict())
            self._write(rows)
        return user

    def set_password(self, user_id: str, password: str) -> None:
        password_record = hash_password(password)
        with self._lock():
            rows = self._read()
            for row in rows:
                if row.get("id") == user_id:
                    row["password"] = password_record
                    self._write(rows)
                    return
        raise UserError("No such user.")

    def set_telegram_id(self, user_id: str, telegram_user_id) -> None:
        """Bind (or clear) a Telegram numeric id on an account.

        One id maps to at most one account: a shared Telegram identity
        would make every attribution through it ambiguous, which is the
        exact thing this feature exists to prevent.
        """
        value = _coerce_telegram_id(telegram_user_id)
        with self._lock():
            rows = self._read()
            if value is not None:
                _assert_telegram_id_free(rows, value, user_id)
            for row in rows:
                if row.get("id") == user_id:
                    row["telegram_user_id"] = value
                    self._write(rows)
                    return
        raise UserError("No such user.")

    def set_active(self, user_id: str, active: bool) -> None:
        """Deactivate or reactivate an account.

        Deactivation is how a user is REMOVED. The record is never
        deleted, because every status change in contact_status.py
        references a user id, and deleting the user would orphan an
        attribution trail whose whole purpose is to be readable months
        later. A deactivated user cannot log in and cannot act.
        """
        with self._lock():
            rows = self._read()
            for row in rows:
                if row.get("id") == user_id:
                    if not active and row.get("role") == ROLE_ADMIN:
                        remaining = [
                            r for r in rows
                            if r.get("role") == ROLE_ADMIN and r.get("active", True)
                            and r.get("id") != user_id
                        ]
                        if not remaining:
                            raise UserError(
                                "This is the last active admin. Deactivating "
                                "it would lock everyone out of user "
                                "management. Promote another admin first.")
                    row["active"] = bool(active)
                    self._write(rows)
                    return
        raise UserError("No such user.")

    def set_role(self, user_id: str, role: str) -> None:
        if role not in ROLES:
            raise UserError(f"Role must be one of {', '.join(ROLES)}.")
        with self._lock():
            rows = self._read()
            for row in rows:
                if row.get("id") == user_id:
                    if role != ROLE_ADMIN and row.get("role") == ROLE_ADMIN:
                        remaining = [
                            r for r in rows
                            if r.get("role") == ROLE_ADMIN and r.get("active", True)
                            and r.get("id") != user_id
                        ]
                        if not remaining:
                            raise UserError(
                                "This is the last active admin. Demoting it "
                                "would lock everyone out of user management.")
                    row["role"] = role
                    self._write(rows)
                    return
        raise UserError("No such user.")

    def record_login(self, user_id: str) -> None:
        with self._lock():
            rows = self._read()
            for row in rows:
                if row.get("id") == user_id:
                    row["last_login_at"] = datetime.now().isoformat()
                    self._write(rows)
                    return

    # -- authentication -------------------------------------------------

    def authenticate(self, username: str, password: str) -> Optional[User]:
        """Return the user on a correct password, else None.

        Returns None — never a reason — for every failure mode: unknown
        user, wrong password, deactivated account. The caller shows one
        message. Distinguishing them tells an attacker which usernames
        exist.
        """
        user = self.by_username(username)
        if user is None:
            _dummy_derive(password)   # same cost as a real check
            return None
        if not verify_password(password, user.password):
            return None
        if not user.active:
            return None
        return user


def _coerce_telegram_id(value) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise UserError(
            "A Telegram user id is a number. Find it by having the person "
            "message the bot, then reading message.from.id from getUpdates.")


def _assert_telegram_id_free(rows: List[Dict], telegram_id: int,
                             own_user_id: Optional[str]) -> None:
    for row in rows:
        if row.get("telegram_user_id") == telegram_id and row.get("id") != own_user_id:
            raise UserError(
                f"Telegram id {telegram_id} is already bound to "
                f"{row.get('username')!r}. One Telegram account maps to one "
                "user, or attributions through it would be ambiguous.")
