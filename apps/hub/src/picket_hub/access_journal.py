"""The access journal: the changes to accounts and grants since the hub's data was last backed up.

A backup holds the accounts as they were when it was taken. A restore would bring back access that
was removed afterwards, and a password that was replaced, so it replays this journal on top of the
restored database. The file is `access-journal.jsonl` in the data directory. Each entry is appended
and fsynced when it is made, and a restore never overwrites it: the copy in the archive and the
host's copy are merged.

The journal records revocations and password changes. A revocation is a grant removed, an account
demoted, disabled or deleted, and sessions ended by an administrator. It does not record grants. A
grant made after a backup is therefore not restored. The restored hub gives less access than the
host had, never more. A password change is recorded with the new hash, so a password that leaked
before the backup stops working after the restore.

One JSON object per line, in time order. Every object has `at` (UTC) and `kind`:

  {"at": "...", "kind": "grant", "user_id": "...", "camera_id": "cam01", "action": "view_live"}
  {"at": "...", "kind": "user", "user_id": "...", "role": "viewer"}      an admin demoted to viewer
  {"at": "...", "kind": "user", "user_id": "...", "status": "disabled"}  a status other than active
  {"at": "...", "kind": "user", "user_id": "...", "deleted": true}
  {"at": "...", "kind": "sessions", "user_id": "..."}   sessions ended by an administrator
  {"at": "...", "kind": "password", "user_id": "...", "password_hash": "...",
   "emergency_verifier": "...", "must_change_password": false}   a password was set or changed

A restore replays the entries in order: a grant entry deletes that grant, a user entry sets the
role or status it names, a deleted account goes with its grants, and a password entry sets the
hash, the emergency verifier and the must-change flag it names. Sessions are not replayed: a
restore ends all of them, so every browser signs in again. The journal holds the hash and the
verifier, so it is kept no more open than the database file, and `record` refuses a journal that is
more open than the database file or that the process user does not own.

Entries are written before the database change they describe is committed. If the process stops in
between, the journal may hold a revocation the database never made. The restore then removes access
the host still had, which fails closed.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import time
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "access-journal.jsonl"
KINDS = ("grant", "user", "sessions", "password")
ACCOUNT_STATES = ("active", "pending", "disabled")
ROLES = ("admin", "viewer")
ACTIONS = ("view_live", "view_archive", "ptz", "export", "review")


UNWRITABLE = "the access journal cannot be written"
WIDER = "the access journal is more open than the database"
OWNER = "the access journal is owned by another user; run the hub and its admin commands as the service user"


class JournalError(ValueError):
    """The journal holds a line that cannot be read or applied, or an entry cannot be written. A
    write error raises it, and the caller then leaves its change uncommitted."""


def _stamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AccessJournal:
    def __init__(self, path: Path, now=time.time, database: Path | None = None) -> None:
        self.path = path
        self.now = now
        self.database = database

    def record(self, kind: str, **fields) -> None:
        """Append one entry and fsync it. When the write fails, the file is cut back to its size before the
        write when possible, and JournalError is raised. A crash in the middle of a write can leave a partial
        last line; parse skips it."""
        if kind not in KINDS:
            raise JournalError(f"unknown journal kind {kind!r}")
        line = json.dumps({"at": _stamp(self.now()), "kind": kind, **fields}, sort_keys=True) + "\n"
        try:
            # O_NOFOLLOW: a symlink at the journal's path is refused, not written through.
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise JournalError(UNWRITABLE) from None
        try:
            self._check_mode(fd)
            size = os.fstat(fd).st_size
            try:
                data, offset = line.encode("utf-8"), 0
                while offset < len(data):
                    offset += os.write(fd, data[offset:])
                os.fsync(fd)
            except OSError:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, size)
                raise JournalError(UNWRITABLE) from None
        finally:
            os.close(fd)

    def _check_mode(self, fd: int) -> None:
        """The journal must belong to the process user, and may not be more open than the database: a permission
        bit the database file lacks is refused. The hub creates both files 0600, so this only fails when someone
        widened the journal or ran a command as another user, which created the file under that user."""
        stat_result = os.fstat(fd)
        if stat_result.st_uid != os.geteuid():
            raise JournalError(OWNER)
        if self.database is None:
            return
        try:
            allowed = stat.S_IMODE(os.stat(self.database).st_mode)
        except OSError:
            raise JournalError(UNWRITABLE) from None
        if stat.S_IMODE(stat_result.st_mode) & ~allowed:
            raise JournalError(WIDER)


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
        if entry.get("action") not in ACTIONS or not isinstance(entry.get("camera_id"), str):
            raise JournalError("bad grant")
    elif kind == "user":
        if "deleted" in entry:
            if entry["deleted"] is not True:
                raise JournalError("bad user")
        elif not ({"status", "role"} & set(entry)):
            raise JournalError("bad user")
        if entry.get("status", "active") not in ACCOUNT_STATES or entry.get("role", "viewer") not in ROLES:
            raise JournalError("bad user")
    elif kind == "password":
        if not (isinstance(entry.get("password_hash"), str) and isinstance(entry.get("emergency_verifier"), str)
                and isinstance(entry.get("must_change_password"), bool)):
            raise JournalError("bad password")
    elif kind != "sessions":
        raise JournalError("unknown kind")
    if not isinstance(entry.get("user_id"), str):
        raise JournalError("no user")


def prune(entries: list[dict]) -> list[dict]:
    """The entries that still change the restored state. Only the last password entry of each account counts,
    and an account that is deleted in the journal takes none of its password entries. Replay gives the same result
    with them removed, so the restored journal stays short."""
    deleted = {e["user_id"] for e in entries if e["kind"] == "user" and e.get("deleted")}
    last: dict[str, int] = {}
    for index, entry in enumerate(entries):
        if entry["kind"] == "password":
            last[entry["user_id"]] = index
    return [entry for index, entry in enumerate(entries)
            if entry["kind"] != "password" or (entry["user_id"] not in deleted and last[entry["user_id"]] == index)]


def dump(entries: list[dict]) -> str:
    """The journal text for these entries, one sorted JSON object per line."""
    return "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in entries)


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
        elif kind == "password":
            db.execute("UPDATE users SET password_hash=?, emergency_verifier=?, must_change_password=? WHERE id=?",
                       (entry["password_hash"], entry["emergency_verifier"], int(entry["must_change_password"]),
                        entry["user_id"]))
        # "sessions" entries record an action; the restore ends every session, so there is nothing to replay
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "sessions" in tables:
        db.execute("DELETE FROM sessions")
    return len(entries)
