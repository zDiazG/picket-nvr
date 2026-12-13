"""Accounts, passwords, sessions and the sign-in throttle."""

from __future__ import annotations

import contextlib
import hashlib
import base64
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .access_journal import FILE_NAME as JOURNAL_FILE, AccessJournal, JournalError
from .config import SessionConfig
from .common_passwords import COMMON_PASSWORDS
from .db import Database

USER_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")      # any stored name, older accounts included
NEW_USER_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")   # names of new accounts
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")
MIN_PASSWORD = 12
MAX_PASSWORD = 256
ROLES = ("admin", "viewer")
STATUSES = ("active", "pending", "disabled")
ACTIONS = ("view_live", "view_archive", "ptz")   # grantable actions; an admin holds all of them
DEFAULT_GRANT = ("view_live", "view_archive")      # what the command line and tests grant without a list
REGISTRATION = ("approval", "disabled")
MEDIA_INDEX_SECONDS = 7 * 24 * 3600
RECENT_CLIP_SECONDS = 24 * 3600   # how long after it ends a clip stays open to the live grant
MAX_PENDING_USERS = 200   # sign-ups waiting for an admin; more are dropped with the usual answer

_HASHER = PasswordHasher()   # argon2-cffi defaults: Argon2id, RFC 9106 low-memory profile


class AccountError(ValueError):
    """A request the account store refuses; the message is safe to show. `code` is the API error code."""

    def __init__(self, message: str, code: str = "invalid_request") -> None:
        super().__init__(message)
        self.code = code


class Conflict(AccountError):
    """The request conflicts with stored state (409)."""


class NotFound(AccountError):
    def __init__(self) -> None:
        super().__init__("no such user", "not_found")


def utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_password(password: str, user_name: str | None = None) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountError(f"the password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters", "password_too_short")
    folded = password.lower()
    if folded in COMMON_PASSWORDS or len(set(folded)) <= 2 or (user_name and len(user_name) >= 4 and user_name.lower() in folded):
        raise AccountError("that password is too common or too close to the user name", "password_too_common")


def check_new_user_name(user_name: str) -> None:
    if not NEW_USER_NAME.match(user_name):
        raise AccountError("the user name must be 3 to 32 lowercase letters, digits, dot, dash or underscore")


def check_email(email: str) -> None:
    if not 3 <= len(email) <= 254 or not EMAIL.match(email):
        raise AccountError("the e-mail address is not valid")


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def emergency_verifier(password: str) -> str:
    """Scrypt verifier shared with the storage node's emergency account checker."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, dklen=32,
                            maxmem=128 * (2**15) * 8 * 2 + (1 << 20))
    def encode(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")
    return f"scrypt:32768:8:1:{encode(salt)}:{encode(digest)}"


# A hash of a random password, verified when the user name is unknown so timing is the same.
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(16))


def verify_password(stored: str | None, password: str) -> tuple[bool, bool]:
    """Returns (matches, needs_rehash). Spends the same time for an unknown user."""
    try:
        _HASHER.verify(stored or _DUMMY_HASH, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    if stored is None:
        return False, False
    return True, _HASHER.check_needs_rehash(stored)


@dataclass(frozen=True)
class User:
    id: str
    user_name: str
    display_name: str | None
    role: str
    status: str = "active"
    must_change_password: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin" and self.status == "active"


@dataclass(frozen=True)
class Session:
    user: User
    token_hash: str
    csrf_token: str
    created: int
    last_seen: int
    absolute_expires: int
    recent_until: int


def _user(row) -> User:
    return User(row["id"], row["user_name"], row["display_name"], row["role"], row["status"],
                bool(row["must_change_password"]))


def user_body(row) -> dict:
    """The contract's User object. No password hash, ever."""
    return {"id": row["id"], "user_name": row["user_name"], "display_name": row["display_name"],
            "email": row["email"], "email_verified": bool(row["email_verified"]), "roles": [row["role"]],
            "status": row["status"], "enabled": row["status"] == "active", "totp_enabled": False,
            "must_change_password": bool(row["must_change_password"]), "created_utc": row["created_utc"],
            "updated_utc": row["updated_utc"] or row["created_utc"], "last_sign_in_utc": row["last_sign_in_utc"]}


