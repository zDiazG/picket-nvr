"""Manual capture from the browser (ADR-0033): the live grant, the relay to the storage node, the
deadline the Hub computes, the node's codes, the audit trail and the clip listing. The node is the stub
of tests/harness/stub_storage.py over real mutual TLS; what it received is asserted."""

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from picket_hub.capture import node_failure
from picket_hub.storage_client import StorageRefused, StorageStatus, StorageUnavailable
from tests.conftest import Browser, make_config, running

API = "/api/v1"
REQUEST = str(uuid.uuid4())
USER_PASSWORD = "viewer password 1"
SESSION = {
    "session_id": "5f1d2c3b-4a59-4e7f-8a6b-1c2d3e4f5a6b", "camera_id": "cam01", "request_id": REQUEST,
    "state": "recording", "started_at": "2026-11-20T12:00:00.000Z", "deadline": "2026-11-20T12:10:00.000Z",
    "part_seconds": 900, "requested_profile": "main", "actual_profile": "main", "fallback_reason": None,
    "stop_reason": None, "parts": [],
}
NOT_ACTIVE = (404, {"code": "capture_not_active", "message": "no session", "request_id": "x"})
CAMERA = {"cameras": [{"id": "cam01", "name": "Front door", "profile": "main", "vendor": "generic",
                       "managed": False, "credential_set": True,
                       "capabilities": {"ptz": False, "zoom": False, "presets": False}}]}


class Other(Browser):
    """A second signed-in user with a cookie jar of its own."""

    def __init__(self, client) -> None:
        super().__init__(client)
        self.jar = httpx.Cookies()

    def request(self, *args, **kwargs):
        saved, self.client.cookies = self.client.cookies, self.jar
        try:
            return super().request(*args, **kwargs)
        finally:
            self.jar, self.client.cookies = self.client.cookies, saved


def user(hub, name: str, actions: tuple[str, ...]) -> Browser:
    state = hub.app.state.hub
    state.accounts.create_user(name, USER_PASSWORD, "viewer")
    if actions:
        state.accounts.grant(name, "cam01", actions)
    browser = Other(hub.client)
    assert browser.sign_in(name, USER_PASSWORD).status_code == 200
    return browser


def capture_writes(storage) -> list[dict]:
    return [w for w in storage.writes if w["path"].startswith("/v1/capture/")]


def audit_entries(hub, action: str) -> list[dict]:
    return [e for e in hub.get(f"{API}/audit?limit=200").json()["entries"] if e["action"] == action]


@pytest.fixture
def capture(hub, storage):
    storage.get_answers["/v1/cameras"] = (200, CAMERA)
    storage.get_answers["/v1/capture/cam01"] = NOT_ACTIVE
    storage.answers[("POST", "/v1/capture/cam01")] = (201, SESSION)
    storage.answers[("DELETE", "/v1/capture/cam01")] = (200, dict(SESSION, state="completed", stop_reason="user"))
    return hub


