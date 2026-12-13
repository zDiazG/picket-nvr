"""Session and access hardening: a stream's background check does not renew an idle session, a stranger
cannot extend a live session, and access removed before a backup stays removed after its restore."""

import uuid

from fastapi.testclient import TestClient

from picket_hub import backup
from picket_hub.live import LiveSession
from tests.conftest import ORIGIN, Browser, make_config, running

API = "/api/v1"
VIEWER = "viewer password 1"


def signed_in(app, user: str, password: str = VIEWER) -> Browser:
    browser = Browser(TestClient(app, base_url=ORIGIN))
    assert browser.sign_in(user, password).status_code == 200
    return browser


def last_seen(accounts, token: str) -> int:
    with accounts.db.connect() as db:
        return db.execute("SELECT last_seen FROM sessions WHERE token_hash=?",
                          (accounts._hash(token),)).fetchone()[0]


def test_a_background_check_does_not_extend_an_idle_session(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        token = admin.client.cookies[config.session.cookie_name]
        start, idle = int(accounts.now()), config.session.idle_seconds
        with accounts.db.connect() as db:
            db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (start, accounts._hash(token)))
        accounts.now = lambda: start + idle - 60

        # the stream's check, asked a minute before the idle limit, leaves the timer where the browser left it
        assert accounts.load_session(token, renew=False) is not None
        assert last_seen(accounts, token) == start

        # the same check after the limit ends the session
        accounts.now = lambda: start + idle + 1
        assert accounts.load_session(token, renew=False) is None
        with accounts.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM sessions WHERE token_hash=?",
                              (accounts._hash(token),)).fetchone()[0] == 0


def test_a_renewing_read_still_extends_the_session(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        token = admin.client.cookies[config.session.cookie_name]
        start, idle = int(accounts.now()), config.session.idle_seconds
        with accounts.db.connect() as db:
            db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (start, accounts._hash(token)))
        accounts.now = lambda: start + idle - 60
        assert accounts.load_session(token) is not None
        assert last_seen(accounts, token) == start + idle - 60
        accounts.now = lambda: start + idle + 1
        assert accounts.load_session(token) is not None, "a renewed session is not idle yet"


def test_a_stranger_cannot_extend_a_live_session(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        hub = app.state.hub
        owner_id = hub.accounts.create_user("viewer1", VIEWER, "viewer").id
        hub.accounts.create_user("viewer2", VIEWER, "viewer")
        hub.accounts.grant("viewer1", "cam01", ("view_live",))
        hub.accounts.grant("viewer2", "cam01", ("view_live",))
        owner, stranger = signed_in(app, "viewer1"), signed_in(app, "viewer2")

        session_id = str(uuid.uuid4())
        before = hub.live.clock() - 5   # inside the live session's TTL (20 s in the test config)
        hub.live.sessions[session_id] = LiveSession(id=session_id, camera_id="cam01", user_id=owner_id,
                                                    codec="h264", last_seen=before)

        refused = stranger.get(f"{API}/live-sessions/{session_id}")
        assert refused.status_code == 404 and refused.json()["code"] == "not_found"
        assert hub.live.sessions[session_id].last_seen == before, "a stranger's request must not touch the session"

        assert owner.get(f"{API}/live-sessions/{session_id}").status_code == 200
        assert hub.live.sessions[session_id].last_seen > before, "the owner's request renews the session"


def test_only_revocations_are_journaled(tmp_path, pki):
    config = make_config(tmp_path, pki)
    journal = config.data_dir / "access-journal.jsonl"
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        viewer_id = accounts.create_user("viewer1", VIEWER, "viewer").id
        boss_id = accounts.create_user("boss", VIEWER, "admin").id
        accounts.grant("viewer1", "cam01", ("view_live", "view_archive"))
        assert not journal.exists(), "a grant is not journaled"
        accounts.update_user(viewer_id, role="admin")
        assert not journal.exists(), "a promotion is not journaled"
        accounts.update_user(boss_id, role="viewer")
        accounts.update_user(viewer_id, status="disabled")
        accounts.replace_grants(viewer_id, [("cam01", ["view_archive"])])
        lines = journal.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        assert '"role": "viewer"' in lines[0] and boss_id in lines[0]
        assert '"status": "disabled"' in lines[1] and viewer_id in lines[1]
        assert '"action": "view_live"' in lines[2] and '"kind": "grant"' in lines[2]
        assert all('"granted"' not in line and '"role": "admin"' not in line for line in lines)


def test_a_restore_does_not_restore_a_grant_made_after_the_backup(tmp_path, pki):
    config = make_config(tmp_path, pki)
    config_file = tmp_path / "hub.toml"
    config_file.write_text(f'data_dir = "{config.data_dir}"\n', encoding="utf-8")
    archive = tmp_path / "backup" / "hub.tar"
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        hub = app.state.hub
        viewer_id = hub.accounts.create_user("viewer1", VIEWER, "viewer").id
        hub.accounts.grant("viewer1", "cam01", ("view_live", "view_archive"))
        viewer = signed_in(app, "viewer1")
        token = viewer.client.cookies[config.session.cookie_name]
        assert viewer.get(f"{API}/me").status_code == 200
        backup.create(config_path=config_file, state_dir=config.data_dir, output=archive)

        # after the backup: both grants are removed, one is given again, and the session is ended
        hub.accounts.replace_grants(viewer_id, [])
        hub.accounts.replace_grants(viewer_id, [("cam01", ["view_archive"])])
        assert admin.delete(f"{API}/users/{viewer_id}/sessions").status_code == 204

    report = backup.restore(archive, state_dir=config.data_dir, config_dir=tmp_path / "etc-restored", replace=True)
    # the two removals and the ended sessions are replayed; the grant given after the backup is not journaled
    assert report["restored"]["journal_entries"] == 3
    journal = (config.data_dir / "access-journal.jsonl").read_text(encoding="utf-8")
    assert journal.count('"kind": "grant"') == 2 and '"kind": "sessions"' in journal
    assert journal.count('"action": "view_archive"') == 1 and journal.count('"action": "view_live"') == 1

    with running(config) as (app, _admin):
        hub = app.state.hub
        assert hub.accounts.list_grants(viewer_id, None) == [], "the grant made after the backup is not restored"
        # the session from before the restore does not work, and the account signs in again
        stale = Browser(TestClient(app, base_url=ORIGIN))
        stale.client.cookies.set(config.session.cookie_name, token, domain="hub.test", path="/")
        assert stale.get(f"{API}/me").status_code == 401
        assert signed_in(app, "viewer1").get(f"{API}/me").status_code == 200
