"""First-run setup, sign-up, user administration, guards, grants and the audit log over real HTTP."""

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running

API = "/api/v1"


@pytest.fixture
def admin(tmp_path, pki):
    """A hub with the first admin signed in; no storage node is needed for accounts."""
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


def other(admin) -> Browser:
    return Browser(TestClient(admin.app, base_url=ORIGIN))


def signup(browser, name, email=None, password="a long sign-up password"):
    return browser.post(f"{API}/signup", json={"user_name": name, "email": email or f"{name}@example.org",
                                               "password": password})


def user_by_name(admin, name):
    return next(u for u in admin.get(f"{API}/users").json()["users"] if u["user_name"] == name)


def create(admin, name, roles=("viewer",), password="initial password 1"):
    return admin.post(f"{API}/users", json={"user_name": name, "email": f"{name}@example.org",
                                            "roles": list(roles), "initial_password": password})


def test_user_body_has_the_contract_fields_and_no_secret(admin):
    users = admin.get(f"{API}/users").json()
    assert users["next_cursor"] is None
    (owner,) = users["users"]
    assert set(owner) == {"id", "user_name", "display_name", "email", "email_verified", "roles", "status", "enabled",
                          "totp_enabled", "must_change_password", "created_utc", "updated_utc", "last_sign_in_utc"}
    assert owner["roles"] == ["admin"] and owner["status"] == "active" and owner["enabled"] is True
    assert owner["email"] == "owner@example.org" and owner["email_verified"] is False
    assert "argon2" not in admin.get(f"{API}/users/{owner['id']}").text


def test_sign_up_is_neutral_and_pending_accounts_cannot_sign_in(admin):
    stranger = other(admin)
    first = signup(stranger, "stranger")
    assert first.status_code == 202 and first.json() == {"status": "pending_approval"}
    taken_name = signup(stranger, "stranger", email="new@example.org")
    taken_email = signup(stranger, "someone", email="STRANGER@example.org")
    taken_admin = signup(stranger, "owner")
    for response in (taken_name, taken_email, taken_admin):
        assert response.status_code == 202 and response.json() == first.json()
    pending = admin.get(f"{API}/users?status=pending").json()["users"]
    assert [u["user_name"] for u in pending] == ["stranger"]
    assert pending[0]["roles"] == ["viewer"] and pending[0]["enabled"] is False
    refused = stranger.sign_in("stranger", "a long sign-up password")
    wrong = stranger.sign_in("owner", "not the password!")
    assert refused.status_code == wrong.status_code == 401 and refused.json()["code"] == wrong.json()["code"]


def test_sign_up_checks_format_and_password_first(admin):
    stranger = other(admin)
    assert signup(stranger, "ab").status_code == 400                       # name too short
    assert signup(stranger, "x" * 33).status_code == 400                   # name too long
    assert signup(stranger, "valid", email="no-at-sign").status_code == 400
    assert signup(stranger, "valid", password="short").status_code == 400
    common = signup(stranger, "valid", password="qwerty123456")
    assert common.status_code == 400 and common.json()["code"] == "password_too_common"
    assert admin.get(f"{API}/users?status=pending").json()["users"] == []


def test_sign_up_is_throttled_per_address(admin):
    stranger = other(admin)
    statuses = [signup(stranger, f"user{i}").status_code for i in range(5)]
    assert statuses == [202] * 5
    throttled = signup(stranger, "user9")
    assert throttled.status_code == 429 and int(throttled.headers["retry-after"]) > 0


def test_registration_setting_turns_sign_up_off(admin):
    assert admin.get(f"{API}/settings/registration").json() == {"registration": "approval"}
    assert admin.request("PUT", f"{API}/settings/registration", json={"registration": "disabled"}).status_code == 200
    assert admin.get(f"{API}/setup/state").json()["registration"] == "disabled"
    refused = signup(other(admin), "stranger")
    assert refused.status_code == 403 and refused.json()["code"] == "registration_disabled"


