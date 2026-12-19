"""A user's notification settings over real HTTP and SQLite."""

import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running
from picket_hub import db as db_module
from picket_hub.notify_prefs import DEFAULT_CATEGORIES

API = "/api/v1"


@pytest.fixture
def admin(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


@pytest.fixture
def viewer(admin):
    created = admin.post(f"{API}/users", json={"user_name": "viewer1", "email": "v@example.org", "roles": ["viewer"],
                                               "initial_password": "initial password 1"})
    assert created.status_code == 201, created.text
    other = Browser(TestClient(admin.app, base_url=ORIGIN))
    first = other.sign_in("viewer1", "initial password 1")
    other.client.put(f"{API}/me/password", headers={"Origin": ORIGIN, "X-CSRF-Token": first.json()["csrf_token"]},
                     json={"current_password": "initial password 1", "new_password": PASSWORD})
    assert other.sign_in("viewer1", PASSWORD).status_code == 200
    return other


def body(**change) -> dict:
    return {"ntfy": {"enabled": False, "thumbnails": False}, "browser": {"toast": True, "thumbnails": False},
            "camera_ids": [], "labels": [], "zones": [],
            "quiet_hours": {"enabled": False, "start": "22:00", "end": "07:00", "timezone": "UTC"}, **change}


def put(browser, document):
    return browser.request("PUT", f"{API}/me/notifications", json=document)


def test_a_user_without_a_row_reads_the_defaults(admin):
    got = admin.get(f"{API}/me/notifications")
    assert got.status_code == 200, got.text
    doc = got.json()
    assert doc["categories"] == DEFAULT_CATEGORIES
    assert doc["categories"]["capture_activity"] is False
    assert doc["browser"] == {"toast": True, "thumbnails": False, "status": {
        "last_delivery_utc": None, "last_failure_utc": None, "last_failure_code": None}}
    assert doc["ntfy"]["enabled"] is False and doc["ntfy"]["topic_set"] is False and doc["ntfy"]["server"] is None
    assert "system_notification" not in doc["browser"]


def test_a_write_round_trips_and_a_partial_category_set_keeps_the_rest(admin):
    first = put(admin, body(categories={"capture_activity": True, "node_health": False},
                            quiet_hours={"enabled": True, "start": "23:30", "end": "06:00",
                                         "timezone": "America/Sao_Paulo"}))
    assert first.status_code == 200, first.text
    assert first.json()["categories"] == {**DEFAULT_CATEGORIES, "capture_activity": True, "node_health": False}
    assert first.json()["quiet_hours"]["timezone"] == "America/Sao_Paulo"

    second = put(admin, body(categories={"camera_offline": False}))
    assert second.json()["categories"] == {**DEFAULT_CATEGORIES, "capture_activity": True, "node_health": False,
                                           "camera_offline": False}
    third = put(admin, body(browser={"toast": False, "thumbnails": False}))
    assert third.json()["categories"]["camera_offline"] is False, "a write without categories keeps them"
    assert third.json()["browser"]["toast"] is False
    assert admin.get(f"{API}/me/notifications").json() == third.json()


def test_one_users_settings_do_not_touch_anothers(admin, viewer):
    assert put(viewer, body(categories={"camera_offline": False})).status_code == 200
    assert admin.get(f"{API}/me/notifications").json()["categories"]["camera_offline"] is True
    assert viewer.get(f"{API}/me/notifications").json()["categories"]["camera_offline"] is False


@pytest.mark.parametrize("change, code", [
    ({"ntfy": {"enabled": True, "thumbnails": False}}, "channel_unavailable"),
    ({"quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00", "timezone": "Mars/Olympus"}},
     "invalid_settings"),
])
def test_refusals_change_nothing(admin, change, code):
    refused = put(admin, body(categories={"camera_offline": False}, **change))
    assert refused.status_code == 422 and refused.json()["code"] == code
    assert admin.get(f"{API}/me/notifications").json()["categories"]["camera_offline"] is True


def test_a_camera_the_user_cannot_see_is_refused_like_a_missing_one(admin, viewer):
    refused = put(viewer, body(camera_ids=["cam01"]))
    assert refused.status_code == 422 and refused.json()["code"] == "unknown_camera"
    missing = put(viewer, body(camera_ids=["nope"]))
    assert missing.json()["code"] == "unknown_camera"


@pytest.mark.parametrize("change", [
    {"categories": {"camera_offline": "yes"}},
    {"categories": {"motion": True}},
    {"browser": {"toast": True, "thumbnails": False, "system_notification": True}},
    {"quiet_hours": {"enabled": True, "start": "25:00", "end": "07:00", "timezone": "UTC"}},
    {"camera_ids": ["Bad Id"]},
])
def test_malformed_writes_are_rejected(admin, change):
    assert put(admin, body(**change)).status_code in (400, 422)


def test_a_document_from_before_a_category_existed_reads_with_its_default(admin):
    me = admin.get(f"{API}/me").json()["id"]
    path = admin.config.data_dir / "hub.sqlite3"
    old = body(categories={"camera_offline": False})
    old["categories"]["retired_category"] = True
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("INSERT INTO user_notify(user_id, value, updated_utc) VALUES (?,?,?)",
                    (me, json.dumps(old), "2026-12-01T00:00:00Z"))
        raw.commit()
    doc = admin.get(f"{API}/me/notifications").json()
    assert doc["categories"] == {**DEFAULT_CATEGORIES, "camera_offline": False}


def test_signed_out_is_refused(admin):
    fresh = TestClient(admin.app, base_url=ORIGIN)
    assert fresh.get(f"{API}/me/notifications").status_code == 401


def test_the_migration_adds_the_table_to_a_version_8_database(tmp_path):
    path = tmp_path / "hub.sqlite3"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db_module.SCHEMA + "".join(db_module.MIGRATIONS[n] for n in range(2, 9)))
        raw.execute("PRAGMA user_version = 8")
        raw.commit()
    with db_module.Database(path).connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION
        assert conn.execute("SELECT count(*) FROM user_notify").fetchone()[0] == 0