class TestAccess:
    def test_a_camera_the_caller_cannot_see_is_404_and_the_node_hears_nothing(self, capture, storage):
        stranger = user(capture, "stranger", ())
        assert stranger.post(f"{API}/cameras/cam01/capture",
                             json={"request_id": REQUEST, "duration_seconds": 60}).status_code == 404
        assert stranger.get(f"{API}/cameras/cam01/capture").status_code == 404
        assert stranger.get(f"{API}/cameras/cam01/clips").status_code == 404
        assert capture_writes(storage) == []

    def test_a_visible_camera_without_the_live_grant_is_403_capture_grant_required(self, capture, storage):
        archive_only = user(capture, "archive", ("view_archive",))
        response = archive_only.post(f"{API}/cameras/cam01/capture",
                                     json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.status_code == 403
        assert response.json()["code"] == "capture_grant_required"
        assert capture_writes(storage) == []

    def test_the_live_grant_may_start_look_and_stop(self, capture, storage):
        viewer = user(capture, "viewer1", ("view_live",))
        assert viewer.post(f"{API}/cameras/cam01/capture",
                           json={"request_id": REQUEST, "duration_seconds": 60}).status_code == 201
        assert viewer.get(f"{API}/cameras/cam01/capture").status_code == 404
        assert viewer.delete(f"{API}/cameras/cam01/capture").status_code == 200


class TestStart:
    def test_the_start_is_relayed_with_the_deadline_the_hub_computed_and_the_default_part_length(self, capture, storage):
        before = datetime.now(timezone.utc)
        response = capture.post(f"{API}/cameras/cam01/capture",
                                json={"request_id": REQUEST, "duration_seconds": 600})
        assert response.status_code == 201
        assert response.json()["session_id"] == SESSION["session_id"]
        sent = capture_writes(storage)[-1]["body"]
        assert sent["request_id"] == REQUEST and sent["part_seconds"] == 900
        assert sent["requested_profile"] == "main"
        deadline = datetime.fromisoformat(sent["deadline"].replace("Z", "+00:00"))
        assert 595 <= (deadline - before).total_seconds() <= 605

    def test_a_request_without_a_length_uses_the_instance_defaults(self, capture, storage):
        stored = capture.request("PUT", f"{API}/settings/appearance", json={
            "default_theme": "graphite", "default_scale": 100, "accent": None, "locked": False, "palettes": [],
            "capture": {"default_part_seconds": 600, "default_duration_seconds": 120}})
        assert stored.status_code == 200, stored.text
        before = datetime.now(timezone.utc)
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST})
        assert response.status_code == 201, response.text
        sent = capture_writes(storage)[-1]["body"]
        assert sent["part_seconds"] == 600
        deadline = datetime.fromisoformat(sent["deadline"].replace("Z", "+00:00"))
        assert 115 <= (deadline - before).total_seconds() <= 125

    def test_an_explicit_length_wins_over_the_instance_default(self, capture, storage):
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.status_code == 201
        sent = capture_writes(storage)[-1]["body"]
        before = datetime.now(timezone.utc)
        deadline = datetime.fromisoformat(sent["deadline"].replace("Z", "+00:00"))
        assert (deadline - before).total_seconds() <= 61 and sent["part_seconds"] == 900

    def test_an_active_session_is_returned_with_200_and_nothing_is_sent(self, capture, storage):
        storage.get_answers["/v1/capture/cam01"] = (200, SESSION)
        response = capture.post(f"{API}/cameras/cam01/capture",
                                json={"request_id": str(uuid.uuid4()), "duration_seconds": 60})
        assert response.status_code == 200 and response.json()["session_id"] == SESSION["session_id"]
        assert [w for w in capture_writes(storage) if w["method"] == "POST"] == []

    def test_a_repeated_request_id_answers_200_with_the_same_session(self, capture, storage):
        """The node answers 200 to a request_id it already started, and the Hub passes that status on."""
        storage.answers[("POST", "/v1/capture/cam01")] = (200, SESSION)
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.status_code == 200 and response.json()["session_id"] == SESSION["session_id"]
        assert len([w for w in capture_writes(storage) if w["method"] == "POST"]) == 1

    @pytest.mark.parametrize("seconds", [4, 28801, 0])
    def test_a_duration_outside_five_seconds_to_eight_hours_is_refused_before_the_node(self, capture, storage, seconds):
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": seconds})
        assert response.status_code == 400
        assert response.json()["code"] == "capture_duration_out_of_range"
        assert capture_writes(storage) == []

    def test_a_malformed_request_id_is_refused_before_the_node(self, capture, storage):
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": "nope", "duration_seconds": 60})
        assert response.status_code in (400, 422)
        assert capture_writes(storage) == []

    def test_the_node_refusal_passes_through_and_no_session_is_reported(self, capture, storage):
        storage.answers[("POST", "/v1/capture/cam01")] = (503, {"code": "capture_source_unavailable",
                                                                "message": "main is down", "request_id": "x"})
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.status_code == 503 and response.json()["code"] == "capture_source_unavailable"

    @pytest.mark.parametrize("status, code", [(409, "node_conflict"), (500, "node_error"), (502, "node_error")])
    def test_a_node_error_status_is_not_reported_as_unreachable(self, capture, storage, status, code):
        storage.answers[("POST", "/v1/capture/cam01")] = (status, {"code": "internal", "message": "boom",
                                                                   "request_id": "x"})
        response = capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.json()["code"] == code and response.json()["code"] != "node_unreachable"
        assert response.status_code == (409 if status == 409 else 502)
        assert audit_entries(capture, "capture.start")[0]["outcome"] == "failure"

    def test_a_refused_connection_is_node_unreachable_and_says_nothing_was_sent(self, tmp_path, pki):
        config = make_config(tmp_path, pki, "https://127.0.0.1:9")   # nothing listens on the discard port
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            response = browser.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        assert response.status_code == 503 and response.json()["code"] == "node_unreachable"
        assert "nothing was sent" in response.json()["message"]

    def test_start_is_audited_with_its_outcome(self, capture, storage):
        capture.post(f"{API}/cameras/cam01/capture", json={"request_id": REQUEST, "duration_seconds": 60})
        entries = audit_entries(capture, "capture.start")
        assert entries and entries[0]["outcome"] == "success"


