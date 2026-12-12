"""The access journal: a damaged line stops a read, merge and replay follow the file's order, a write that
fails leaves the journal and the database as they were, and a restore refuses a journal it cannot read."""

import json
import os
from unittest import mock

import pytest

from picket_hub import backup
from picket_hub.access_journal import FILE_NAME as JOURNAL, AccessJournal, JournalError, merge, parse, replay
from picket_hub.auth import Accounts
from picket_hub.config import SessionConfig
from picket_hub.db import Database
from tests.conftest import make_config, running

API = "/api/v1"
PASSWORD = "viewer password 1"


def line(kind: str, **fields) -> str:
    return json.dumps({"at": "2026-12-01T00:00:00Z", "kind": kind, **fields}, sort_keys=True) + "\n"


@pytest.fixture
def accounts(tmp_path) -> Accounts:
    return Accounts(Database(tmp_path / "hub.sqlite3"), SessionConfig())


def role_of(accounts: Accounts, user_id: str) -> str:
    with accounts.db.connect() as db:
        return db.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()[0]


# -- reading ---------------------------------------------------------------------------------

def test_a_damaged_line_in_the_middle_is_an_error():
    good = line("sessions", user_id="u1")
    with pytest.raises(JournalError):
        parse(good + "{not json\n" + good)


def test_a_cut_off_last_line_is_skipped():
    assert len(parse(line("sessions", user_id="u1") + '{"at": "2026-12')) == 1


def test_an_unknown_kind_is_an_error():
    with pytest.raises(JournalError):
        parse(line("bogus", user_id="u1"))


def test_a_user_entry_must_name_a_known_role_or_status():
    with pytest.raises(JournalError):
        parse(line("user", user_id="u1", role="owner"))


# -- merging ---------------------------------------------------------------------------------

def test_merge_keeps_the_shared_entries_once_and_the_rest_in_order():
    a, b, c = (line("sessions", user_id=name) for name in "abc")
    assert merge(a + b, a + b + c) == a + b + c, "a copy that grew keeps its shared run once"
    assert merge(a + b, a + c) == a + b + c, "copies that diverged keep both tails, in order"


# -- replaying -------------------------------------------------------------------------------

def test_replay_applies_role_status_and_deletion_and_ends_every_session(accounts):
    accounts.create_user("second", PASSWORD, "admin")   # keeps the last-admin rule satisfied
    boss = accounts.create_user("boss", PASSWORD, "admin").id
    viewer = accounts.create_user("viewer1", PASSWORD, "viewer").id
    gone = accounts.create_user("gone", PASSWORD, "viewer").id
    accounts.grant("viewer1", "cam01", ("view_live", "view_archive"))
    accounts.grant("gone", "cam01", ("view_live",))
    accounts.open_session(accounts.authenticate("viewer1", PASSWORD))
    entries = [
        {"kind": "user", "user_id": boss, "role": "viewer"},
        {"kind": "user", "user_id": viewer, "status": "disabled"},
        {"kind": "user", "user_id": gone, "deleted": True},
        {"kind": "grant", "user_id": viewer, "camera_id": "cam01", "action": "view_live"},
    ]
    with accounts.db.connect() as db:
        assert replay(db, entries) == 4
    with accounts.db.connect() as db:
        users = {row["id"]: (row["role"], row["status"]) for row in db.execute("SELECT id, role, status FROM users")}
        grants = [tuple(row) for row in db.execute("SELECT user_id, camera_id, action FROM grants")]
        sessions = db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    assert users[boss] == ("viewer", "active")
    assert users[viewer] == ("viewer", "disabled")
    assert gone not in users
    assert grants == [(viewer, "cam01", "view_archive")]
    assert sessions == 0


# -- writing ---------------------------------------------------------------------------------

def test_a_write_that_fails_part_way_is_cut_off_and_the_change_is_not_made(accounts):
    accounts.create_user("second", PASSWORD, "admin")   # keeps the last-admin rule satisfied
    boss = accounts.create_user("boss", PASSWORD, "admin").id
    journal = accounts.journal.path
    journal.write_text(line("sessions", user_id="earlier"), encoding="utf-8")
    before = journal.read_bytes()
    real_write = os.write

    def torn_write(fd, data):
        real_write(fd, data[:9])   # the first bytes reach the file, then the disk fails
        raise OSError(28, "No space left on device")

    with mock.patch.object(os, "write", torn_write), pytest.raises(JournalError):
        accounts.update_user(boss, role="viewer")
    assert journal.read_bytes() == before, "no partial line stays in the journal"
    assert role_of(accounts, boss) == "admin", "the database was not changed"


def test_a_sync_that_fails_removes_the_entry_it_could_not_make_durable(accounts):
    accounts.create_user("second", PASSWORD, "admin")   # keeps the last-admin rule satisfied
    boss = accounts.create_user("boss", PASSWORD, "admin").id
    with mock.patch.object(os, "fsync", side_effect=OSError(5, "I/O error")), pytest.raises(JournalError):
        accounts.update_user(boss, role="viewer")
    assert accounts.journal.path.read_bytes() == b""
    assert role_of(accounts, boss) == "admin"


def test_a_journal_that_cannot_be_opened_refuses_the_change(accounts):
    accounts.create_user("second", PASSWORD, "admin")   # keeps the last-admin rule satisfied
    boss = accounts.create_user("boss", PASSWORD, "admin").id
    accounts.journal = AccessJournal(accounts.db.path.parent / "no-such-directory" / JOURNAL)
    with pytest.raises(JournalError):
        accounts.update_user(boss, role="viewer")
    assert role_of(accounts, boss) == "admin"


def test_a_change_that_cannot_be_journaled_answers_503_and_changes_nothing(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        boss = accounts.create_user("boss", PASSWORD, "admin").id
        (config.data_dir / JOURNAL).mkdir()   # a directory where the journal file belongs: every append fails
        response = admin.request("PATCH", f"{API}/users/{boss}", json={"roles": ["viewer"]})
        assert response.status_code == 503
        assert response.json()["code"] == "journal_unavailable"
        assert admin.get(f"{API}/users/{boss}").json()["roles"] == ["admin"]


# -- restoring -------------------------------------------------------------------------------

def make_state(tmp_path, name: str):
    state = tmp_path / name
    Database(state / "hub.sqlite3")   # the schema only
    return state


def archive_of(tmp_path, state):
    config = tmp_path / f"{state.name}.toml"
    config.write_text('data_dir = "/nonexistent"\n', encoding="utf-8")
    archive = tmp_path / f"{state.name}.tar"
    backup.create(config_path=config, state_dir=state, output=archive)
    return archive


def test_a_host_journal_that_cannot_be_read_stops_the_restore_before_anything_moves(tmp_path):
    archive = archive_of(tmp_path, make_state(tmp_path, "source"))
    host = make_state(tmp_path, "host")
    (host / JOURNAL).write_bytes(b"\xff\xfe\n")
    with pytest.raises(backup.BackupError, match="cannot be read"):
        backup.restore(archive, state_dir=host, config_dir=tmp_path / "etc", replace=True)
    assert (host / JOURNAL).read_bytes() == b"\xff\xfe\n"


def test_a_journal_without_a_database_is_refused_by_the_restore(tmp_path):
    source = tmp_path / "journal-only"
    source.mkdir()
    (source / JOURNAL).write_text(line("sessions", user_id="u1"), encoding="utf-8")
    archive = archive_of(tmp_path, source)
    target = tmp_path / "restored"
    with pytest.raises(backup.BackupError, match="no hub database"):
        backup.restore(archive, state_dir=target, config_dir=tmp_path / "etc")
    assert not target.exists()
