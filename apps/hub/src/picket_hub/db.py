"""SQLite state of the hub: users, grants, sessions and the media-to-camera index."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 12

SCHEMA = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    user_name TEXT NOT NULL UNIQUE,
    display_name TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'viewer')),
    created_utc TEXT NOT NULL
);
CREATE TABLE grants (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('view_live', 'view_archive')),
    PRIMARY KEY (user_id, camera_id, action)
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    absolute_expires INTEGER NOT NULL,
    recent_until INTEGER NOT NULL
);
CREATE INDEX sessions_user ON sessions(user_id);
CREATE TABLE media_cameras (
    media_id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    seen INTEGER NOT NULL
);
"""

# Applied in order to bring a database from version N-1 to N. A fresh database runs SCHEMA, then all.
MIGRATIONS = {
    2: """
ALTER TABLE users ADD COLUMN email TEXT;
ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'pending', 'disabled'));
ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN updated_utc TEXT;
ALTER TABLE users ADD COLUMN last_sign_in_utc TEXT;
UPDATE users SET updated_utc = created_utc;
CREATE UNIQUE INDEX users_name_nocase ON users(lower(user_name));
CREATE UNIQUE INDEX users_email_nocase ON users(lower(email)) WHERE email IS NOT NULL;
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time_utc TEXT NOT NULL,
    actor_user_id TEXT,
    actor_user_name TEXT,
    source_address TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'failure', 'denied')),
    request_id TEXT NOT NULL
);
CREATE INDEX audit_time ON audit(time_utc);
""",
    3: """
CREATE TABLE nodes (
    node_id TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK (role IN ('storage', 'vision')),
    endpoint TEXT NOT NULL,
    instance_id TEXT,
    fingerprint TEXT,
    version TEXT,
    state TEXT NOT NULL CHECK (state IN ('reachable', 'not_ready', 'unreachable', 'refused')),
    missed_polls INTEGER NOT NULL DEFAULT 0,
    last_contact_utc TEXT,
    observed_utc TEXT,
    snapshot TEXT,
    enrolled_utc TEXT NOT NULL
);
""",
    4: """
CREATE TABLE user_settings (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
""",
    5: """
CREATE TABLE cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    group_id TEXT,
    storage_node_id TEXT,
    storage_profile TEXT CHECK (storage_profile IN ('main', 'sub')),
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
""",
    6: """
ALTER TABLE users ADD COLUMN emergency_verifier TEXT;
CREATE TABLE grants_new (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('view_live', 'view_archive', 'ptz')),
    PRIMARY KEY (user_id, camera_id, action)
);
INSERT INTO grants_new(user_id, camera_id, action) SELECT user_id, camera_id, action FROM grants;
DROP TABLE grants;
ALTER TABLE grants_new RENAME TO grants;
""",
    7: """
ALTER TABLE media_cameras ADD COLUMN recent_until INTEGER NOT NULL DEFAULT 0;
""",
    8: """
CREATE TABLE capture_owners (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    started_utc TEXT NOT NULL
);
""",
    9: """
CREATE TABLE user_notify (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
""",
    10: """
CREATE TABLE user_avatars (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    mime TEXT NOT NULL,
    bytes BLOB NOT NULL,
    updated_utc TEXT NOT NULL
);
""",
    11: """
CREATE TABLE grants_new (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('view_live', 'view_archive', 'ptz', 'export')),
    PRIMARY KEY (user_id, camera_id, action)
);
INSERT INTO grants_new(user_id, camera_id, action) SELECT user_id, camera_id, action FROM grants;
DROP TABLE grants;
ALTER TABLE grants_new RENAME TO grants;
CREATE TABLE exports (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    from_utc TEXT NOT NULL,
    to_utc TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'ready', 'failed', 'expired', 'cancelled')),
    reserved_bytes INTEGER NOT NULL,
    byte_length INTEGER,
    created_utc TEXT NOT NULL,
    expires_utc TEXT,
    failure_code TEXT
);
CREATE INDEX exports_state ON exports(state);
""",
    12: """
CREATE TABLE grants_new (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('view_live', 'view_archive', 'ptz', 'export', 'review')),
    PRIMARY KEY (user_id, camera_id, action)
);
INSERT INTO grants_new(user_id, camera_id, action) SELECT user_id, camera_id, action FROM grants;
DROP TABLE grants;
ALTER TABLE grants_new RENAME TO grants;
CREATE TABLE events (
    id TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('alert', 'detection')),
    label TEXT NOT NULL,
    description TEXT,
    retain INTEGER NOT NULL DEFAULT 0,
    false_positive INTEGER,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_utc TEXT NOT NULL
);
CREATE INDEX events_start ON events(start_utc, id);
CREATE TABLE event_reviews (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    reviewed_utc TEXT NOT NULL,
    PRIMARY KEY (user_id, event_id)
);
""",
}


class Database:
    """One short-lived connection per call. WAL keeps readers and the writer apart."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._init_lock = threading.Lock()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Created private before SQLite opens it, so the journal files inherit the mode.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        with contextlib.suppress(OSError):
            path.chmod(0o600)
        with self._init_lock, contextlib.closing(self._open()) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"database schema {version} is newer than this release understands")
            if version < SCHEMA_VERSION:
                script = SCHEMA if version == 0 else ""
                for step in range(max(version, 1) + 1, SCHEMA_VERSION + 1):
                    script += MIGRATIONS[step]
                # executescript commits first; wrap the whole upgrade in one transaction
                db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;")
        with contextlib.suppress(OSError):
            path.chmod(0o600)

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A connection inside one immediate transaction: committed on success, rolled back on error."""
        db = self._open()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def ready(self) -> bool:
        try:
            with contextlib.closing(self._open()) as db:
                db.execute("SELECT 1 FROM users LIMIT 1").fetchall()
            return True
        except sqlite3.Error:
            return False
