"""Break-glass local accounts for the emergency page.

The accounts live in ``<state-dir>/accounts.sqlite3`` on the storage node. There is no
default account and no web sign-up: accounts are created on the host with the command line
(see ``main``). When the node follows a signed identity snapshot from the hub, the snapshot
replaces local account management (see ``AccountStore.replace_federated_snapshot``).

Layout of this module:

1. Limits and patterns.
2. Value types: ``Account``, ``Session`` and the sign-in results.
3. Small pure helpers: password handling, key derivation, address normalization.
4. ``AccountStore``: schema, account management, snapshot sync, sign-in, sessions.
5. The command line.

Design notes:

* Passwords use scrypt (n=2^15, r=8, p=1 by default) with a random salt per account, or
  PBKDF2-HMAC-SHA256 where this Python has no scrypt. The parameters are stored next to each
  hash, so they can be raised later; a successful sign-in rewrites an older hash. A missing,
  disabled or stale account costs the same work as a wrong password.
* Throttling keeps three counters per failure: the (account name, source) pair, the source
  alone and one global counter. The account name alone is never a key, so no device can lock
  the only emergency account out for everyone else. Locks double up to a ceiling, and while
  a lock holds even the correct password is refused, so a lock cannot be used as an oracle.
* A session token is 256 random bits and only its SHA-256 is stored. Signing in always issues
  a new token and ends the one that was presented, so a planted token is never adopted.
  Idle and absolute timeouts apply, and a password, role or enabled change ends every
  session of that account. Each session carries a CSRF token.
* The audit table records sign-ins, lockouts, sign-outs, account changes and PTZ calls, and
  keeps the newest ``MAX_AUDIT_ROWS`` rows.
* Roles are ``viewer`` (playback, live), ``operator`` (adds PTZ) and ``admin`` (adds account
  commands). An account has a camera list or all cameras, and may carry allowed networks.
  Federated accounts instead carry per-camera action grants.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import ipaddress
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

# -- limits and patterns ------------------------------------------------------------------------

ACCOUNTS_FILE = "accounts.sqlite3"
ROLES = ("viewer", "operator", "admin")
PTZ_ROLES = frozenset({"operator", "admin"})
ACTIONS = frozenset({"view_live", "view_archive", "ptz"})

MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_CHARS = 256
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1
PBKDF2_ITERATIONS = 600_000

IDLE_TIMEOUT = 30 * 60
ABSOLUTE_TIMEOUT = 12 * 60 * 60
MAX_SESSIONS_PER_USER = 5

# Per (name, source) and per source: lock after LOCK_AFTER failures, doubling from the base.
LOCK_AFTER = 5
LOCK_BASE_SECONDS = 30
LOCK_MAX_SECONDS = 15 * 60
FAILURE_DECAY_SECONDS = 60 * 60
# One limit over all sources, so a spread of addresses still hits a ceiling.
GLOBAL_LOCK_AFTER = 30
GLOBAL_LOCK_SECONDS = 60
GLOBAL_DECAY_SECONDS = 10 * 60
MAX_THROTTLE_ROWS = 5_000

MAX_AUDIT_ROWS = 20_000
MAX_AUDIT_DETAIL = 200
MAX_ACCESS_ITEMS = 64

USERNAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
CAMERA = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_DUMMY_SALT = b"\x00" * 16

# The only verifier format a snapshot may carry, and the storage role each snapshot role maps to.
_SNAPSHOT_KDF = "scrypt:32768:8:1"
_SNAPSHOT_ROLES = {"admin": "operator", "viewer": "viewer"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, kdf TEXT NOT NULL, salt BLOB NOT NULL, hash BLOB NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('viewer','operator','admin')),
    enabled INTEGER NOT NULL DEFAULT 1,
    session_version INTEGER NOT NULL DEFAULT 1,
    all_cameras INTEGER NOT NULL DEFAULT 1,
    federated INTEGER NOT NULL DEFAULT 0,
    federated_id TEXT,
    created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS user_cameras (
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    camera_id TEXT NOT NULL, PRIMARY KEY(username, camera_id));
CREATE TABLE IF NOT EXISTS user_networks (
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    cidr TEXT NOT NULL, PRIMARY KEY(username, cidr));
CREATE TABLE IF NOT EXISTS user_actions (
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('view_live','view_archive','ptz')),
    PRIMARY KEY(username, camera_id, action));
CREATE TABLE IF NOT EXISTS sessions (
    digest TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    source TEXT NOT NULL, csrf TEXT NOT NULL, session_version INTEGER NOT NULL,
    created REAL NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS throttle (
    kind TEXT NOT NULL, key TEXT NOT NULL, failures INTEGER NOT NULL,
    locked_until REAL NOT NULL, last_fail REAL NOT NULL, PRIMARY KEY(kind, key));
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, username TEXT NOT NULL,
    source TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS identity_snapshot (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), generation INTEGER NOT NULL,
    issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
"""