class TestStopAndClips:
    def test_stop_is_relayed_and_audited(self, capture, storage):
        response = capture.delete(f"{API}/cameras/cam01/capture")
        assert response.status_code == 200 and response.json()["state"] == "completed"
        assert audit_entries(capture, "capture.stop")[0]["outcome"] == "success"

    def test_stop_without_a_session_is_capture_not_active(self, capture, storage):
        storage.answers[("DELETE", "/v1/capture/cam01")] = NOT_ACTIVE
        response = capture.delete(f"{API}/cameras/cam01/capture")
        assert response.status_code == 404 and response.json()["code"] == "capture_not_active"

    def test_clips_are_asked_of_the_node_with_its_filters_and_cursor(self, capture, storage):
        storage.get_answers["/v1/clips"] = (200, {"clips": [], "next_cursor": None})
        response = capture.get(f"{API}/cameras/cam01/clips?category=manual&limit=10&cursor=2026-11-20T12:00:00.000Z%7Cabc&from=2026-11-20T11:00:00Z")
        assert response.status_code == 200
        query = [r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]
        assert query["camera"] == "cam01" and query["category"] == "manual" and query["limit"] == "10"
        assert query["from"] == "2026-11-20T11:00:00Z" and query["cursor"].startswith("2026-11-20T12:00:00.000Z")

    def test_an_unreadable_clip_answer_is_502_node_error(self, capture, storage):
        storage.get_answers["/v1/clips"] = (200, {"unexpected": True})
        response = capture.get(f"{API}/cameras/cam01/clips")
        assert response.status_code == 502 and response.json()["code"] == "node_error"


def clip(clip_id: str, ended_ago: timedelta, length: timedelta = timedelta(minutes=2)) -> dict:
    end = datetime.now(timezone.utc) - ended_ago
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"  # noqa: E731
    return {"clip_id": clip_id, "camera_id": "cam01", "category": "manual", "start": stamp(end - length),
            "end": stamp(end), "state": "published", "requested_profile": "main", "actual_profile": "main",
            "fallback_reason": None, "sha256": "0" * 64, "capture_session_id": None, "part_index": None}


