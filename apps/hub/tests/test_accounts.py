"""Sign-up, sign-in, sessions, CSRF, throttle and grants over real HTTP, Argon2 and SQLite."""

import sqlite3
import hashlib
import hmac
import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running
from picket_hub import admin
from picket_hub import auth
from picket_hub.identity_sync import build_snapshot


@pytest.fixture
def fresh(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        browser.config = config
        yield browser


def cookie_header(response) -> str:
    return response.headers["set-cookie"]


def test_setup_creates_the_first_admin_once(fresh):
    token_file = fresh.config.data_dir / "setup-token"
    assert token_file.stat().st_mode & 0o777 == 0o600
    assert fresh.get("/api/v1/setup/state").json() == {"setup_required": True, "registration": "disabled"}
    response = fresh.setup(fresh.config)
    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "active" and len(body["csrf_token"]) >= 32
    assert not token_file.exists()
    assert fresh.get("/api/v1/setup/state").json() == {"setup_required": False, "registration": "approval"}
    again = fresh.post("/api/v1/setup/admin", json={"setup_token": "x", "user_name": "second",
                                                    "email": "s@example.org", "password": PASSWORD})
    assert again.status_code == 409 and again.json()["code"] == "setup_complete"
    assert {"code", "message", "request_id"} == set(again.json())


def test_setup_refuses_a_wrong_token_and_throttles(fresh):
    body = {"setup_token": "not-the-token", "user_name": "owner", "email": "o@example.org", "password": PASSWORD}
    statuses = [fresh.post("/api/v1/setup/admin", json=body) for _ in range(5)]
    assert all(r.status_code == 403 and r.json()["code"] == "setup_token_invalid" for r in statuses)
    assert fresh.post("/api/v1/setup/admin", json=body).status_code == 429
    assert fresh.get("/api/v1/setup/state").json()["setup_required"] is True
    missing = dict(body)
    del missing["setup_token"]
    assert fresh.post("/api/v1/setup/admin", json=missing).status_code == 400


def test_the_setup_token_never_reaches_the_log_or_a_response(tmp_path, pki, caplog):
    config = make_config(tmp_path, pki)
    with caplog.at_level("WARNING"), running(config) as (_app, browser):
        token = (config.data_dir / "setup-token").read_text().strip()
        assert str(config.data_dir / "setup-token") in caplog.text and token not in caplog.text
        assert token not in browser.get("/api/v1/setup/state").text
        assert token not in browser.setup(config).text


def test_session_cookie_attributes(fresh):
    response = fresh.setup(fresh.config)
    header = cookie_header(response)
    assert header.startswith("__Host-picket-session=")
    attributes = {part.strip().lower() for part in header.split(";")[1:]}
    assert {"secure", "httponly", "samesite=strict", "path=/"} <= attributes, header
    assert not any(a.startswith("domain") for a in attributes)


def test_password_is_stored_as_argon2id_and_never_returned(fresh):
    fresh.setup(fresh.config)
    with closing(sqlite3.connect(fresh.config.data_dir / "hub.sqlite3")) as db:
        stored, emergency = db.execute("SELECT password_hash, emergency_verifier FROM users").fetchone()
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    assert emergency.startswith("scrypt:32768:8:1:") and PASSWORD not in emergency
    assert PASSWORD not in fresh.get("/api/v1/me").text


def test_login_does_not_restore_a_password_changed_during_verification(tmp_path, pki, monkeypatch):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        with accounts.db.connect() as db:
            db.execute("UPDATE users SET emergency_verifier=NULL WHERE user_name='owner'")
        original = auth.verify_password
        replacement = "A different password 982!"

        def verify_then_change(stored, supplied):
            result = original(stored, supplied)
            accounts.set_password("owner", replacement)
            return result

        monkeypatch.setattr(auth, "verify_password", verify_then_change)
        assert accounts.authenticate("owner", PASSWORD) is None
        monkeypatch.setattr(auth, "verify_password", original)
        assert accounts.authenticate("owner", replacement) is not None
        with accounts.db.connect() as db:
            verifier = db.execute("SELECT emergency_verifier FROM users WHERE user_name='owner'").fetchone()[0]
        assert verifier is not None


def test_emergency_snapshot_is_signed_and_contains_only_identity_and_grants(tmp_path, pki):
    config = make_config(tmp_path, pki)
    key = b"test-only-signing-key-that-is-long-enough"
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        hub = app.state.hub
        snapshot = build_snapshot(hub, key, now=1_800_000_000)
        signature = snapshot.pop("signature")
        canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode("utf-8")
        assert hmac.compare_digest(signature, hmac.new(key, canonical, hashlib.sha256).hexdigest())
        assert set(snapshot) == {"schema", "generation", "issued_at", "expires_at", "accounts"}
        account = snapshot["accounts"][0]
        assert set(account) == {"user_id", "user_name", "verifier", "role", "grants"}
        assert len(account["user_id"]) == 36
        assert account["user_name"] == "owner" and account["role"] == "admin"
        assert {grant["camera_id"] for grant in account["grants"]} == {"cam01", "cam02"}
        assert all(grant["actions"] == ["view_live", "view_archive", "ptz"]
                   for grant in account["grants"])
        assert "email" not in account and "password" not in account


def test_short_password_is_refused(fresh):
    response = fresh.setup(fresh.config, password="short")
    assert response.status_code == 400 and response.json()["code"] == "invalid_request"
    common = fresh.setup(fresh.config, password="password1234")
    assert common.status_code == 400 and common.json()["code"] == "password_too_common"
    assert fresh.get("/api/v1/setup/state").json()["setup_required"] is True


def test_sign_in_current_and_sign_out(fresh):
    setup = fresh.setup(fresh.config, display_name="Owner")
    fresh.csrf = setup.json()["csrf_token"]
    assert fresh.delete("/api/v1/session", csrf=False).status_code == 403   # sign-out needs the token too
    assert fresh.delete("/api/v1/session").status_code == 204   # end the setup session
    assert fresh.get("/api/v1/me").status_code == 401

    response = fresh.sign_in("owner")
    assert response.status_code == 200
    me = fresh.get("/api/v1/me").json()
    assert me["user_name"] == "owner" and me["roles"] == ["admin"] and me["display_name"] == "Owner"
    assert fresh.get("/api/v1/me").json()["id"] == me["id"]
    assert fresh.get("/api/v1/session").status_code == 404   # not a route of the contract

    assert fresh.delete("/api/v1/session").status_code == 204
    assert fresh.get("/api/v1/me").status_code == 401
    assert fresh.delete("/api/v1/session").status_code == 204   # repeating is fine


def test_wrong_password_and_unknown_user_look_the_same(fresh):
    fresh.setup(fresh.config)
    wrong = fresh.sign_in("owner", "not the password!")
    unknown = fresh.sign_in("nobody", "not the password!")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["code"] == unknown.json()["code"] == "invalid_credentials"
    assert wrong.json()["message"] == unknown.json()["message"]


def test_failed_sign_ins_are_throttled(fresh):
    fresh.setup(fresh.config)
    statuses = [fresh.sign_in("owner", "wrong password 1").status_code for _ in range(5)]
    assert statuses == [401] * 5
    locked = fresh.sign_in("owner", PASSWORD)   # even the right password waits
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) > 0
    assert locked.json()["code"] == "too_many_requests"