# Columns added after the first release; databases created earlier get them on open.
_LATER_USER_COLUMNS = (
    ("federated", "INTEGER NOT NULL DEFAULT 0"),
    ("federated_id", "TEXT"),
)


# -- value types --------------------------------------------------------------------------------

class AccountError(ValueError):
    """An account operation was refused. The message is safe to show to the operator."""


class IdentitySnapshotConflict(AccountError):
    """A signed snapshot conflicts with local state or an earlier generation."""


class _Permissions:
    """Access checks shared by ``Account`` and ``Session``.

    Subclasses provide ``role``, ``cameras`` (None means every camera) and ``grants``. When
    ``grants`` is set (a federated account) it is the only source of truth: a camera needs an
    explicit action. Otherwise the camera list decides viewing and the role decides PTZ.
    """

    role: str
    cameras: frozenset[str] | None
    grants: dict[str, frozenset[str]] | None

    def may_view(self, camera_id: str, action: str = "view_live") -> bool:
        if self.grants is not None:
            return action in self.grants.get(camera_id, frozenset())
        return self.cameras is None or camera_id in self.cameras

    def may_ptz(self, camera_id: str | None = None) -> bool:
        if self.grants is not None:
            return camera_id is not None and "ptz" in self.grants.get(camera_id, frozenset())
        return self.role in PTZ_ROLES


@dataclass(frozen=True)
class Account(_Permissions):
    username: str
    role: str
    enabled: bool
    cameras: frozenset[str] | None   # None means every camera
    networks: tuple[str, ...]
    grants: dict[str, frozenset[str]] | None = None


@dataclass(frozen=True)
class SignIn:
    ok: bool
    reason: str                       # ok, invalid, locked
    account: Account | None = None
    retry_after: int = 0


@dataclass(frozen=True)
class NewSession:
    token: str                        # goes to the browser once, in the cookie
    csrf: str
    max_age: int


@dataclass(frozen=True)
class Session(_Permissions):
    username: str
    role: str
    csrf: str
    cameras: frozenset[str] | None
    created: float
    last_seen: float
    grants: dict[str, frozenset[str]] | None = None


# -- pure helpers -------------------------------------------------------------------------------

def _password_bytes(password: object) -> bytes:
    """Encode a candidate password, refusing values that are not usable text."""
    if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_CHARS \
            or "\x00" in password:
        raise AccountError("The password is not acceptable.")
    try:
        return password.encode("utf-8")
    except UnicodeError as exc:
        raise AccountError("The password must be valid text.") from exc


def _new_password_bytes(password: object) -> bytes:
    """Like ``_password_bytes`` and also enforces the minimum length for a new password."""
    raw = _password_bytes(password)
    if len(str(password)) < MIN_PASSWORD_CHARS:
        raise AccountError(f"The password needs at least {MIN_PASSWORD_CHARS} characters.")
    return raw


def _derive(kdf: str, password: bytes, salt: bytes) -> bytes:
    """Stretch a password with the algorithm and cost named by the stored ``kdf`` string."""
    kind, *cost = kdf.split(":")
    if kind == "scrypt" and len(cost) == 3:
        n, r, p = (int(item) for item in cost)
        return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, dklen=32,
                              maxmem=128 * n * r * 2 + (1 << 20))
    if kind == "pbkdf2-sha256" and len(cost) == 1:
        return hashlib.pbkdf2_hmac("sha256", password, salt, int(cost[0]), dklen=32)
    raise AccountError("Unknown password hash parameters.")