def test_sign_up_is_closed_before_setup(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (_app, browser):
        refused = signup(browser, "early")
        assert refused.status_code == 403 and refused.json()["code"] == "registration_disabled"
        assert browser.get(f"{API}/setup/state").json()["setup_required"] is True


def test_approve_with_one_camera_then_the_user_sees_only_it(admin):
    stranger = other(admin)
    signup(stranger, "stranger")
    user_id = user_by_name(admin, "stranger")["id"]
    bad = admin.post(f"{API}/users/{user_id}/approve",
                     json={"roles": ["viewer"], "grants": [{"camera_id": "cam99", "actions": ["view_live"]}]})
    assert bad.status_code == 422 and bad.json()["code"] == "unknown_camera"
    approved = admin.post(f"{API}/users/{user_id}/approve", json={
        "roles": ["viewer"], "grants": [{"camera_id": "cam01", "actions": ["view_live", "view_archive"]}]})
    assert approved.status_code == 200 and approved.json()["status"] == "active"
    again = admin.post(f"{API}/users/{user_id}/approve", json={"roles": ["viewer"], "grants": []})
    assert again.status_code == 409 and again.json()["code"] == "not_pending"
    assert stranger.sign_in("stranger", "a long sign-up password").status_code == 200
    assert stranger.get(f"{API}/me").json()["roles"] == ["viewer"]
    assert [g["camera_id"] for g in admin.get(f"{API}/grants?user_id={user_id}").json()["grants"]] == ["cam01"]
    assert stranger.get(f"{API}/users").status_code == 403   # a viewer is not an admin


def test_reject_deletes_the_pending_account_and_frees_the_name(admin):
    stranger = other(admin)
    signup(stranger, "stranger")
    user_id = user_by_name(admin, "stranger")["id"]
    assert admin.post(f"{API}/users/{user_id}/reject").status_code == 204
    assert admin.get(f"{API}/users/{user_id}").status_code == 404
    owner_id = user_by_name(admin, "owner")["id"]
    assert admin.post(f"{API}/users/{owner_id}/reject").json()["code"] == "not_pending"
    assert signup(stranger, "stranger").status_code == 202
    assert user_by_name(admin, "stranger")["status"] == "pending"


def test_admin_creates_a_second_admin_who_must_change_the_password(admin):
    response = create(admin, "second", roles=["admin"])
    assert response.status_code == 201 and response.json()["must_change_password"] is True
    assert create(admin, "SECOND".lower()).json()["code"] == "user_name_taken"
    assert create(admin, "operator1", roles=["operator"]).status_code == 422
    second = other(admin)
    state = second.sign_in("second", "initial password 1")
    assert state.status_code == 200 and state.json()["state"] == "password_change_required"
    assert second.get(f"{API}/users").status_code == 401
    assert second.get(f"{API}/me").json()["must_change_password"] is True
    changed = second.request("PUT", f"{API}/me/password", json={"current_password": "initial password 1",
                                                                "new_password": "another strong passphrase"})
    assert changed.status_code == 200 and changed.json()["state"] == "active"
    assert second.get(f"{API}/users").status_code == 200


def test_the_last_active_admin_cannot_be_removed(admin):
    owner_id = user_by_name(admin, "owner")["id"]
    for method, url, body in (("PATCH", f"/users/{owner_id}", {"roles": ["viewer"]}),
                              ("PATCH", f"/users/{owner_id}", {"status": "disabled"}),
                              ("PATCH", f"/users/{owner_id}", {"enabled": False}),
                              ("DELETE", f"/users/{owner_id}", None)):
        response = admin.request(method, API + url, json=body)
        assert response.status_code == 409 and response.json()["code"] == "last_admin", (method, body)
    # with a second active admin the owner can step down, and then the second is the last one
    second_id = create(admin, "second", roles=["admin"]).json()["id"]
    pending_admin = create(admin, "third", roles=["admin"]).json()["id"]
    assert admin.request("PATCH", f"{API}/users/{pending_admin}", json={"status": "disabled"}).status_code == 200
    assert admin.request("PATCH", f"{API}/users/{owner_id}", json={"roles": ["viewer"]}).status_code == 200
    assert admin.get(f"{API}/users").status_code == 401   # demotion ended the owner's session
    second = other(admin)
    second.sign_in("second", "initial password 1")
    second.request("PUT", f"{API}/me/password", json={"current_password": "initial password 1",
                                                      "new_password": "another strong passphrase"})
    assert second.request("DELETE", f"{API}/users/{second_id}").json()["code"] == "last_admin"


def test_disable_and_revoke_end_sessions(admin):
    user_id = create(admin, "viewer1").json()["id"]
    viewer = other(admin)
    viewer.sign_in("viewer1", "initial password 1")
    assert viewer.get(f"{API}/me").status_code == 200
    assert admin.delete(f"{API}/users/{user_id}/sessions").status_code == 204
    assert viewer.get(f"{API}/me").status_code == 401
    viewer.sign_in("viewer1", "initial password 1")
    assert admin.request("PATCH", f"{API}/users/{user_id}", json={"status": "disabled"}).json()["enabled"] is False
    assert viewer.get(f"{API}/me").status_code == 401
    assert viewer.sign_in("viewer1", "initial password 1").status_code == 401


def test_password_reset_forces_a_change(admin):
    user_id = create(admin, "viewer1").json()["id"]
    assert admin.post(f"{API}/users/{user_id}/password-reset",
                      json={"new_password": "temporary password 2"}).status_code == 204
    viewer = other(admin)
    assert viewer.sign_in("viewer1", "initial password 1").status_code == 401
    assert viewer.sign_in("viewer1", "temporary password 2").json()["state"] == "password_change_required"


def test_grants_replace_the_whole_set(admin):
    user_id = create(admin, "viewer1").json()["id"]
    url = f"{API}/users/{user_id}/grants"
    body = {"grants": [{"camera_id": "cam01", "actions": ["view_live"]},
                       {"camera_id": "cam02", "actions": ["view_archive", "view_live"]}]}
    assert admin.request("PUT", url, json=body).json() == body
    assert admin.request("PUT", url, json={"grants": [{"camera_id": "cam02", "actions": ["view_archive"]}]}).status_code == 200
    assert admin.get(f"{API}/grants?user_id={user_id}").json()["grants"] == [
        {"user_id": user_id, "camera_id": "cam02", "actions": ["view_archive"]}]
    ptz = admin.request("PUT", url, json={"grants": [{"camera_id": "cam01", "actions": ["ptz", "view_live"]}]})
    assert ptz.status_code == 200 and ptz.json()["grants"] == [{"camera_id": "cam01", "actions": ["ptz", "view_live"]}]
    export = admin.request("PUT", url, json={"grants": [{"camera_id": "cam01", "actions": ["export"]}]})
    assert export.status_code == 200 and export.json()["grants"] == [{"camera_id": "cam01", "actions": ["export"]}]
    review = admin.request("PUT", url, json={"grants": [{"camera_id": "cam01", "actions": ["review"]}]})
    assert review.status_code == 200 and review.json()["grants"] == [{"camera_id": "cam01", "actions": ["review"]}]


def test_user_administration_needs_a_recent_sign_in(admin):
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as db:
        db.execute("UPDATE sessions SET recent_until = 0")
        db.commit()
    stale = create(admin, "viewer1")
    assert stale.status_code == 403 and stale.json()["code"] == "recent_sign_in_required"
    assert admin.post(f"{API}/session/reauth", json={"password": "wrong password"}).status_code == 401
    assert admin.post(f"{API}/session/reauth", json={"password": PASSWORD}).status_code == 200
    assert create(admin, "viewer1").status_code == 201


def test_a_password_change_needs_a_recent_sign_in(admin):
    create(admin, "viewer1")
    viewer = other(admin)
    assert viewer.sign_in("viewer1", "initial password 1").status_code == 200
    first = viewer.request("PUT", f"{API}/me/password", json={"current_password": "initial password 1",
                                                            "new_password": "another strong passphrase"})
    assert first.status_code == 200
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as db:
        db.execute("UPDATE sessions SET recent_until = 0")
        db.commit()
    stale = viewer.request("PUT", f"{API}/me/password", json={"current_password": "another strong passphrase",
                                                             "new_password": "yet another passphrase"})
    assert stale.status_code == 403 and stale.json()["code"] == "recent_sign_in_required"
    assert other(admin).sign_in("viewer1", "another strong passphrase").status_code == 200
    assert other(admin).sign_in("viewer1", "yet another passphrase").status_code == 401
    assert viewer.post(f"{API}/session/reauth", json={"password": "another strong passphrase"}).status_code == 200
    changed = viewer.request("PUT", f"{API}/me/password", json={"current_password": "another strong passphrase",
                                                              "new_password": "yet another passphrase"})
    assert changed.status_code == 200


def test_admin_routes_need_the_csrf_token(admin):
    response = admin.post(f"{API}/users", csrf=False, json={"user_name": "viewer1", "email": "v@example.org",
                                                            "roles": ["viewer"], "initial_password": "initial password 1"})
    assert response.status_code == 403 and response.json()["code"] == "csrf_failed"


def test_every_change_is_audited_without_secrets(admin):
    signup(other(admin), "stranger")
    user_id = user_by_name(admin, "stranger")["id"]
    admin.post(f"{API}/users/{user_id}/reject")
    other(admin).sign_in("owner", "not the password!")
    entries = admin.get(f"{API}/audit").json()["entries"]
    actions = [(e["action"], e["outcome"]) for e in entries]
    for expected in (("setup.complete", "success"), ("user.signup", "success"), ("user.reject", "success"),
                     ("session.sign_in", "failure")):
        assert expected in actions
    assert entries[0]["id"] > entries[-1]["id"]   # newest first
    text = admin.get(f"{API}/audit").text
    assert PASSWORD not in text and "a long sign-up password" not in text
    page = admin.get(f"{API}/audit?limit=1").json()
    assert len(page["entries"]) == 1 and page["next_cursor"]
    assert admin.get(f"{API}/audit?action=user.reject").json()["entries"][0]["target"] == {"type": "user", "id": user_id}


def test_version_1_database_is_upgraded_in_place(tmp_path, pki):
    from picket_hub import db as db_module
    path = tmp_path / "data" / "hub.sqlite3"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db_module.SCHEMA)
        raw.execute("INSERT INTO users(id, user_name, display_name, password_hash, role, created_utc) "
                    "VALUES ('6a1f0c5e-3f0e-4c35-9b53-0d0d0d0d0d0d', 'old', NULL, 'x', 'admin', '2026-11-01T00:00:00Z')")
        raw.execute("PRAGMA user_version = 1")
        raw.commit()
    config = make_config(tmp_path, pki)
    with running(config) as (_app, browser):
        assert browser.get(f"{API}/setup/state").json()["setup_required"] is False
        assert not (config.data_dir / "setup-token").exists()
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION == 12
        assert raw.execute("SELECT emergency_verifier FROM users WHERE user_name='old'").fetchone() == (None,)
        assert raw.execute("SELECT node_id, state FROM nodes").fetchall() == [("storage-test", "unreachable")]
        assert raw.execute("SELECT status, updated_utc FROM users").fetchone() == ("active", "2026-11-01T00:00:00Z")


def test_the_pending_queue_is_bounded_and_the_answer_stays_neutral(admin, monkeypatch):
    from picket_hub import accounts_api
    monkeypatch.setattr(accounts_api, "MAX_PENDING_USERS", 2)
    stranger = other(admin)
    answers = [signup(stranger, f"queued{i}") for i in range(3)]
    assert [a.status_code for a in answers] == [202] * 3 and answers[2].json() == answers[0].json()
    pending = admin.get(f"{API}/users?status=pending").json()["users"]
    assert [u["user_name"] for u in pending] == ["queued0", "queued1"]
