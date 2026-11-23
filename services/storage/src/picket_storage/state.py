"""Durable node state in ``state.sqlite3``: upload receipts and the change journal.

Receipts make ingest idempotent across restarts (storage design, "Uploads and events"). A
receipt row is written as ``publishing`` before media is published and becomes ``published``
with the response the producer receives, so a crash between the sidecar and the receipt is
reconciled from the row on the producer's retry. The same ID with another checksum is a
conflict for as long as the row exists.

The change journal feeds ``GET /v1/changes``. It records published and deleted items in
order. A cursor names the journal's epoch and a sequence number; a cursor from another
epoch, or older than what pruning removed, is expired and the caller rescans coverage.
After every start the journal is compared with the index, so items published or removed
while the node was down, or items found by a rebuild, still appear as changes.

The index is derived and rebuilt; this file is not. It belongs in the backup.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .timeutil import format_utc

SCHEMA_VERSION = 2
DEFAULT_JOURNAL_LIMIT = 500_000
DEFAULT_RECEIPT_DAYS = 30   # how long a repeated upload of an ID is recognized or refused as a conflict

SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    media_id      TEXT PRIMARY KEY,
    kind          TEXT NOT NULL,
    camera_id     TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    byte_length   INTEGER NOT NULL,
    relative_path TEXT NOT NULL,
    source_node   TEXT NOT NULL,
    state         TEXT NOT NULL,
    response      TEXT,
    created_utc   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    action    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    media_id  TEXT NOT NULL,
    camera_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS live (
    media_id  TEXT PRIMARY KEY,
    camera_id TEXT NOT NULL,
    kind      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    window_id    TEXT PRIMARY KEY,
    camera_id    TEXT NOT NULL,
    kind         TEXT NOT NULL,
    revision     INTEGER NOT NULL,
    start_utc    TEXT NOT NULL,
    end_utc      TEXT,
    label        TEXT,
    event_id     TEXT,
    updated_utc  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_camera_start ON activity (camera_id, start_utc);
CREATE TABLE IF NOT EXISTS activity_reports (
    report_id   TEXT PRIMARY KEY,
    response    TEXT NOT NULL,
    created_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class CursorExpired(Exception):
    """The cursor belongs to another journal or to history that was pruned."""


class CursorInvalid(ValueError):
    """The cursor is not one this node issued."""


@dataclass(frozen=True)
class Receipt:
    media_id: str
    kind: str
    camera_id: str
    sha256: str
    byte_length: int
    relative_path: str
    source_node: str
    state: str
    response: dict | None


@dataclass(frozen=True)
class Begin:
    """Outcome of ``StateDb.begin``:

    new        no receipt existed; a ``publishing`` row now holds the ID
    stale      a ``publishing`` row from an earlier run holds the ID; reconcile it
    published  the same content was published; ``receipt.response`` is the prior outcome
    conflict   the ID exists with a different checksum or kind
    busy       another request is publishing this ID right now
    """

    outcome: str
    receipt: Receipt | None = None


def _now() -> str:
    return format_utc(datetime.now(timezone.utc))


class StateDb:
    def __init__(self, path: Path, journal_limit: int = DEFAULT_JOURNAL_LIMIT) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.journal_limit = journal_limit
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA synchronous = FULL")
        self.in_flight: set[str] = set()
        with self.lock, self.db:
            self.db.executescript(SCHEMA)
            if self.db.execute("SELECT value FROM meta WHERE key='epoch'").fetchone() is None:
                self.db.execute("INSERT INTO meta (key, value) VALUES ('epoch', ?)", (secrets.token_hex(4),))
                self.db.execute("INSERT INTO meta (key, value) VALUES ('pruned_through', '0')")
            self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.epoch = self.db.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]

    def close(self) -> None:
        with self.lock:
            self.db.close()

    # -- receipts ------------------------------------------------------------------------------

    @staticmethod
    def _receipt(row) -> Receipt:
        return Receipt(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                       json.loads(row[8]) if row[8] else None)

    def get(self, media_id: str) -> Receipt | None:
        with self.lock:
            row = self.db.execute(
                "SELECT media_id, kind, camera_id, sha256, byte_length, relative_path, source_node, state, response "
                "FROM receipts WHERE media_id=?", (media_id,)).fetchone()
        return self._receipt(row) if row else None

    def begin(self, *, media_id: str, kind: str, camera_id: str, sha256: str, byte_length: int,
              relative_path: str, source_node: str) -> Begin:
        with self.lock:
            existing = self.get(media_id)
            if existing is not None:
                if existing.sha256 != sha256 or existing.kind != kind or existing.camera_id != camera_id:
                    return Begin("conflict", existing)
                if existing.state == "published":
                    return Begin("published", existing)
                if media_id in self.in_flight:
                    return Begin("busy", existing)
                self.in_flight.add(media_id)
                return Begin("stale", existing)
            with self.db:
                self.db.execute(
                    "INSERT INTO receipts (media_id, kind, camera_id, sha256, byte_length, relative_path, "
                    "source_node, state, created_utc) VALUES (?,?,?,?,?,?,?,'publishing',?)",
                    (media_id, kind, camera_id, sha256, byte_length, relative_path, source_node, _now()))
            self.in_flight.add(media_id)
            return Begin("new", self.get(media_id))

    def complete(self, media_id: str, response: dict) -> None:
        """Make the receipt durable. Returns only after the row is committed."""
        with self.lock:
            with self.db:
                self.db.execute("UPDATE receipts SET state='published', response=? WHERE media_id=?",
                                (json.dumps(response, sort_keys=True), media_id))
            self.in_flight.discard(media_id)

    def abandon(self, media_id: str) -> None:
        """Drop an unfinished receipt after a refused or failed upload, so a corrected retry
        is a new upload."""
        with self.lock:
            with self.db:
                self.db.execute("DELETE FROM receipts WHERE media_id=? AND state='publishing'", (media_id,))
            self.in_flight.discard(media_id)

    def release(self, media_id: str) -> None:
        """Forget the in-flight mark without touching the row (a retry reconciles it)."""
        with self.lock:
            self.in_flight.discard(media_id)

    def prune_receipts(self, now: datetime | None = None, max_age_days: int = DEFAULT_RECEIPT_DAYS) -> int:
        """Delete receipts older than the bound, except those an upload is working on now.
        The media they describe stays; only the retry bookkeeping goes. Returns the count."""
        cutoff = format_utc((now or datetime.now(timezone.utc)) - timedelta(days=max_age_days))
        with self.lock, self.db:
            rows = self.db.execute("SELECT media_id FROM receipts WHERE created_utc < ?", (cutoff,)).fetchall()
            old = [row[0] for row in rows if row[0] not in self.in_flight]
            self.db.executemany("DELETE FROM receipts WHERE media_id=?", [(media_id,) for media_id in old])
        return len(old)

    # -- activity windows ----------------------------------------------------------------------

    def apply_activity(self, report_id: str, camera_id: str, windows: list[dict]) -> dict:
        """Store the windows of one report in one transaction and return the receipt body.

        A window is replaced only by a higher revision; an equal or lower one counts as ignored.
        A repeated report_id returns the stored outcome and changes nothing. Raises ValueError
        when a window ID already belongs to another camera, before anything is written."""
        with self.lock:
            prior = self.db.execute("SELECT response FROM activity_reports WHERE report_id=?",
                                    (report_id,)).fetchone()
            if prior is not None:
                return json.loads(prior[0])
            owners = {row[0]: row[1] for row in self.db.execute(
                f"SELECT window_id, camera_id FROM activity WHERE window_id IN ({','.join('?' * len(windows))})",
                [w["window_id"] for w in windows])} if windows else {}
            if any(owner != camera_id for owner in owners.values()):
                raise ValueError("a window ID belongs to another camera")
            applied = ignored = 0
            now = _now()
            with self.db:
                for window in windows:
                    row = self.db.execute("SELECT revision FROM activity WHERE window_id=?",
                                          (window["window_id"],)).fetchone()
                    if row is not None and row[0] >= window["revision"]:
                        ignored += 1
                        continue
                    self.db.execute(
                        "INSERT OR REPLACE INTO activity (window_id, camera_id, kind, revision, start_utc, end_utc, "
                        "label, event_id, updated_utc) VALUES (?,?,?,?,?,?,?,?,?)",
                        (window["window_id"], camera_id, window["kind"], window["revision"], window["start_utc"],
                         window.get("end_utc"), window.get("label"), window.get("event_id"), now))
                    applied += 1
                receipt = {"report_id": report_id, "applied": applied, "ignored": ignored}
                self.db.execute("INSERT INTO activity_reports (report_id, response, created_utc) VALUES (?,?,?)",
                                (report_id, json.dumps(receipt, sort_keys=True), now))
            return receipt

    def activity(self, camera_id: str, since: str, until: str) -> list[dict]:
        """Windows of one camera that overlap [since, until), oldest first. An open window
        counts as running to the end of time."""
        with self.lock:
            rows = self.db.execute(
                "SELECT window_id, kind, revision, start_utc, end_utc, label, event_id FROM activity "
                "WHERE camera_id=? AND start_utc < ? AND (end_utc IS NULL OR end_utc > ?) "
                "ORDER BY start_utc, window_id", (camera_id, until, since)).fetchall()
        return [{"window_id": w, "kind": k, "revision": r, "start_utc": s, "end_utc": e,
                 **({"label": label} if label else {}), **({"event_id": ev} if ev else {})}
                for w, k, r, s, e, label, ev in rows]

    def prune_activity(self, before_utc: str) -> int:
        """Forget windows that ended before the instant (footage that old is gone, so the
        windows can no longer decide anything). Open windows are kept. Returns the count."""
        with self.lock, self.db:
            cursor = self.db.execute("DELETE FROM activity WHERE end_utc IS NOT NULL AND end_utc < ?",
                                     (before_utc,))
            self.db.execute("DELETE FROM activity_reports WHERE created_utc < ?", (before_utc,))
        return cursor.rowcount

    # -- change journal ------------------------------------------------------------------------

    def record(self, action: str, media_id: str, camera_id: str, kind: str) -> None:
        """Append one change. A repeat of what the journal already shows is not recorded."""
        with self.lock, self.db:
            known = self.db.execute("SELECT 1 FROM live WHERE media_id=?", (media_id,)).fetchone() is not None
            if (action == "published") == known:
                return
            if action == "published":
                self.db.execute("INSERT INTO live (media_id, camera_id, kind) VALUES (?,?,?)",
                                (media_id, camera_id, kind))
            else:
                self.db.execute("DELETE FROM live WHERE media_id=?", (media_id,))
            self.db.execute("INSERT INTO changes (action, kind, media_id, camera_id) VALUES (?,?,?,?)",
                            (action, kind, media_id, camera_id))
            self._prune()

    def observe(self, action: str, media_id: str, camera_id: str, kind: str) -> None:
        """Index observer signature: Index.observer = state.observe."""
        self.record(action, media_id, camera_id, kind)

    def reconcile(self, rows: list[tuple[str, str, str]]) -> int:
        """Compare the journal with the index rows (media_id, camera_id, kind) and append what
        differs. Returns the number of changes appended."""
        wanted = {media_id: (camera, kind) for media_id, camera, kind in rows}
        with self.lock:
            live = {row[0]: (row[1], row[2]) for row in self.db.execute("SELECT media_id, camera_id, kind FROM live")}
        count = 0
        for media_id, (camera, kind) in sorted(wanted.items()):
            if media_id not in live:
                self.record("published", media_id, camera, kind)
                count += 1
        for media_id, (camera, kind) in sorted(live.items()):
            if media_id not in wanted:
                self.record("deleted", media_id, camera, kind)
                count += 1
        return count

    def _prune(self) -> None:
        head = self.head()
        floor = head - self.journal_limit
        if floor > 0:
            self.db.execute("DELETE FROM changes WHERE seq <= ?", (floor,))
            self.db.execute("UPDATE meta SET value=? WHERE key='pruned_through' AND CAST(value AS INTEGER) < ?",
                            (str(floor), floor))

    def head(self) -> int:
        with self.lock:
            row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='changes'").fetchone()
        return int(row[0]) if row else 0

    def cursor_for(self, seq: int) -> str:
        return f"{self.epoch}-{seq}"

    def changes_after(self, cursor: str | None, limit: int) -> tuple[list[dict], str]:
        """Up to `limit` changes after the cursor, and the cursor to continue from.

        No cursor starts at the oldest retained change. Raises CursorInvalid for a malformed
        cursor and CursorExpired for one the journal can no longer continue."""
        with self.lock:
            if not cursor:
                pruned = int(self.db.execute("SELECT value FROM meta WHERE key='pruned_through'").fetchone()[0])
                after = pruned
            else:
                epoch, _, number = cursor.partition("-")
                if len(epoch) != 8 or not number.isdigit() or len(number) > 15:
                    raise CursorInvalid("malformed cursor")
                after = int(number)
                pruned = int(self.db.execute("SELECT value FROM meta WHERE key='pruned_through'").fetchone()[0])
                if epoch != self.epoch or after < pruned or after > self.head():
                    raise CursorExpired("cursor expired")
            rows = list(self.db.execute(
                "SELECT seq, action, kind, media_id, camera_id FROM changes WHERE seq > ? ORDER BY seq LIMIT ?",
                (after, limit)))
        changes = [{"cursor": self.cursor_for(seq), "action": action, "kind": kind, "media_id": media_id,
                    "camera_id": camera} for seq, action, kind, media_id, camera in rows]
        last = rows[-1][0] if rows else (after if cursor else self.head())
        return changes, self.cursor_for(last)