def _active_admins(db, excluding: str | None = None) -> int:
    return db.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND status='active' AND id IS NOT ?",
                      (excluding,)).fetchone()[0]


class Accounts:
    def __init__(self, db: Database, config: SessionConfig, now=time.time) -> None:
        self.db = db
        self.config = config
        self.now = now
        # Beside the database: every removal of access is journaled before it is committed.
        self.journal = AccessJournal(db.path.parent / JOURNAL_FILE, now, database=db.path)

    # -- users -------------------------------------------------------------------------------
    def user_count(self) -> int:
        with self.db.connect() as db:
            return db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def pending_count(self) -> int:
        with self.db.connect() as db:
            return db.execute("SELECT COUNT(*) FROM users WHERE status='pending'").fetchone()[0]

    def create_user(self, user_name: str, password: str, role: str, display_name: str | None = None,
                    only_if_empty: bool = False, email: str | None = None, status: str = "active",
                    must_change_password: bool = False, new_name_rules: bool = False) -> User:
        """Raises AccountError for bad input, Conflict for a taken name or e-mail, FileExistsError
        when `only_if_empty` and a user exists."""
        (check_new_user_name if new_name_rules else self._check_any_name)(user_name)
        if role not in ROLES:
            raise AccountError("the role must be admin or viewer", "unsupported_role")
        if display_name is not None and len(display_name) > 100:
            raise AccountError("the display name is at most 100 characters")
        if email is not None:
            check_email(email)
        check_password(password, user_name)
        password_hash = hash_password(password)   # slow; done outside the write lock
        emergency_hash = emergency_verifier(password)
        user = User(str(uuid.uuid4()), user_name, display_name, role, status, must_change_password)
        now = utc(self.now())
        with self.db.connect() as db:
            if only_if_empty and db.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
                raise FileExistsError("setup is already complete")
            if db.execute("SELECT 1 FROM users WHERE lower(user_name)=lower(?)", (user_name,)).fetchone():
                raise Conflict("that user name is taken", "user_name_taken")
            if email and db.execute("SELECT 1 FROM users WHERE lower(email)=lower(?)", (email,)).fetchone():
                raise Conflict("that e-mail address is taken", "email_taken")
            db.execute("INSERT INTO users(id, user_name, display_name, password_hash, role, created_utc, email, "
                       "status, must_change_password, updated_utc, emergency_verifier) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (user.id, user.user_name, user.display_name, password_hash, role, now, email, status,
                        int(must_change_password), now, emergency_hash))
        return user

    @staticmethod
    def _check_any_name(user_name: str) -> None:
        if not USER_NAME.match(user_name):
            raise AccountError("the user name must be lowercase letters, digits, dot, dash or underscore")

    def get_user(self, user_id: str) -> dict:
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise NotFound()
        return user_body(row)

    def list_users(self, status: str | None, after: str | None, limit: int) -> tuple[list[dict], str | None]:
        query, args = "SELECT * FROM users WHERE 1=1", []
        if status:
            query, args = query + " AND status=?", args + [status]
        if after:
            query, args = query + " AND user_name > ?", args + [after]
        with self.db.connect() as db:
            rows = db.execute(query + " ORDER BY user_name LIMIT ?", (*args, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        return [user_body(r) for r in rows], (rows[-1]["user_name"] if more else None)

    def update_user(self, user_id: str, *, display_name=..., email=..., role=..., status=...) -> dict:
        """Partial change. Guards: a pending user is changed only by approve/reject; the last active
        admin keeps role admin and status active. Ends the user's sessions on disable or demotion."""
        if role is not ... and role not in ROLES:
            raise AccountError("the role must be admin or viewer", "unsupported_role")
        if status is not ... and status not in ("active", "disabled"):
            raise AccountError("the status must be active or disabled")
        if email is not ... and email is not None:
            check_email(email)
        if display_name is not ... and display_name is not None and len(display_name) > 100:
            raise AccountError("the display name is at most 100 characters")
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise NotFound()
            if row["status"] == "pending":
                raise Conflict("approve or reject a pending user first", "user_pending")
            new_role = row["role"] if role is ... else role
            new_status = row["status"] if status is ... else status
            was_admin = row["role"] == "admin" and row["status"] == "active"
            if was_admin and (new_role != "admin" or new_status != "active") and _active_admins(db, user_id) == 0:
                raise Conflict("the last active admin cannot be demoted or disabled", "last_admin")
            sets, args = [], []
            if display_name is not ...:
                sets, args = sets + ["display_name=?"], args + [display_name]
            if email is not ... and email != row["email"]:
                if email and db.execute("SELECT 1 FROM users WHERE lower(email)=lower(?) AND id<>?",
                                        (email, user_id)).fetchone():
                    raise Conflict("that e-mail address is taken", "email_taken")
                sets, args = sets + ["email=?", "email_verified=0"], args + [email]
            sets += ["role=?", "status=?", "updated_utc=?"]
            args += [new_role, new_status, utc(self.now())]
            # Only a change that takes access away is journaled: a demotion from admin, or a status other than active.
            revoked = {}
            if row["role"] == "admin" and new_role != "admin":
                revoked["role"] = new_role
            if new_status != "active" and new_status != row["status"]:
                revoked["status"] = new_status
            if revoked:
                self.journal.record("user", user_id=user_id, **revoked)
            db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, user_id))
            if (row["role"] == "admin" and new_role != "admin") or new_status != "active":
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return user_body(row)

    def delete_user(self, user_id: str) -> None:
        with self.db.connect() as db:
            row = db.execute("SELECT role, status FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise NotFound()
            if row["role"] == "admin" and row["status"] == "active" and _active_admins(db, user_id) == 0:
                raise Conflict("the last active admin cannot be deleted", "last_admin")
            self.journal.record("user", user_id=user_id, deleted=True)
            db.execute("DELETE FROM users WHERE id=?", (user_id,))

    def approve(self, user_id: str, role: str, grants: list[tuple[str, list[str]]]) -> dict:
        if role not in ROLES:
            raise AccountError("the role must be admin or viewer", "unsupported_role")
        self._check_grants(grants)   # refused before anything changes
        with self.db.connect() as db:
            row = db.execute("SELECT status FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise NotFound()
            if row["status"] != "pending":
                raise Conflict("only a pending user can be approved", "not_pending")
            db.execute("UPDATE users SET status='active', role=?, updated_utc=? WHERE id=?",
                       (role, utc(self.now()), user_id))
            self._replace_grants(db, user_id, grants)
            row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return user_body(row)

    def reject(self, user_id: str) -> None:
        with self.db.connect() as db:
            row = db.execute("SELECT status FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise NotFound()
            if row["status"] != "pending":
                raise Conflict("only a pending user can be rejected", "not_pending")
            self.journal.record("user", user_id=user_id, deleted=True)
            db.execute("DELETE FROM users WHERE id=?", (user_id,))

    @contextlib.contextmanager
    def _password_transaction(self, user_id: str, password_hash: str, emergency_hash: str,
                              must_change: bool | None):
        """One immediate transaction that journals a password change before the database changes, then yields the
        connection for the update. The previous hash, verifier and must-change flag are read in the same transaction.
        If the change fails after the entry is written, a compensating entry with the previous values is written
        (best effort): the database keeps the old password, so the journal must say so too. When that entry cannot
        be written either, the journal keeps the new password; the README says so. A None must_change keeps the
        stored flag."""
        journaled, previous = False, None
        try:
            with self.db.connect() as db:
                previous = db.execute("SELECT password_hash, emergency_verifier, must_change_password FROM users "
                                      "WHERE id=?", (user_id,)).fetchone()
                if previous is None:
                    raise NotFound()
                flag = bool(previous["must_change_password"]) if must_change is None else must_change
                self.journal.record("password", user_id=user_id, password_hash=password_hash,
                                    emergency_verifier=emergency_hash, must_change_password=flag)
                journaled = True
                yield db
        except BaseException:
            if journaled:
                with contextlib.suppress(JournalError):
                    self.journal.record("password", user_id=user_id, password_hash=previous["password_hash"],
                                        emergency_verifier=previous["emergency_verifier"],
                                        must_change_password=bool(previous["must_change_password"]))
            raise

    def reset_password(self, user_id: str, password: str) -> None:
        """An admin sets a temporary password; the user must change it at next sign-in."""
        with self.db.connect() as db:
            row = db.execute("SELECT user_name FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise NotFound()
        check_password(password, row["user_name"])
        password_hash = hash_password(password)
        emergency_hash = emergency_verifier(password)
        with self._password_transaction(user_id, password_hash, emergency_hash, True) as db:
            db.execute("UPDATE users SET password_hash=?, emergency_verifier=?, must_change_password=1, "
                       "updated_utc=? WHERE id=?", (password_hash, emergency_hash, utc(self.now()), user_id))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def change_own_password(self, session: "Session", current: str, new: str) -> None:
        """Checks the current password, ends every other session and clears must_change_password."""
        with self.db.connect() as db:
            row = db.execute("SELECT password_hash, user_name FROM users WHERE id=?", (session.user.id,)).fetchone()
        if row is None or not verify_password(row["password_hash"], current)[0]:
            raise AccountError("the current password is not correct", "invalid_credentials")
        if new == current:
            raise AccountError("the new password must differ from the current one")
        check_password(new, row["user_name"])
        password_hash = hash_password(new)
        emergency_hash = emergency_verifier(new)
        with self._password_transaction(session.user.id, password_hash, emergency_hash, False) as db:
            db.execute("UPDATE users SET password_hash=?, emergency_verifier=?, must_change_password=0, "
                       "updated_utc=? WHERE id=?", (password_hash, emergency_hash, utc(self.now()), session.user.id))
            db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (session.user.id, session.token_hash))

    def check_password_of(self, user: User, password: str) -> bool:
        with self.db.connect() as db:
            row = db.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()
        return verify_password(row["password_hash"] if row else None, password)[0]

    def revoke_sessions(self, user_id: str) -> None:
        with self.db.connect() as db:
            if db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone() is None:
                raise NotFound()
            self.journal.record("sessions", user_id=user_id)
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def set_password(self, user_name: str, password: str) -> None:
        check_password(password, user_name)
        password_hash = hash_password(password)
        emergency_hash = emergency_verifier(password)
        with self.db.connect() as db:
            row = db.execute("SELECT id FROM users WHERE user_name=?", (user_name,)).fetchone()
        if row is None:
            raise AccountError("no such user")
        # The command sets the password only, so the stored must-change flag is journaled and kept.
        with self._password_transaction(row["id"], password_hash, emergency_hash, None) as db:
            db.execute("UPDATE users SET password_hash=?, emergency_verifier=?, updated_utc=? WHERE id=?",
                       (password_hash, emergency_hash, utc(self.now()), row["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))

    def authenticate(self, user_name: str, password: str) -> User | None:
        """None for a wrong password, an unknown name, or an account that is not active."""
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM users WHERE lower(user_name)=lower(?)", (user_name,)).fetchone()
        matches, rehash = verify_password(row["password_hash"] if row else None, password)
        if not matches or row["status"] != "active":
            return None
        emergency_hash = emergency_verifier(password) if row["emergency_verifier"] is None else None
        refreshed_hash = hash_password(password) if rehash else None
        with self.db.connect() as db:
            changed = db.execute(
                "UPDATE users SET emergency_verifier=COALESCE(emergency_verifier, ?), "
                "password_hash=COALESCE(?, password_hash), last_sign_in_utc=? "
                "WHERE id=? AND password_hash=? AND status='active'",
                (emergency_hash, refreshed_hash, utc(self.now()), row["id"], row["password_hash"])).rowcount
            if not changed:
                return None
        return _user(row)

    # -- grants ------------------------------------------------------------------------------
    @staticmethod
    def _check_grants(grants: list[tuple[str, list[str]]]) -> None:
        for _camera, actions in grants:
            if not set(actions) <= set(ACTIONS):
                raise AccountError("this hub supports only view_live, view_archive and ptz", "unsupported_action")

    def _replace_grants(self, db, user_id: str, grants: list[tuple[str, list[str]]]) -> None:
        self._check_grants(grants)
        before = {(r["camera_id"], r["action"]) for r in
                  db.execute("SELECT camera_id, action FROM grants WHERE user_id=?", (user_id,))}
        wanted = {(camera_id, action) for camera_id, actions in grants for action in actions}
        # Only removals are journaled. A grant made after a backup is not restored, which fails closed.
        for camera_id, action in sorted(before - wanted):
            self.journal.record("grant", user_id=user_id, camera_id=camera_id, action=action)
        db.execute("DELETE FROM grants WHERE user_id=?", (user_id,))
        for camera_id, action in sorted(wanted):
            db.execute("INSERT OR IGNORE INTO grants(user_id, camera_id, action) VALUES (?,?,?)",
                       (user_id, camera_id, action))

    def revoke_camera_grants(self, db, camera_id: str) -> None:
        """Remove every grant on a camera that is being removed, and journal each one as revoked."""
        rows = db.execute("SELECT user_id, action FROM grants WHERE camera_id=?", (camera_id,)).fetchall()
        for row in rows:
            self.journal.record("grant", user_id=row["user_id"], camera_id=camera_id, action=row["action"])
        db.execute("DELETE FROM grants WHERE camera_id=?", (camera_id,))

    def replace_grants(self, user_id: str, grants: list[tuple[str, list[str]]]) -> list[dict]:
        with self.db.connect() as db:
            if db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone() is None:
                raise NotFound()
            self._replace_grants(db, user_id, grants)
        return self.grants_of(user_id)

    def grants_of(self, user_id: str) -> list[dict]:
        return [{"camera_id": g["camera_id"], "actions": g["actions"]} for g in self.list_grants(user_id, None)]

    def list_grants(self, user_id: str | None, camera_id: str | None) -> list[dict]:
        query, args = "SELECT user_id, camera_id, action FROM grants WHERE 1=1", []
        if user_id:
            query, args = query + " AND user_id=?", args + [user_id]
        if camera_id:
            query, args = query + " AND camera_id=?", args + [camera_id]
        with self.db.connect() as db:
            rows = db.execute(query + " ORDER BY user_id, camera_id, action", args).fetchall()
        out: dict[tuple[str, str], list[str]] = {}
        for r in rows:
            out.setdefault((r["user_id"], r["camera_id"]), []).append(r["action"])
        return [{"user_id": u, "camera_id": c, "actions": a} for (u, c), a in out.items()]

    def grant(self, user_name: str, camera_id: str, actions: tuple[str, ...] = DEFAULT_GRANT) -> None:
        if not set(actions) <= set(ACTIONS):
            raise AccountError("unknown action")
        with self.db.connect() as db:
            row = db.execute("SELECT id FROM users WHERE user_name=?", (user_name,)).fetchone()
            if row is None:
                raise AccountError("no such user")
            for action in actions:
                db.execute("INSERT OR IGNORE INTO grants(user_id, camera_id, action) VALUES (?,?,?)",
                           (row["id"], camera_id, action))

    def actions_for(self, user: User, camera_id: str) -> list[str]:
        """The actions the user holds on a camera. An admin holds every action."""
        if user.is_admin:
            return list(ACTIONS)
        with self.db.connect() as db:
            rows = db.execute("SELECT action FROM grants WHERE user_id=? AND camera_id=? ORDER BY action",
                              (user.id, camera_id)).fetchall()
        return [r["action"] for r in rows]

    def granted_cameras(self, user: User) -> set[str]:
        with self.db.connect() as db:
            rows = db.execute("SELECT DISTINCT camera_id FROM grants WHERE user_id=?", (user.id,)).fetchall()
        return {r["camera_id"] for r in rows}

    def emergency_identity_records(self, camera_ids: set[str]) -> list[dict]:
        """Return active emergency identities without email, display name or Hub sessions."""
        with self.db.connect() as db:
            users = db.execute("SELECT id,user_name,role,emergency_verifier FROM users "
                               "WHERE status='active' AND must_change_password=0 "
                               "AND emergency_verifier IS NOT NULL ORDER BY user_name").fetchall()
            result = []
            for row in users:
                if row["role"] == "admin":
                    grants = [{"camera_id": camera, "actions": ["view_live", "view_archive", "ptz"]}
                              for camera in sorted(camera_ids)]
                else:
                    grants = []
                    for grant in db.execute("SELECT camera_id,action FROM grants WHERE user_id=? "
                                            "ORDER BY camera_id,action", (row["id"],)):
                        if grant["camera_id"] in camera_ids:
                            existing = next((item for item in grants if item["camera_id"] == grant["camera_id"]), None)
                            if existing is None:
                                existing = {"camera_id": grant["camera_id"], "actions": []}
                                grants.append(existing)
                            existing["actions"].append(grant["action"])
                result.append({"user_id": row["id"], "user_name": row["user_name"],
                               "verifier": row["emergency_verifier"],
                               "role": row["role"], "grants": grants})
        return result

    # -- settings and audit ------------------------------------------------------------------
    def registration(self) -> str:
        with self.db.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key='registration'").fetchone()
        return row["value"] if row and row["value"] in REGISTRATION else "approval"

    def set_registration(self, value: str) -> None:
        if value not in REGISTRATION:
            raise AccountError("registration must be approval or disabled")
        with self.db.connect() as db:
            db.execute("INSERT INTO settings(key, value) VALUES ('registration', ?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))

    def audit(self, action: str, outcome: str, *, actor: User | None = None, actor_name: str | None = None,
              address: str = "-", target: tuple[str, str] | None = None, request_id: str = "-") -> None:
        with self.db.connect() as db:
            db.execute("INSERT INTO audit(time_utc, actor_user_id, actor_user_name, source_address, action, "
                       "target_type, target_id, outcome, request_id) VALUES (?,?,?,?,?,?,?,?,?)",
                       (utc(self.now()), actor.id if actor else None,
                        actor.user_name if actor else (actor_name[:64] if actor_name else None), address[:45],
                        action, target[0] if target else None, target[1][:64] if target else None, outcome,
                        request_id[:64]))

    def list_audit(self, *, start: str | None, end: str | None, actor_user_id: str | None, action: str | None,
                   outcome: str | None, before_id: int | None, limit: int) -> tuple[list[dict], str | None]:
        query, args = "SELECT * FROM audit WHERE 1=1", []
        for clause, value in (("time_utc >= ?", start), ("time_utc < ?", end), ("actor_user_id = ?", actor_user_id),
                              ("action = ?", action), ("outcome = ?", outcome), ("id < ?", before_id)):
            if value is not None:
                query, args = f"{query} AND {clause}", args + [value]
        with self.db.connect() as db:
            rows = db.execute(query + " ORDER BY id DESC LIMIT ?", (*args, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        entries = [{"id": r["id"], "time_utc": r["time_utc"],
                    "actor": {"user_id": r["actor_user_id"], "user_name": r["actor_user_name"]},
                    "source_address": r["source_address"], "action": r["action"],
                    "target": {"type": r["target_type"], "id": r["target_id"]} if r["target_type"] else None,
                    "outcome": r["outcome"], "request_id": r["request_id"]} for r in rows]
        return entries, (str(rows[-1]["id"]) if more else None)

    # -- sessions ----------------------------------------------------------------------------
    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def open_session(self, user: User) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = int(self.now())
        row = (self._hash(token), user.id, csrf, now, now, now + self.config.absolute_seconds,
               now + self.config.recent_sign_in_seconds)
        with self.db.connect() as db:
            db.execute("DELETE FROM sessions WHERE absolute_expires < ? OR last_seen < ?",
                       (now, now - self.config.idle_seconds))
            # Media IDs are learned from coverage and playlists just before playback; old rows
            # are footage nobody listed for a week, and most of it retention has removed.
            db.execute("DELETE FROM media_cameras WHERE seen < ?", (now - MEDIA_INDEX_SECONDS,))
            db.execute("INSERT INTO sessions(token_hash, user_id, csrf_token, created, last_seen, "
                       "absolute_expires, recent_until) VALUES (?,?,?,?,?,?,?)", row)
        return token, Session(user, row[0], csrf, now, now, row[5], row[6])

    def load_session(self, token: str, *, renew: bool = True) -> Session | None:
        """The live session for a token, or None. `renew=False` checks the session without moving its
        idle timer: a background check, such as a stream asking again, must not keep an unattended
        browser session alive. Expiry, revocation and a disabled account apply either way."""
        now = int(self.now())
        token_hash = self._hash(token)
        with self.db.connect() as db:
            row = db.execute("SELECT s.*, u.user_name, u.display_name, u.role, u.status, u.must_change_password "
                             "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=?",
                             (token_hash,)).fetchone()
            if row is None:
                return None
            if row["status"] != "active":
                db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
                return None
            if row["absolute_expires"] <= now or row["last_seen"] + self.config.idle_seconds <= now:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
                return None
            last_seen = row["last_seen"]
            if renew and now - last_seen >= 30:   # keep write traffic low
                db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, token_hash))
                last_seen = now
        user = User(row["user_id"], row["user_name"], row["display_name"], row["role"], row["status"],
                    bool(row["must_change_password"]))
        return Session(user, token_hash, row["csrf_token"], row["created"], last_seen,
                       row["absolute_expires"], row["recent_until"])

    def close_session(self, token: str) -> None:
        with self.db.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (self._hash(token),))

    def restart_recent_window(self, session: Session) -> Session:
        recent = int(self.now()) + self.config.recent_sign_in_seconds
        with self.db.connect() as db:
            db.execute("UPDATE sessions SET recent_until=? WHERE token_hash=?", (recent, session.token_hash))
        return Session(session.user, session.token_hash, session.csrf_token, session.created, session.last_seen,
                       session.absolute_expires, recent)

    def session_info(self, session: Session, must_change_password: bool | None = None) -> dict:
        change = session.user.must_change_password if must_change_password is None else must_change_password
        return {"state": "password_change_required" if change else "active", "csrf_token": session.csrf_token,
                "idle_expires_utc": utc(session.last_seen + self.config.idle_seconds),
                "absolute_expires_utc": utc(session.absolute_expires),
                "recent_sign_in_until_utc": utc(session.recent_until)}

    # -- who started a manual recording -------------------------------------------------------
    def remember_capture_owner(self, session_id: str, user_id: str, camera_id: str) -> None:
        with self.db.connect() as db:
            db.execute("INSERT OR IGNORE INTO capture_owners(session_id, user_id, camera_id, started_utc) "
                       "VALUES (?,?,?,?)", (session_id, user_id, camera_id,
                                            datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))

    def capture_owners(self, session_ids: list) -> dict[str, str | None]:
        """Display name (or user name) of who started each manual recording; None when the account is gone."""
        ids = sorted({s for s in session_ids if isinstance(s, str)})
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        with self.db.connect() as db:
            rows = db.execute(f"SELECT o.session_id, u.display_name, u.user_name FROM capture_owners o "
                              f"LEFT JOIN users u ON u.id = o.user_id WHERE o.session_id IN ({marks})", ids).fetchall()
        return {r["session_id"]: (r["display_name"] or r["user_name"]) if r["user_name"] else None for r in rows}

    # -- media index -------------------------------------------------------------------------
    def remember_media(self, camera_id: str, media_ids: list[str], recent_until: dict[str, int] | None = None) -> None:
        """Learn which camera each medium belongs to. `recent_until` gives, for a clip, the time
        until which a user with only the live grant may still play it (see `media_access`)."""
        if not media_ids:
            return
        now = int(self.now())
        with self.db.connect() as db:
            db.executemany("INSERT INTO media_cameras(media_id, camera_id, seen, recent_until) VALUES (?,?,?,?) "
                           "ON CONFLICT(media_id) DO UPDATE SET seen=excluded.seen, "
                           "recent_until=MAX(recent_until, excluded.recent_until)",
                           [(m, camera_id, now, (recent_until or {}).get(m, 0)) for m in media_ids])

    def camera_of_media(self, media_id: str) -> str | None:
        found = self.media_access(media_id)
        return found[0] if found else None

    def media_access(self, media_id: str) -> tuple[str, int] | None:
        """(camera id, time until which the live grant is enough) of a medium the hub has listed."""
        with self.db.connect() as db:
            row = db.execute("SELECT camera_id, recent_until FROM media_cameras WHERE media_id=?",
                             (media_id,)).fetchone()
        return (row["camera_id"], row["recent_until"]) if row else None

    def may_play_media(self, user: User, camera_id: str, recent_until: int) -> bool:
        """The archive grant plays any medium of the camera; the live grant plays only a clip
        that ended within RECENT_CLIP_SECONDS. An admin holds both grants."""
        actions = self.actions_for(user, camera_id)
        return "view_archive" in actions or ("view_live" in actions and recent_until > self.now())


class Throttle:
    """Failed attempts per key, in memory. The caller chooses the keys: sign-in uses one per
    (user name, address) pair and one per address; a second, looser instance caps each user name.

    `limit` failures inside `window` seconds lock the key until the oldest one ages out.
    `success` clears one key, so an address cannot reset its own address count.
    """

    def __init__(self, limit: int = 5, window: int = 900, now=time.monotonic) -> None:
        self.limit, self.window, self.now = limit, window, now
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str) -> deque[float]:
        events = self._failures[key]
        cutoff = self.now() - self.window
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            self._failures.pop(key, None)
            return deque()
        return events

    def retry_after(self, *keys: str) -> int:
        """Seconds to wait, 0 when allowed."""
        with self._lock:
            wait = 0.0
            for key in keys:
                events = self._trim(key)
                if len(events) >= self.limit:
                    wait = max(wait, events[0] + self.window - self.now())
            return int(wait) + 1 if wait > 0 else 0

    def failure(self, *keys: str) -> None:
        with self._lock:
            now = self.now()
            for key in keys:
                self._failures[key].append(now)
            if len(self._failures) > 10_000:   # bound memory under a spray of user names
                for key in list(self._failures):
                    self._trim(key)

    def has_failures(self, key: str) -> bool:
        """True when `key` has a failure inside the window."""
        with self._lock:
            return bool(self._trim(key))

    def success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