class TestClipAccess:
    """The live grant sees and plays the clips of the last 24 hours; the archive grant, all of them."""

    @pytest.fixture
    def clips(self, capture, storage, tmp_path):
        recent, old = str(uuid.uuid4()), str(uuid.uuid4())
        for clip_id, body in ((recent, b"recent clip bytes"), (old, b"old clip bytes")):
            path = tmp_path / f"{clip_id}.mp4"
            path.write_bytes(body)
            storage.files[clip_id] = path
        storage.get_answers["/v1/clips"] = (200, {"clips": [clip(old, timedelta(days=3)), clip(recent, timedelta(hours=1))],
                                                  "next_cursor": None})
        return {"recent": recent, "old": old}

    def test_a_listed_clip_plays_for_an_admin_and_an_unlisted_one_does_not(self, capture, clips):
        assert capture.get(f"{API}/media/{clips['recent']}").status_code == 404, "the hub has not listed it yet"
        assert capture.get(f"{API}/cameras/cam01/clips").status_code == 200
        played = capture.get(f"{API}/media/{clips['old']}")
        assert played.status_code == 200 and played.content == b"old clip bytes"
        assert capture.get(f"{API}/media/{clips['recent']}").content == b"recent clip bytes"

    def test_the_archive_grant_lists_and_plays_every_clip(self, capture, storage, clips):
        viewer = user(capture, "archivist", ("view_live", "view_archive"))
        assert viewer.get(f"{API}/cameras/cam01/clips").status_code == 200
        query = [r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]
        assert "from" not in query
        assert viewer.get(f"{API}/media/{clips['old']}").status_code == 200
        assert viewer.get(f"{API}/media/{clips['recent']}").status_code == 200

    def test_the_archive_grant_alone_lists_and_plays_every_clip(self, capture, storage, clips):
        viewer = user(capture, "archive-only", ("view_archive",))
        assert viewer.get(f"{API}/cameras/cam01/clips").status_code == 200
        query = [r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]
        assert "from" not in query
        assert viewer.get(f"{API}/media/{clips['old']}").status_code == 200

    def test_the_live_grant_is_limited_to_the_last_day(self, capture, storage, clips):
        viewer = user(capture, "watcher", ("view_live",))
        assert viewer.get(f"{API}/cameras/cam01/clips").status_code == 200
        floor = datetime.fromisoformat([r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]["from"]
                                       .replace("Z", "+00:00"))
        assert abs((datetime.now(timezone.utc) - floor) - timedelta(hours=24)) < timedelta(minutes=1)
        assert viewer.get(f"{API}/media/{clips['recent']}").status_code == 200
        assert viewer.get(f"{API}/media/{clips['old']}").status_code == 404, "older than a day needs the archive grant"

    def test_a_window_inside_the_last_day_is_kept_and_one_before_it_is_cut(self, capture, storage, clips):
        viewer = user(capture, "watcher2", ("view_live",))
        inside = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        viewer.get(f"{API}/cameras/cam01/clips?from={inside}")
        assert [r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]["from"] == inside
        viewer.get(f"{API}/cameras/cam01/clips?from=2026-01-01T00:00:00Z")
        assert [r for r in storage.requests if r["path"] == "/v1/clips"][-1]["query"]["from"] != "2026-01-01T00:00:00Z"

    def test_a_user_without_a_grant_on_the_camera_cannot_play_its_clips(self, capture, clips):
        assert capture.get(f"{API}/cameras/cam01/clips").status_code == 200
        stranger = user(capture, "outsider", ())
        assert stranger.get(f"{API}/media/{clips['recent']}").status_code == 404

    def test_a_clip_without_a_readable_end_is_never_opened_to_the_live_grant(self, capture, storage, clips):
        odd = str(uuid.uuid4())
        storage.get_answers["/v1/clips"] = (200, {"clips": [dict(clip(odd, timedelta(hours=1)), end="soon")],
                                                  "next_cursor": None})
        viewer = user(capture, "watcher3", ("view_live",))
        assert viewer.get(f"{API}/cameras/cam01/clips").status_code == 200
        assert viewer.get(f"{API}/media/{odd}").status_code == 404


def test_a_database_from_before_clip_access_keeps_its_media_rows_with_no_live_window(tmp_path):
    import sqlite3
    from contextlib import closing

    from picket_hub import db as db_module

    path = tmp_path / "hub.sqlite3"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db_module.SCHEMA + "".join(db_module.MIGRATIONS[n] for n in range(2, 7)))
        raw.execute("INSERT INTO media_cameras(media_id, camera_id, seen) VALUES ('m1', 'cam01', 1)")
        raw.execute("PRAGMA user_version = 6")
        raw.commit()
    with db_module.Database(path).connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION
        row = conn.execute("SELECT camera_id, recent_until FROM media_cameras WHERE media_id='m1'").fetchone()
        assert tuple(row) == ("cam01", 0), "an old row is a segment: only the archive grant plays it"


