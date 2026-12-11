"""A stranger cannot extend a live session, and the owner's requests do."""

import uuid

from fastapi.testclient import TestClient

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
        start, idle = 2_000_000_000, config.session.idle_seconds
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
        start, idle = 2_000_000_000, config.session.idle_seconds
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
        before = hub.live.clock() - 20
        hub.live.sessions[session_id] = LiveSession(id=session_id, camera_id="cam01", user_id=owner_id,
                                                    codec="h264", last_seen=before)

        refused = stranger.get(f"{API}/live-sessions/{session_id}")
        assert refused.status_code == 404 and refused.json()["code"] == "not_found"
        assert hub.live.sessions[session_id].last_seen == before, "a stranger's request must not touch the session"

        assert owner.get(f"{API}/live-sessions/{session_id}").status_code == 200
        assert hub.live.sessions[session_id].last_seen > before, "the owner's request renews the session"