def test_writes_need_origin_and_csrf_token(hub):
    body = {"session_id": "6a1f0c5e-3f0e-4c35-9b53-0d0d0d0d0d0d", "accept_video_codecs": ["h264"]}
    no_token = hub.post("/api/v1/cameras/cam01/live", json=body, csrf=False)
    assert no_token.status_code == 403 and no_token.json()["code"] == "csrf_failed"
    wrong = hub.post("/api/v1/cameras/cam01/live", json=body, headers={"X-CSRF-Token": "x" * 43})
    assert wrong.status_code == 403
    foreign = hub.post("/api/v1/cameras/cam01/live", json=body, origin="https://evil.example")
    assert foreign.status_code == 403 and foreign.json()["code"] == "csrf_failed"
    missing = hub.post("/api/v1/cameras/cam01/live", json=body, origin=None)
    assert missing.status_code == 403


def test_sign_in_checks_the_origin(fresh):
    fresh.setup(fresh.config)
    response = fresh.post("/api/v1/session", json={"user_name": "owner", "password": PASSWORD},
                          origin="https://evil.example")
    assert response.status_code == 403


def test_sign_in_needs_json(fresh):
    fresh.setup(fresh.config)
    response = fresh.post("/api/v1/session", content="user_name=owner&password=x",
                          headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 400


def test_session_expires_when_idle(tmp_path, pki):
    config = make_config(tmp_path, pki, session={"idle_seconds": 60})
    with running(config) as (app, browser):
        browser.setup(config)
        assert browser.get("/api/v1/me").status_code == 200
        with closing(sqlite3.connect(config.data_dir / "hub.sqlite3")) as db:
            db.execute("UPDATE sessions SET last_seen = last_seen - 3600")
            db.commit()
        assert browser.get("/api/v1/me").status_code == 401


def test_viewer_sees_only_granted_cameras(hub, tmp_path, monkeypatch):
    # the command line program works on the database the running hub uses
    password_file = tmp_path / "pw"
    password_file.write_text("viewer password 1\n")
    monkeypatch.setenv("PICKET_PASSWORD_FILE", str(password_file))
    toml = tmp_path / "hub.toml"
    toml.write_text(_toml_for(hub.config))
    assert admin.main(["--config", str(toml), "create-user", "viewer1", "--role", "viewer"]) == 0
    assert admin.main(["--config", str(toml), "create-user", "viewer1"]) == 1   # name taken
    assert admin.main(["--config", str(toml), "grant", "viewer1", "cam99"]) == 1   # unknown camera
    assert admin.main(["--config", str(toml), "grant", "viewer1", "cam01"]) == 0

    assert len(hub.get("/api/v1/cameras").json()["cameras"]) == 2   # the admin sees every camera

    other = Browser(TestClient(hub.app, base_url=ORIGIN))
    assert other.sign_in("viewer1", "viewer password 1").status_code == 200
    cameras = other.get("/api/v1/cameras").json()["cameras"]
    assert [c["id"] for c in cameras] == ["cam01"]
    assert cameras[0]["actions"] == ["view_archive", "view_live"]
    assert other.get("/api/v1/cameras/cam01").status_code == 200
    assert other.get("/api/v1/cameras/cam02").status_code == 404   # looks like a camera that does not exist
    assert other.get("/api/v1/cameras/cam99").status_code == 404
    start = "from=2026-11-14T10:00:00Z&to=2026-11-14T11:00:00Z"
    assert other.get(f"/api/v1/cameras/cam02/coverage?{start}").status_code == 404
    assert other.get(f"/api/v1/cameras/cam02/playlist?{start}").status_code == 404
    assert other.get("/api/v1/cameras/cam02/still").status_code == 404


def _toml_for(config) -> str:
    cams = "\n".join(f'[[cameras]]\nid = "{c.id}"\nname = "{c.name}"\nrestream_url = "rtsp://127.0.0.1:9/x"\n'
                     for c in config.cameras)
    s = config.storage
    return (f'data_dir = "{config.data_dir}"\npublic_origin = "{config.public_origin}"\n'
            f'[listen]\nhost = "127.0.0.1"\nport = 1\n'
            f'[storage]\nbase_url = "{s.base_url}"\nnode_id = "{s.node_id}"\nclient_cert = "{s.client_cert}"\n'
            f'client_key = "{s.client_key}"\nca = "{s.ca}"\n{cams}')


def test_sign_out_revokes_the_session_on_the_server(fresh):
    """A copied cookie stops working at sign-out; nothing waits for it to expire."""
    setup = fresh.setup(fresh.config)
    fresh.csrf = setup.json()["csrf_token"]
    cookie = fresh.client.cookies.get("__Host-picket-session")
    assert cookie
    assert fresh.delete("/api/v1/session").status_code == 204
    with closing(sqlite3.connect(fresh.config.data_dir / "hub.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    replay = TestClient(fresh.client.app, base_url=ORIGIN, cookies={"__Host-picket-session": cookie})
    assert replay.get("/api/v1/me").status_code == 401


def test_each_session_has_its_own_csrf_token(fresh):
    setup = fresh.setup(fresh.config)
    first = setup.json()["csrf_token"]
    second_browser = Browser(TestClient(fresh.client.app, base_url=ORIGIN))
    assert second_browser.sign_in("owner").status_code == 200
    second = second_browser.csrf
    assert first != second and len(first) >= 32 and len(second) >= 32
    # a token from another session does not open this one, and /me hands the page its own
    wrong = second_browser.request("DELETE", "/api/v1/session", headers={"X-CSRF-Token": first})
    assert wrong.status_code == 403 and wrong.json()["code"] == "csrf_failed"
    assert second_browser.get("/api/v1/me").json()["session"]["csrf_token"] == second
    assert second_browser.delete("/api/v1/session").status_code == 204
    assert fresh.get("/api/v1/me").status_code == 200   # the other session is untouched


def test_changing_a_password_ends_its_sessions(fresh, tmp_path, monkeypatch):
    setup = fresh.setup(fresh.config)
    fresh.csrf = setup.json()["csrf_token"]
    toml = tmp_path / "hub.toml"
    toml.write_text(_toml_for(fresh.config))
    password_file = tmp_path / "pw"
    password_file.write_text("a brand new password\n")
    monkeypatch.setenv("PICKET_PASSWORD_FILE", str(password_file))
    assert admin.main(["--config", str(toml), "set-password", "owner"]) == 0
    assert fresh.get("/api/v1/me").status_code == 401
    assert fresh.sign_in("owner", PASSWORD).status_code == 401
    assert fresh.sign_in("owner", "a brand new password").status_code == 200