def _hash_digest(token: str) -> str:
    """Hex SHA-256 of a session token: the only form in which a token is stored."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def normalize_networks(values: Iterable[str]) -> list[str]:
    """Canonical CIDR strings, without duplicates. A default route is refused."""
    items = list(values)
    if len(items) > MAX_ACCESS_ITEMS:
        raise AccountError("Too many network entries.")
    result: list[str] = []
    for value in items:
        try:
            network = ipaddress.ip_network(str(value).strip(), strict=False)
        except ValueError as exc:
            raise AccountError("Enter valid IPv4 or IPv6 addresses or CIDRs.") from exc
        if network.prefixlen == 0:
            raise AccountError("Default-route networks are not allowed.")
        text = str(network)
        if text not in result:
            result.append(text)
    return result


def source_key(source: str) -> str:
    """Throttle key for a source address: the address, or its /64 for IPv6."""
    try:
        address = ipaddress.ip_address(source)
    except ValueError:
        return "invalid"
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network(f"{address}/64", strict=False))


def _source_allowed(networks: Iterable[str], source: str) -> bool:
    """True when the list is empty or the address falls inside one of the networks."""
    networks = list(networks)
    if not networks:
        return True
    try:
        address = ipaddress.ip_address(source)
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(cidr) for cidr in networks)


def _group_grants(pairs: Iterable[tuple[str, str]]) -> dict[str, frozenset[str]]:
    grouped: dict[str, set[str]] = {}
    for camera, action in pairs:
        grouped.setdefault(camera, set()).add(action)
    return {camera: frozenset(actions) for camera, actions in grouped.items()}


def _parse_verifier(text: object) -> tuple[bytes, bytes]:
    """Split a snapshot verifier ``scrypt:N:r:p:<salt>:<digest>`` into salt and digest."""
    fields = str(text).split(":")
    if len(fields) != 6 or ":".join(fields[:4]) != _SNAPSHOT_KDF:
        raise AccountError("The identity snapshot has an unsupported verifier.")
    try:
        salt = base64.urlsafe_b64decode(fields[4] + "==")
        digest = base64.urlsafe_b64decode(fields[5] + "=")
    except ValueError as exc:
        raise AccountError("The identity snapshot has an invalid verifier.") from exc
    if len(salt) != 16 or len(digest) != 32:
        raise AccountError("The identity snapshot has an invalid verifier.")
    return salt, digest


def _parse_grants(entries: Iterable[dict]) -> dict[str, frozenset[str]]:
    grants: dict[str, frozenset[str]] = {}
    for entry in entries:
        camera, actions = entry["camera_id"], entry["actions"]
        if (not CAMERA.fullmatch(camera) or camera in grants or not actions
                or not set(actions) <= ACTIONS):
            raise AccountError("The identity snapshot has invalid camera grants.")
        grants[camera] = frozenset(actions)
    return grants


@dataclass(frozen=True)
class _SnapshotAccount:
    user_id: str
    role: str
    salt: bytes
    digest: bytes
    grants: dict[str, frozenset[str]]


# -- the store ----------------------------------------------------------------------------------

class AccountStore:
    """SQLite-backed accounts, sessions, throttle counters and audit trail."""

    def __init__(self, path: Path | str, *, clock: Callable[[], float] = time.time,
                 scrypt_n: int = SCRYPT_N) -> None:
        self.path = Path(path).expanduser()
        self.clock = clock
        self.lock = threading.RLock()
        self._claim_file()
        if hasattr(hashlib, "scrypt"):
            self.kdf = f"scrypt:{scrypt_n}:{SCRYPT_R}:{SCRYPT_P}"
        else:  # pragma: no cover - depends on the Python build
            self.kdf = f"pbkdf2-sha256:{PBKDF2_ITERATIONS}"
        with self._session() as db:
            db.executescript(_SCHEMA)
            present = {row[1] for row in db.execute("PRAGMA table_info(users)")}
            for column, ddl in _LATER_USER_COLUMNS:
                if column not in present:
                    db.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")
        self.path.chmod(0o600)

    def _claim_file(self) -> None:
        """Create the database file with mode 0600, or check that an existing one is private."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        except FileExistsError:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
                raise AccountError(
                    "The account database must be a regular file with mode 0600.") from None

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """One transaction on a fresh connection, serialized by the store lock."""
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with self.lock, db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _valid_username(username: object) -> bool:
        return isinstance(username, str) and USERNAME.match(username) is not None

    # -- audit ----------------------------------------------------------------------------------

    def _audit(self, db: sqlite3.Connection, event: str, username: str, source: str,
               detail: str = "") -> None:
        cursor = db.execute(
            "INSERT INTO audit(ts,username,source,event,detail) VALUES (?,?,?,?,?)",
            (self.clock(), username[:64], source[:64], event, detail[:MAX_AUDIT_DETAIL]))
        db.execute("DELETE FROM audit WHERE id <= ?", (cursor.lastrowid - MAX_AUDIT_ROWS,))

    def record(self, event: str, username: str, source: str, detail: str = "") -> None:
        """Append one audit row (used by the page code for PTZ calls)."""
        with self._session() as db:
            self._audit(db, event, username, source, detail)

    def audit_rows(self, limit: int = 100) -> list[dict]:
        """Newest audit rows first, at most 1000."""
        with self._session() as db:
            rows = db.execute(
                "SELECT id,ts,username,source,event,detail FROM audit ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 1000)),)).fetchall()
        return [dict(row) for row in rows]

    # -- reading an account's scope -------------------------------------------------------------

    @staticmethod
    def _camera_scope(db: sqlite3.Connection, username: str, all_cameras: object) -> frozenset[str] | None:
        if all_cameras:
            return None
        return frozenset(r[0] for r in db.execute(
            "SELECT camera_id FROM user_cameras WHERE username=?", (username,)))

    @staticmethod
    def _action_grants(db: sqlite3.Connection, username: str) -> dict[str, frozenset[str]]:
        return _group_grants(db.execute(
            "SELECT camera_id,action FROM user_actions WHERE username=?", (username,)))

    def _account(self, db: sqlite3.Connection, row: sqlite3.Row) -> Account:
        name = row["username"]
        networks = tuple(r[0] for r in db.execute(
            "SELECT cidr FROM user_networks WHERE username=? ORDER BY cidr", (name,)))
        grants = self._action_grants(db, name) if row["federated"] else None
        return Account(name, row["role"], bool(row["enabled"]),
                       self._camera_scope(db, name, row["all_cameras"]), networks, grants)

    def _identity_current(self, db: sqlite3.Connection, now: float) -> bool:
        """False once a snapshot is installed and has expired."""
        row = db.execute("SELECT expires_at FROM identity_snapshot WHERE singleton=1").fetchone()
        return row is None or now < row[0]

    def identity_fresh(self) -> bool:
        with self._session() as db:
            return self._identity_current(db, self.clock())

    # -- federated snapshot ---------------------------------------------------------------------

    def _read_snapshot(self, snapshot: dict) -> dict[str, _SnapshotAccount]:
        """Validate the account list of a snapshot and key it by user name."""
        accepted: dict[str, _SnapshotAccount] = {}
        seen_ids: set[str] = set()
        for item in snapshot["accounts"]:
            user_id, username = item["user_id"], item["user_name"]
            if not isinstance(user_id, str) or not _UUID.fullmatch(user_id) or user_id in seen_ids:
                raise AccountError("The identity snapshot contains an invalid account ID.")
            seen_ids.add(user_id)
            if not self._valid_username(username) or username in accepted:
                raise AccountError("The identity snapshot contains a conflicting account.")
            salt, digest = _parse_verifier(item["verifier"])
            grants = _parse_grants(item["grants"])
            if item["role"] not in _SNAPSHOT_ROLES:
                raise AccountError("The identity snapshot contains an invalid role.")
            accepted[username] = _SnapshotAccount(
                user_id, _SNAPSHOT_ROLES[item["role"]], salt, digest, grants)
        return accepted

    def replace_federated_snapshot(self, snapshot: dict) -> None:
        """Install a verified snapshot in one transaction.

        The caller verifies the signature. This method checks the validity window, that the
        generation moves forward and that no local account is in the way. Accounts missing from
        the snapshot are removed; an account whose password, role or grants changed loses its
        sessions.
        """
        now = int(self.clock())
        generation, issued, expires = snapshot["generation"], snapshot["issued_at"], snapshot["expires_at"]
        if issued > now + 60 or expires <= now or expires - issued > 86400 or expires - now > 86400:
            raise AccountError("The identity snapshot is outside its validity window.")
        incoming = self._read_snapshot(snapshot)
        with self._session() as db:
            previous = db.execute(
                "SELECT generation FROM identity_snapshot WHERE singleton=1").fetchone()
            if previous and generation <= previous[0]:
                raise IdentitySnapshotConflict("The identity snapshot generation is not newer.")
            if not previous and db.execute("SELECT 1 FROM users WHERE federated=0 LIMIT 1").fetchone():
                raise IdentitySnapshotConflict(
                    "Local emergency accounts require explicit migration before synchronization.")
            current = {r[0] for r in db.execute("SELECT username FROM users WHERE federated=1")}
            for gone in current - incoming.keys():
                db.execute("DELETE FROM users WHERE username=? AND federated=1", (gone,))
            for username, entry in incoming.items():
                self._apply_snapshot_account(db, username, entry, now)
            db.execute(
                "INSERT INTO identity_snapshot(singleton,generation,issued_at,expires_at) "
                "VALUES (1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET generation=excluded.generation, "
                "issued_at=excluded.issued_at, expires_at=excluded.expires_at",
                (generation, issued, expires))

    def _apply_snapshot_account(self, db: sqlite3.Connection, username: str,
                                entry: _SnapshotAccount, now: int) -> None:
        row = db.execute("SELECT kdf,salt,hash,role,federated,federated_id FROM users WHERE username=?",
                         (username,)).fetchone()
        if row and not row["federated"]:
            raise AccountError("The identity snapshot contains a conflicting local account.")
        if row is None:
            db.execute(
                "INSERT INTO users(username,kdf,salt,hash,role,enabled,all_cameras,federated,"
                "federated_id,created) VALUES (?,?,?,?,?,1,0,1,?,?)",
                (username, _SNAPSHOT_KDF, entry.salt, entry.digest, entry.role, entry.user_id, now))
        else:
            unchanged = (row["federated_id"] == entry.user_id and row["kdf"] == _SNAPSHOT_KDF
                         and row["salt"] == entry.salt and row["hash"] == entry.digest
                         and row["role"] == entry.role
                         and self._action_grants(db, username) == entry.grants)
            if unchanged:
                return
            db.execute("DELETE FROM sessions WHERE username=?", (username,))
            db.execute("DELETE FROM user_actions WHERE username=?", (username,))
            db.execute(
                "UPDATE users SET kdf=?,salt=?,hash=?,role=?,federated_id=?,"
                "session_version=session_version+1 WHERE username=?",
                (_SNAPSHOT_KDF, entry.salt, entry.digest, entry.role, entry.user_id, username))
        db.executemany("INSERT INTO user_actions(username,camera_id,action) VALUES (?,?,?)",
                       [(username, camera, action)
                        for camera, actions in entry.grants.items() for action in actions])

    # -- account management ---------------------------------------------------------------------

    def needs_bootstrap(self) -> bool:
        with self._session() as db:
            return db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0

    @staticmethod
    def _require_local_mode(db: sqlite3.Connection) -> None:
        if db.execute("SELECT 1 FROM identity_snapshot WHERE singleton=1").fetchone():
            raise AccountError(
                "Local account changes are disabled while Hub identity synchronization is active.")

    def _end_sessions(self, db: sqlite3.Connection, username: str) -> None:
        db.execute("DELETE FROM sessions WHERE username=?", (username,))

    def create_account(self, username: str, password: str, role: str,
                       cameras: Iterable[str] | None = None, networks: Iterable[str] = (),
                       actor: str = "cli") -> Account:
        if not self._valid_username(username):
            raise AccountError("The user name must be 1 to 64 letters, digits, dot, dash or underscore.")
        if role not in ROLES:
            raise AccountError("The role must be viewer, operator or admin.")
        raw = _new_password_bytes(password)
        camera_list = None
        if cameras is not None:
            camera_list = sorted(set(cameras))
            if len(camera_list) > MAX_ACCESS_ITEMS or not all(CAMERA.match(c) for c in camera_list):
                raise AccountError("Camera IDs must be lowercase letters, digits and dashes.")
        network_list = normalize_networks(networks)
        salt = secrets.token_bytes(16)
        digest = _derive(self.kdf, raw, salt)
        with self._session() as db:
            self._require_local_mode(db)
            if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise AccountError("That account already exists.")
            db.execute(
                "INSERT INTO users(username,kdf,salt,hash,role,all_cameras,created) "
                "VALUES (?,?,?,?,?,?,?)",
                (username, self.kdf, salt, digest, role, 1 if camera_list is None else 0, self.clock()))
            db.executemany("INSERT INTO user_cameras(username,camera_id) VALUES (?,?)",
                           [(username, camera) for camera in camera_list or ()])
            db.executemany("INSERT INTO user_networks(username,cidr) VALUES (?,?)",
                           [(username, cidr) for cidr in network_list])
            self._audit(db, "account_create", username, actor, f"role={role}")
            return self._account(db, db.execute("SELECT * FROM users WHERE username=?",
                                                (username,)).fetchone())

    def set_password(self, username: str, password: str, actor: str = "cli") -> None:
        raw = _new_password_bytes(password)
        salt = secrets.token_bytes(16)
        digest = _derive(self.kdf, raw, salt)
        with self._session() as db:
            self._require_local_mode(db)
            changed = db.execute(
                "UPDATE users SET kdf=?, salt=?, hash=?, session_version=session_version+1 "
                "WHERE username=?", (self.kdf, salt, digest, username)).rowcount
            if not changed:
                raise AccountError("No such account.")
            self._end_sessions(db, username)
            # A new password clears the failures of this account from every source.
            db.execute("DELETE FROM throttle WHERE kind='pair' AND substr(key, 1, ?)=?",
                       (len(username) + 1, f"{username}|"))
            self._audit(db, "password_change", username, actor)

    def set_role(self, username: str, role: str, actor: str = "cli") -> None:
        if role not in ROLES:
            raise AccountError("The role must be viewer, operator or admin.")
        with self._session() as db:
            self._require_local_mode(db)
            if not db.execute("UPDATE users SET role=?, session_version=session_version+1 "
                              "WHERE username=?", (role, username)).rowcount:
                raise AccountError("No such account.")
            self._end_sessions(db, username)
            self._audit(db, "role_change", username, actor, f"role={role}")

    def set_enabled(self, username: str, enabled: bool, actor: str = "cli") -> None:
        with self._session() as db:
            self._require_local_mode(db)
            if not db.execute("UPDATE users SET enabled=?, session_version=session_version+1 "
                              "WHERE username=?", (1 if enabled else 0, username)).rowcount:
                raise AccountError("No such account.")
            self._end_sessions(db, username)
            self._audit(db, "account_enable" if enabled else "account_disable", username, actor)

    def list_accounts(self) -> list[Account]:
        with self._session() as db:
            return [self._account(db, row)
                    for row in db.execute("SELECT * FROM users ORDER BY username")]

    # -- throttling -----------------------------------------------------------------------------

    @staticmethod
    def _lock_remaining(db: sqlite3.Connection, keys: list[tuple[str, str]], now: float) -> float:
        """Seconds left on the longest lock among the given counters, or 0."""
        wait = 0.0
        for kind, key in keys:
            row = db.execute("SELECT locked_until FROM throttle WHERE kind=? AND key=?",
                             (kind, key)).fetchone()
            if row:
                wait = max(wait, row[0] - now)
        return wait

    @staticmethod
    def _count_failure(db: sqlite3.Connection, kind: str, key: str, now: float) -> bool:
        """Count one failure on a counter. True when it started or extended a lock."""
        if kind == "global":
            after, base, decay = GLOBAL_LOCK_AFTER, GLOBAL_LOCK_SECONDS, GLOBAL_DECAY_SECONDS
        else:
            after, base, decay = LOCK_AFTER, LOCK_BASE_SECONDS, FAILURE_DECAY_SECONDS
        row = db.execute("SELECT failures,last_fail FROM throttle WHERE kind=? AND key=?",
                         (kind, key)).fetchone()
        failures = (row[0] if row and now - row[1] <= decay else 0) + 1
        locked = failures >= after
        locked_until = now + min(LOCK_MAX_SECONDS, base * 2 ** min(failures - after, 20)) if locked else 0.0
        db.execute("INSERT OR REPLACE INTO throttle(kind,key,failures,locked_until,last_fail) "
                   "VALUES (?,?,?,?,?)", (kind, key, failures, locked_until, now))
        total = db.execute("SELECT COUNT(*) FROM throttle").fetchone()[0]
        if total > MAX_THROTTLE_ROWS:
            db.execute("DELETE FROM throttle WHERE rowid IN "
                       "(SELECT rowid FROM throttle ORDER BY last_fail LIMIT ?)",
                       (total - MAX_THROTTLE_ROWS,))
        return locked

    # -- sign-in --------------------------------------------------------------------------------

    def authenticate(self, username: object, password: object, source: str) -> SignIn:
        """Check a password. Unknown, disabled and wrong all cost one hash and answer alike."""
        name = username[:64] if isinstance(username, str) else ""
        src = source_key(source)
        now = self.clock()
        # The account is throttled per source address, never by name alone: otherwise any
        # device that reaches the page could keep the emergency account locked for everyone.
        counters = [("pair", f"{name}|{src}"), ("source", src), ("global", "*")]
        with self._session() as db:
            wait = self._lock_remaining(db, counters, now)
            if wait > 0:
                return SignIn(False, "locked", retry_after=math.ceil(wait))
            row = None
            if self._valid_username(name):
                row = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
            usable = bool(row and row["enabled"]
                          and (not row["federated"] or self._identity_current(db, now)))
            try:
                raw = _password_bytes(password)
            except AccountError:
                raw = b""
            if raw:
                actual = _derive(row["kdf"] if usable else self.kdf, raw,
                                 row["salt"] if usable else _DUMMY_SALT)
            else:
                actual = b""
                _derive(self.kdf, b"-", _DUMMY_SALT)
            matched = bool(usable and raw and hmac.compare_digest(actual, row["hash"]))
            account = self._account(db, row) if matched else None
            if matched and not _source_allowed(account.networks, source):
                matched = False
                self._audit(db, "signin_fail", name, source, "source network not allowed")
            elif not matched:
                self._audit(db, "signin_fail", name, source, "invalid")
            if not matched:
                engaged = [self._count_failure(db, kind, key, now) for kind, key in counters]
                if any(engaged):
                    self._audit(db, "lockout", name, source, "sign-in locked")
                return SignIn(False, "invalid")
            db.execute("DELETE FROM throttle WHERE kind='pair' AND key=?", (f"{name}|{src}",))
            if row["kdf"] != self.kdf:  # cost was raised since this hash was stored
                salt = secrets.token_bytes(16)
                db.execute("UPDATE users SET kdf=?, salt=?, hash=? WHERE username=?",
                           (self.kdf, salt, _derive(self.kdf, raw, salt), name))
            self._audit(db, "signin_ok", name, source)
            return SignIn(True, "ok", account)

    # -- sessions -------------------------------------------------------------------------------

    def create_session(self, username: str, source: str,
                       replace_token: str | None = None) -> NewSession:
        """Issue a fresh session. The presented token, if any, is ended and never reused."""
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = self.clock()
        with self._session() as db:
            if replace_token and TOKEN.match(replace_token):
                db.execute("DELETE FROM sessions WHERE digest=?", (_hash_digest(replace_token),))
            row = db.execute("SELECT session_version FROM users WHERE username=? AND enabled=1",
                             (username,)).fetchone()
            if not row:
                raise AccountError("No such account.")
            db.execute("INSERT INTO sessions(digest,username,source,csrf,session_version,created,last_seen) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (_hash_digest(token), username, source[:64], csrf, row[0], now, now))
            # Keep only the newest sessions of this account.
            db.execute("DELETE FROM sessions WHERE username=? AND digest NOT IN "
                       "(SELECT digest FROM sessions WHERE username=? ORDER BY created DESC LIMIT ?)",
                       (username, username, MAX_SESSIONS_PER_USER))
        return NewSession(token, csrf, ABSOLUTE_TIMEOUT)

    def lookup_session(self, token: str | None, source: str) -> Session | None:
        """Resolve a cookie token to a live session and touch it, or return None."""
        if not token or not TOKEN.match(token):
            return None
        digest = _hash_digest(token)
        now = self.clock()
        with self._session() as db:
            row = db.execute(
                "SELECT s.*, u.role, u.enabled, u.all_cameras, u.federated, "
                "u.session_version AS current_version "
                "FROM sessions s JOIN users u ON u.username = s.username WHERE s.digest=?",
                (digest,)).fetchone()
            if not row:
                return None
            name = row["username"]
            expired = now - row["created"] > ABSOLUTE_TIMEOUT or now - row["last_seen"] > IDLE_TIMEOUT
            revoked = (not row["enabled"] or row["session_version"] != row["current_version"]
                       or (row["federated"] and not self._identity_current(db, now)))
            networks = [r[0] for r in db.execute(
                "SELECT cidr FROM user_networks WHERE username=?", (name,))]
            if expired or revoked or not _source_allowed(networks, source):
                db.execute("DELETE FROM sessions WHERE digest=?", (digest,))
                return None
            db.execute("UPDATE sessions SET last_seen=? WHERE digest=?", (now, digest))
            grants = self._action_grants(db, name) if row["federated"] else None
            return Session(name, row["role"], row["csrf"],
                           self._camera_scope(db, name, row["all_cameras"]),
                           row["created"], now, grants)

    def end_session(self, token: str | None, source: str = "") -> None:
        if not token or not TOKEN.match(token):
            return
        digest = _hash_digest(token)
        with self._session() as db:
            row = db.execute("SELECT username FROM sessions WHERE digest=?", (digest,)).fetchone()
            if row:
                db.execute("DELETE FROM sessions WHERE digest=?", (digest,))
                self._audit(db, "signout", row[0], source)

    @staticmethod
    def csrf_ok(session: Session, supplied: str | None) -> bool:
        return bool(supplied) and hmac.compare_digest(
            session.csrf.encode(), supplied.encode("utf-8", "replace"))


# -- command line -------------------------------------------------------------------------------

def read_password(password_file: str | None, stdin=None) -> str:
    """A password from a file, a terminal prompt or one line of stdin; never from an argument."""
    stdin = stdin or sys.stdin
    if password_file:
        path = Path(password_file)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise AccountError("The password file must be a regular file with mode 0600.")
        text = path.read_text(encoding="utf-8")
    elif stdin.isatty():
        first = getpass.getpass("Password: ")
        if first != getpass.getpass("Repeat password: "):
            raise AccountError("The passwords differ.")
        return first
    else:
        text = stdin.readline()
    return text[:-1] if text.endswith("\n") else text


def _build_parser() -> argparse.ArgumentParser:
    # Abbreviations are off everywhere: a prefix of --password-file must never be accepted
    # as if it were a password argument.
    parser = argparse.ArgumentParser(prog="python3 -m picket_storage.accounts",
                                     description="Manage break-glass accounts of the emergency page.",
                                     allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, *, username: bool = True) -> argparse.ArgumentParser:
        item = commands.add_parser(name, allow_abbrev=False)
        item.add_argument("--state-dir", required=True, type=Path)
        if username:
            item.add_argument("--username", required=True)
        return item

    for name in ("create", "passwd"):
        item = command(name)
        item.add_argument("--password-file", help="file with the password; otherwise a prompt or stdin")
        if name == "create":
            item.add_argument("--role", choices=ROLES, required=True)
            item.add_argument("--camera", action="append", help="camera ID the account may use; default all")
            item.add_argument("--network", action="append", default=[],
                              help="allowed source CIDR; repeatable")
    command("list", username=False)
    command("disable")
    command("enable")
    return parser


def main(argv: list[str] | None = None, stdin=None, stdout=None) -> int:
    stdout = stdout or sys.stdout
    args = _build_parser().parse_args(argv)
    try:
        store = AccountStore(args.state_dir / ACCOUNTS_FILE)
        if args.command == "create":
            account = store.create_account(args.username, read_password(args.password_file, stdin),
                                           args.role, args.camera, args.network)
            print(f"created {account.username} ({account.role})", file=stdout)
        elif args.command == "passwd":
            store.set_password(args.username, read_password(args.password_file, stdin))
            print(f"password changed for {args.username}; sessions ended", file=stdout)
        elif args.command in ("disable", "enable"):
            store.set_enabled(args.username, args.command == "enable")
            print(f"{args.command}d {args.username}", file=stdout)
        else:
            for account in store.list_accounts():
                cameras = "all" if account.cameras is None else ",".join(sorted(account.cameras))
                state = "enabled" if account.enabled else "disabled"
                print(f"{account.username}\t{account.role}\t{state}\tcameras={cameras}\t"
                      f"networks={','.join(account.networks) or 'any'}", file=stdout)
    except (AccountError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
