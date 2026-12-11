"""The access journal: every change to who may see what, kept beside the hub database.

A backup holds the accounts as they were when it was taken. Restoring it would bring back grants,
roles and accounts that were removed later, so a restore replays this journal on top of the
restored database. The file is `access-journal.jsonl` in the data directory. It is appended and
fsynced on each change, and a restore never overwrites it: the copy in the archive and the host's
copy are merged, keeping every entry.

One JSON object per line, in time order. Every object has `at` (UTC) and `kind`:

  {"at": "...", "kind": "grant", "user_id": "...", "camera_id": "cam01", "action": "view_live", "granted": false}
  {"at": "...", "kind": "user", "user_id": "...", "role": "viewer", "status": "disabled"}   (role, status: any of them)
  {"at": "...", "kind": "user", "user_id": "...", "deleted": true}
  {"at": "...", "kind": "sessions", "user_id": "..."}   sessions ended by an administrator

The last entry for a grant or an account decides its state. A grant that was removed and then
given back is therefore replayed as given back. Sessions are never replayed: a restore ends all
of them, so every browser signs in again.

Entries are written before the database change they describe is committed, for removals and for
grants alike. If the process stops in between, the journal may hold a change the database never
made. For a removal that is safe: the restore removes access the host still had, which fails
closed. For a grant it is not: the restore would give access that the database never granted. That
window is one commit wide, and it stays open until grants are journaled after their commit. That
ordering change is not made here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "access-journal.jsonl"
KINDS = ("grant", "user", "sessions")
ACCOUNT_STATES = ("active", "pending", "disabled")
ROLES = ("admin", "viewer")
ACTIONS = ("view_live", "view_archive", "ptz")


class JournalError(ValueError):
    """The journal holds a line that cannot be read or applied."""


def _stamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AccessJournal:
    def __init__(self, path: Path, now=time.time) -> None:
        self.path = path
        self.now = now

    def record(self, kind: str, **fields) -> None:
        if kind not in KINDS:
            raise JournalError(f"unknown journal kind {kind!r}")
        line = json.dumps({"at": _stamp(self.now()), "kind": kind, **fields}, sort_keys=True) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            data, offset = line.encode("utf-8"), 0
            while offset < len(data):
                offset += os.write(fd, data[offset:])
            os.fsync(fd)
        finally:
            os.close(fd)


def parse(text: str) -> list[dict]:
    """The entries of a journal. A last line cut off by a crash is skipped; any other bad line is an error."""
    lines = text.splitlines(keepends=True)
    entries = []
    for number, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
            _check(entry)
        except (ValueError, TypeError, KeyError) as exc:
            if number == len(lines) and not raw.endswith("\n"):
                break
            raise JournalError(f"journal line {number} cannot be read ({type(exc).__name__})") from None
        entries.append(entry)
    return entries


def _check(entry: dict) -> None:
    if not isinstance(entry, dict) or not isinstance(entry.get("at"), str):
        raise JournalError("not an entry")
    kind = entry["kind"]
    if kind == "grant":
        if not isinstance(entry["granted"], bool) or entry["action"] not in ACTIONS:
            raise JournalError("bad grant")
    elif kind == "user":
        if "deleted" in entry:
            if entry["deleted"] is not True:
                raise JournalError("bad user")
        elif not ({"status", "role"} & set(entry)):
            raise JournalError("bad user")
        if entry.get("status", "active") not in ACCOUNT_STATES or entry.get("role", "viewer") not in ROLES:
            raise JournalError("bad user")
    elif kind != "sessions":
        raise JournalError("unknown kind")
    if not isinstance(entry.get("user_id"), str) and kind != "grant":
        raise JournalError("no user")
    if kind == "grant" and (not isinstance(entry.get("user_id"), str) or not isinstance(entry.get("camera_id"), str)):
        raise JournalError("bad grant")


def merge(older: str, newer: str) -> str:
    """The entries of the archive's copy and the host's copy, in file order. The journal only grows, so
    the two copies share a leading run of entries; that run is kept once and the rest of each follows.
    Entries are never reordered: a repeated change to the same grant must replay in sequence."""
    first = [json.dumps(entry, sort_keys=True) for entry in parse(older)]
    second = [json.dumps(entry, sort_keys=True) for entry in parse(newer)]
    shared = 0
    while shared < min(len(first), len(second)) and first[shared] == second[shared]:
        shared += 1
    return "".join(line + "\n" for line in first + second[shared:])


def replay(db: sqlite3.Connection, entries: list[dict]) -> int:
    """Apply the journal to a restored database, in order, and end every session. Returns the entry count."""
    for entry in entries:
        kind = entry["kind"]
        if kind == "grant":
            if entry["granted"]:
                db.execute("INSERT OR IGNORE INTO grants(user_id, camera_id, action) "
                           "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM users WHERE id=?)",
                           (entry["user_id"], entry["camera_id"], entry["action"], entry["user_id"]))
            else:
                db.execute("DELETE FROM grants WHERE user_id=? AND camera_id=? AND action=?",
                           (entry["user_id"], entry["camera_id"], entry["action"]))
        elif kind == "user":
            if entry.get("deleted"):
                db.execute("DELETE FROM grants WHERE user_id=?", (entry["user_id"],))
                db.execute("DELETE FROM users WHERE id=?", (entry["user_id"],))
            else:
                sets, args = [], []
                for column in ("role", "status"):
                    if column in entry:
                        sets.append(f"{column}=?")
                        args.append(entry[column])
                db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, entry["user_id"]))
        # "sessions" entries record an action; the restore ends every session, so there is nothing to replay
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "sessions" in tables:
        db.execute("DELETE FROM sessions")
    return len(entries)