class TestRecordedBy:
    """Each clip names who made it: the person who started a manual recording, Vision for a detection, the system for the rest."""

    def test_a_manual_clip_names_who_started_it_and_the_others_name_the_system_or_vision(self, capture, storage):
        recorder = user(capture, "recorder", ("view_live", "view_archive"))
        assert recorder.post(f"{API}/cameras/cam01/capture",
                             json={"request_id": REQUEST, "duration_seconds": 60}).status_code == 201
        manual = dict(clip(str(uuid.uuid4()), timedelta(hours=1)), category="manual",
                      capture_session_id=SESSION["session_id"], part_index=0)
        earlier = dict(clip(str(uuid.uuid4()), timedelta(hours=2)), category="manual",
                       capture_session_id="00000000-0000-4000-8000-000000000999", part_index=0)
        motion = dict(clip(str(uuid.uuid4()), timedelta(hours=3)), category="motion", capture_session_id=None)
        scheduled = dict(clip(str(uuid.uuid4()), timedelta(hours=4)), category="segment", capture_session_id=None)
        storage.get_answers["/v1/clips"] = (200, {"clips": [earlier, motion, scheduled, manual], "next_cursor": None})
        by_id = {c["clip_id"]: c["recorded_by"] for c in capture.get(f"{API}/cameras/cam01/clips").json()["clips"]}
        assert by_id[manual["clip_id"]] == {"kind": "user", "name": "recorder"}
        assert by_id[earlier["clip_id"]] == {"kind": "unknown", "name": None}, "a recording started before this was kept"
        assert by_id[motion["clip_id"]] == {"kind": "vision", "name": None}
        assert by_id[scheduled["clip_id"]] == {"kind": "system", "name": None}

    def test_a_user_who_is_removed_leaves_the_clip_unknown_not_broken(self, capture, storage):
        leaver = user(capture, "leaver", ("view_live", "view_archive"))
        assert leaver.post(f"{API}/cameras/cam01/capture",
                           json={"request_id": REQUEST, "duration_seconds": 60}).status_code == 201
        manual = dict(clip(str(uuid.uuid4()), timedelta(hours=1)), category="manual",
                      capture_session_id=SESSION["session_id"], part_index=0)
        storage.get_answers["/v1/clips"] = (200, {"clips": [manual], "next_cursor": None})
        capture.app.state.hub.accounts.delete_user(leaver.get(f"{API}/me").json()["id"])
        response = capture.get(f"{API}/cameras/cam01/clips")
        assert response.status_code == 200
        assert response.json()["clips"][0]["recorded_by"] == {"kind": "unknown", "name": None}


class FakeApiError(Exception):
    def __init__(self, status, code, message="", headers=None):
        super().__init__(code)
        self.status, self.code, self.message, self.headers = status, code, message, headers


@pytest.mark.parametrize("failure, status, code", [
    (StorageUnavailable("gone", reason="refused"), 503, "node_unreachable"),
    (StorageUnavailable("slow", reason="timed_out"), 504, "node_timeout"),
    (StorageUnavailable("cut off"), 502, "node_error"),
    (StorageRefused("another node"), 503, "node_untrusted"),
    (StorageStatus(500, "internal", "boom"), 502, "node_error"),
    (StorageStatus(409, "busy", "taken"), 409, "node_conflict"),
    (StorageStatus(418, "teapot", "?"), 502, "node_error"),
])
def test_each_node_failure_has_its_own_code(failure, status, code):
    error = node_failure(failure, FakeApiError)
    assert (error.status, error.code) == (status, code)
    if code == "node_unreachable":
        assert isinstance(failure, StorageUnavailable) and failure.reason == "refused"
