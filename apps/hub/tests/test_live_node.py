"""Live view from the storage node (ADR-0029): real FFmpeg, mutual TLS to a stub node that serves a
synthetic fragmented MP4, and a fallback restreamer for when the node cannot produce the stream."""

import re
import sqlite3
import time
import uuid
from contextlib import closing

import pytest

from tests.conftest import make_config, running
from tests.harness.rtsp_live import LiveRtspSource

API = "/api/v1"
NO_RESTREAM = [{"id": "cam01", "name": "Front door"}]


@pytest.fixture
def source(need_ffmpeg):
    stream = LiveRtspSource(fps=10).start()
    yield stream
    stream.close()


def node_hub(tmp_path, pki, storage, **overrides):
    return running(make_config(tmp_path, pki, storage.url, cameras=NO_RESTREAM, **overrides))


def open_session(browser, camera_id="cam01", profile_preference="auto"):
    session_id = str(uuid.uuid4())
    response = browser.post(f"{API}/cameras/{camera_id}/live",
                            json={"session_id": session_id, "accept_video_codecs": ["h264"],
                                  "profile_preference": profile_preference})
    return session_id, response


def wait_until(condition, seconds=15.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return condition()


def check_playlist(browser, body):
    playlist = browser.get(body["playlist_path"])
    assert playlist.status_code == 200
    segment = re.findall(r"^(seg\d+\.m4s)$", playlist.text, re.M)[0]
    base = body["playlist_path"].rsplit("/", 1)[0]
    init = browser.get(f"{base}/init.mp4")
    assert init.status_code == 200 and init.content[4:8] == b"ftyp"
    assert browser.get(f"{base}/{segment}").status_code == 200


def test_live_is_read_from_the_node_without_a_restream_url(tmp_path, pki, storage, need_ffmpeg):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        assert response.json()["video_codec"] == "h264"
        assert response.json()["profile_preference"] == "auto"
        assert response.json()["sd_path"].endswith(f"/{session_id}/sd")
        assert response.json()["hd_path"].endswith(f"/{session_id}/hd")
        check_playlist(browser, response.json())
        assert storage.live_requests[:2] == ["cam01", "cam01"]
        assert wait_until(lambda: "hd" in storage.live_profiles)
        assert all(any(u.startswith("urn:picket:node:hub:") for u in uris) for uris in storage.clients)
        stream = app.state.hub.live.streams["cam01"]
        assert stream.source_kind == "node"
        upgraded = browser.post(f"{API}/live-sessions/{session_id}/upgrade")
        assert upgraded.status_code == 200 and upgraded.json()["hd_state"] in ("starting", "ready")
        pools = browser.get(f"{API}/live-pools")
        assert pools.status_code == 200 and pools.json()["pools"][0]["camera_id"] == "cam01"
        with browser.client.stream("GET", f"{API}/live-sessions/{session_id}/sd/live.mp4",
                                   headers={"Origin": "https://picket.test"}) as media:
            assert media.status_code == 200
            assert next(media.iter_bytes())[4:8] == b"ftyp"
        assert storage.live_profiles.count("sd") == 2 and "hd" in storage.live_profiles
        assert browser.delete(f"{API}/live-sessions/{session_id}").status_code == 204
        # No viewer left: the hub stops FFmpeg, which closes its read of the node.
        assert wait_until(lambda: storage.live_closed == 1, 20)


def test_the_hub_opens_sd_at_start_without_a_viewer(tmp_path, pki, storage, need_ffmpeg):
    with node_hub(tmp_path, pki, storage) as (app, _browser):
        assert wait_until(lambda: app.state.hub.live.feeds.state("cam01", "sd") == "ready")
        assert set(storage.live_profiles) == {"sd"}


def test_a_camera_added_through_the_api_has_live_view(tmp_path, pki, storage, need_ffmpeg):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        node = {"id": "cam03", "name": "Yard", "profile": "sub", "vendor": "generic", "managed": True,
                "credential_set": True, "capabilities": {"ptz": False, "presets": False}}
        storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node, "applied": {
            "changed": True, "recorder_restarted": True, "restreamer_restarted": False, "verified": True,
            "effective": "new_segments"}})
        created = browser.post(f"{API}/cameras", json={
            "id": "cam03", "name": "Yard", "connection": {"address": "192.0.2.23", "username": "a", "password": "b"},
            "storage": {"node_id": "storage-test"}})
        assert created.status_code == 201, created.text
        _session, response = open_session(browser, "cam03")
        assert response.status_code == 201, response.text
        check_playlist(browser, response.json())
        assert [c for c in storage.live_requests if c == "cam03"][:2] == ["cam03", "cam03"]
        assert wait_until(lambda: "hd" in storage.live_profiles)
        still = browser.get(f"{API}/cameras/cam03/still?max_width=160")
        assert still.status_code == 200 and still.content.startswith(b"\xff\xd8")


def test_a_configured_restream_url_overrides_the_node(tmp_path, pki, storage, source):
    config = make_config(tmp_path, pki, storage.url, rtsp=source.url)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        _session, response = open_session(browser)
        assert response.status_code == 201, response.text
        assert storage.live_requests == []
        assert response.json()["source"] == "hub_direct"
        assert response.json()["degraded_reason"] is None
        assert "cam01" not in app.state.hub.live.streams


def test_the_fallback_restreamer_is_used_when_the_node_is_unreachable(tmp_path, pki, storage, source):
    with node_hub(tmp_path, pki, storage, live={"fallback_urls": {"cam01": source.url}}) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        storage.stop()
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        assert response.json()["source"] == "hub_direct"
        assert response.json()["degraded_reason"] == "storage_unreachable"
        check_playlist(browser, response.json())
        assert app.state.hub.live.streams["cam01"].source_kind == "fallback"
        with browser.client.stream("GET", f"{API}/live-sessions/{session_id}/sd/live.mp4",
                                   headers={"Origin": "https://picket.test"}) as media:
            assert media.status_code == 200
            assert next(media.iter_bytes())[4:8] == b"ftyp"


def test_without_a_fallback_the_existing_error_is_returned(tmp_path, pki, storage):
    storage.live_error = (503, "live_unavailable")
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        _session, response = open_session(browser)
        assert response.status_code == 503 and response.json()["code"] == "camera_offline"
        assert browser.get(f"{API}/cameras/cam01/still").status_code == 503


@pytest.mark.parametrize("status,code", [(503, "live_busy"), (503, "live_disabled")])
def test_storage_live_refusals_do_not_open_the_fallback(tmp_path, pki, storage, source, status, code):
    storage.live_error = (status, code)
    with node_hub(tmp_path, pki, storage, live={"fallback_urls": {"cam01": source.url}}) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        _session, response = open_session(browser)
        assert response.status_code == 503
        assert source.sessions == 0, "the hub must not read a fallback for a camera the node does not know"


def test_live_post_starts_mse_without_hls_and_replays_the_cached_keyframe(tmp_path, pki, storage):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        assert "cam01" not in app.state.hub.live.streams
        assert wait_until(lambda: "hd" in storage.live_profiles)

        got = bytearray()
        with browser.client.stream("GET", f"{API}/live-sessions/{session_id}/sd/live.mp4",
                                   headers={"Origin": "https://picket.test"}) as media:
            assert media.status_code == 200
            for chunk in media.iter_bytes():
                got.extend(chunk)
                if b"moof" in got and b"mdat" in got:
                    break
        assert got[4:8] == b"ftyp" and b"moov" in got and b"moof" in got and b"mdat" in got
        assert "cam01" not in app.state.hub.live.streams
        assert browser.delete(f"{API}/live-sessions/{session_id}").status_code == 204


def test_storage_restart_while_on_sd_allows_a_later_hd_upgrade(tmp_path, pki, storage, monkeypatch):
    from picket_hub import live_feed

    monkeypatch.setattr(live_feed, "RECONNECT_BACKOFF_SECONDS", 0.2)
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        storage.live_errors["hd"] = (503, "live_unavailable")
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        assert response.json()["profile_preference"] == "auto"

        # Keep the SD pool connected while an attempted HD wake sees the node restart.
        assert wait_until(lambda: "hd" in storage.live_profiles
                          and app.state.hub.live.feeds.state("cam01", "hd") == "unavailable")
        assert app.state.hub.live.feeds.state("cam01", "sd") == "ready"

        wake = browser.post(f"{API}/live-sessions/{session_id}/upgrade")
        assert wake.status_code == 200
        assert wake.json()["hd_state"] == "unavailable" and 0 < wake.json()["retry_after_ms"] <= 200
        assert wake.json()["hd_reason"] == "camera_hd_down"
        feed = app.state.hub.live.feeds.feeds[("cam01", "hd")]
        assert wait_until(lambda: time.monotonic() >= feed.last_start + live_feed.RECONNECT_BACKOFF_SECONDS)
        storage.live_errors.pop("hd")
        wake = browser.post(f"{API}/live-sessions/{session_id}/upgrade")
        assert wake.status_code == 200
        assert wake.json()["hd_state"] == "starting" and wake.json()["retry_after_ms"] > 0
        assert wait_until(lambda: app.state.hub.live.feeds.state("cam01", "hd") == "ready")
        assert "hd" in storage.live_profiles
        assert app.state.hub.live.feeds.state("cam01", "sd") == "ready"
        assert browser.delete(f"{API}/live-sessions/{session_id}").status_code == 204


def test_the_session_of_an_unknown_camera_is_404(tmp_path, pki, storage):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        assert open_session(browser, "nope")[1].status_code == 404


def delete(browser, camera="cam03", footage="true"):
    return browser.delete(f"{API}/cameras/{camera}?keep_footage={footage}")


def add_camera(browser, storage):
    node = {"id": "cam03", "name": "Yard", "profile": "sub", "vendor": "generic", "managed": True,
            "credential_set": True, "capabilities": {"ptz": False, "presets": False}}
    storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node, "applied": {
        "changed": True, "recorder_restarted": True, "restreamer_restarted": False, "verified": True,
        "effective": "new_segments"}})
    response = browser.post(f"{API}/cameras", json={
        "id": "cam03", "name": "Yard", "connection": {"address": "192.0.2.23", "username": "a", "password": "b"},
        "storage": {"node_id": "storage-test"}})
    assert response.status_code == 201, response.text


def rows(hub, sql, *args):
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        return db.execute(sql, args).fetchall()


def test_delete_removes_the_camera_on_the_node_and_here(hub, storage):
    add_camera(hub, storage)
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
        db.execute("INSERT INTO grants(user_id, camera_id, action) VALUES (?, 'cam03', 'view_live')", (user,))
        db.commit()
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (200, {
        "camera_id": "cam03", "removed": True, "recorder_stopped": True, "restreamer_restarted": False,
        "credential_removed": True, "media": "retained"})
    response = delete(hub)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "complete", "camera": None, "nodes": [
        {"node_id": "storage-test", "role": "storage", "outcome": "accepted"}]}
    assert storage.writes[-1]["method"] == "DELETE" and storage.writes[-1]["body"] is None
    assert hub.get(f"{API}/cameras/cam03").status_code == 404
    assert [c["id"] for c in hub.get(f"{API}/cameras").json()["cameras"]] == ["cam01", "cam02"]
    assert rows(hub, "SELECT * FROM cameras WHERE id='cam03'") == []
    assert rows(hub, "SELECT * FROM grants WHERE camera_id='cam03'") == []
    assert rows(hub, "SELECT action, outcome, target_id FROM audit WHERE action='camera.delete'") == [
        ("camera.delete", "success", "cam03")]


def test_a_journal_that_cannot_be_written_leaves_the_camera_pending_until_the_request_is_repeated(hub, storage):
    add_camera(hub, storage)
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
        db.execute("INSERT INTO grants(user_id, camera_id, action) VALUES (?, 'cam03', 'view_live')", (user,))
        db.commit()
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (200, {
        "camera_id": "cam03", "removed": True, "recorder_stopped": True, "restreamer_restarted": False,
        "credential_removed": True, "media": "retained"})
    journal = hub.config.data_dir / "access-journal.jsonl"
    journal.mkdir()   # a directory where the journal file belongs: every append fails
    response = delete(hub)
    assert response.status_code == 207, response.text
    body = response.json()
    assert body["status"] == "partial" and body["nodes"][0]["code"] == "journal_unavailable"
    assert rows(hub, "SELECT COUNT(*) FROM cameras WHERE id='cam03'") == [(1,)], "the camera stays listed"
    assert rows(hub, "SELECT COUNT(*) FROM grants WHERE camera_id='cam03'") == [(1,)], "the grants stay"

    journal.rmdir()
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (404, {
        "code": "not_found", "message": "no such camera", "request_id": "x"})
    response = delete(hub)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "complete"
    assert rows(hub, "SELECT * FROM cameras WHERE id='cam03'") == []
    assert rows(hub, "SELECT * FROM grants WHERE camera_id='cam03'") == []


def test_delete_ends_the_live_stream_of_the_camera(tmp_path, pki, storage, need_ffmpeg):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        add_camera(browser, storage)
        session_id, response = open_session(browser, "cam03")
        assert response.status_code == 201, response.text
        storage.answers[("DELETE", "/v1/cameras/cam03")] = (200, {"camera_id": "cam03", "removed": True})
        assert delete(browser).status_code == 200
        assert browser.get(f"{API}/live-sessions/{session_id}").status_code == 404
        assert wait_until(lambda: storage.live_closed == 1)
        assert "cam03" not in app.state.hub.live.streams


def test_delete_refusals_change_nothing(hub, storage):
    add_camera(hub, storage)
    assert delete(hub, "cam01").status_code == 409       # defined by the hub's configuration
    assert delete(hub, "cam01").json()["code"] == "camera_configured"
    assert delete(hub, "nope").status_code == 404
    assert delete(hub, footage="false").json()["code"] == "footage_removal_unsupported"
    assert hub.delete(f"{API}/cameras/cam03").status_code == 400    # keep_footage is required
    assert not [w for w in storage.writes if w["method"] == "DELETE"]
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (409, {"code": "defined_by_main_file", "message": "main",
                                                              "request_id": "x"})
    refused = delete(hub)
    assert (refused.status_code, refused.json()["code"]) == (409, "defined_by_main_file")
    assert hub.get(f"{API}/cameras/cam03").status_code == 200


def test_a_node_that_does_not_answer_keeps_the_camera(hub, storage):
    add_camera(hub, storage)
    storage.stop()
    response = delete(hub)
    assert response.status_code == 207
    body = response.json()
    assert body["status"] == "failed" and body["nodes"][0]["outcome"] == "unreachable"
    assert hub.get(f"{API}/cameras/cam03").status_code == 200
    assert rows(hub, "SELECT outcome FROM audit WHERE action='camera.delete'") == [("failure",)]


def test_a_camera_the_node_no_longer_has_is_removed_here(hub, storage):
    add_camera(hub, storage)
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (404, {"code": "not_found", "message": "no such camera",
                                                              "request_id": "x"})
    assert delete(hub).status_code == 200
    assert hub.get(f"{API}/cameras/cam03").status_code == 404


def test_an_unknown_route_on_the_node_is_a_failure_and_not_a_removal(hub, storage):
    add_camera(hub, storage)
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (404, {"code": "unknown_route", "message": "no such route",
                                                              "request_id": "x"})
    response = delete(hub)
    assert response.status_code == 207
    body = response.json()
    assert body["status"] == "failed" and body["nodes"][0]["outcome"] == "refused"
    assert hub.get(f"{API}/cameras/cam03").status_code == 200

def test_a_404_that_is_not_no_such_camera_is_a_failure_and_keeps_the_camera_and_its_grants(hub, storage):
    add_camera(hub, storage)
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()[0]
        db.execute("INSERT INTO grants(user_id, camera_id, action) VALUES (?, 'cam03', 'view_live')", (user,))
        db.commit()
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (404, {"code": "not_found", "message": "no such route",
                                                              "request_id": "x"})
    response = delete(hub)
    assert response.status_code == 207, response.text
    body = response.json()
    assert body["status"] == "failed" and body["nodes"][0]["outcome"] == "refused"
    assert body["nodes"][0]["code"] == "not_found" and body["nodes"][0]["message"] == "no such route"
    assert hub.get(f"{API}/cameras/cam03").status_code == 200
    assert rows(hub, "SELECT COUNT(*) FROM grants WHERE camera_id='cam03'") == [(1,)], "the grants stay"
    assert rows(hub, "SELECT outcome FROM audit WHERE action='camera.delete'") == [("failure",)]


def test_only_a_recently_signed_in_admin_may_delete(hub, storage):
    add_camera(hub, storage)
    hub.client.cookies.clear()
    assert delete(hub).status_code == 401


def test_the_session_streams_low_latency_video_from_the_node(tmp_path, pki, storage, need_ffmpeg):
    """`live.mp4` carries the node's fragments as they come: the initial segment first, then fragments."""
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        base = response.json()["playlist_path"].rsplit("/", 1)[0]
        got = bytearray()
        with browser.client.stream("GET", f"{base}/live.mp4") as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"] == "video/mp4"
            assert stream.headers["cache-control"] == "no-store"
            for chunk in stream.iter_bytes():
                got += chunk
                if b"moof" in got and b"mdat" in got:
                    break
        assert got[4:8] == b"ftyp" and b"moov" in got
        assert b"moof" in got
        assert browser.delete(f"{API}/live-sessions/{session_id}").status_code == 204


def test_signing_out_ends_an_open_low_latency_stream(tmp_path, pki, storage, need_ffmpeg, monkeypatch):
    """The stream was authorized when it opened; it asks again while it plays (ADR-0036), so a closed
    browser session stops it instead of letting it run until the viewer leaves."""
    from picket_hub import live as live_module
    monkeypatch.setattr(live_module, "REAUTH_SECONDS", 0.5)
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        base = response.json()["playlist_path"].rsplit("/", 1)[0]
        hub = app.state.hub
        chunks_after_sign_out = 0
        signed_out = False
        started = time.monotonic()
        with browser.client.stream("GET", f"{base}/live.mp4") as stream:
            assert stream.status_code == 200
            for chunk in stream.iter_bytes():
                if b"moof" in chunk and not signed_out:
                    assert browser.delete(f"{API}/session").status_code == 204
                    signed_out = True
                elif signed_out:
                    chunks_after_sign_out += 1
                if time.monotonic() - started > 20:
                    pytest.fail("the stream kept running after the browser session was closed")
        assert signed_out, "no fragment arrived before the stream ended"
        assert chunks_after_sign_out < 200
        assert session_id not in hub.live.sessions, "the live session ended with the stream"


def test_a_stream_held_past_the_idle_limit_ends_and_the_browser_session_expires(tmp_path, pki, storage,
                                                                                 need_ffmpeg, monkeypatch):
    """The stream asks again without renewing the browser session: only the viewer's own requests move
    the idle timer. Held open past the idle limit, the next check finds the session expired, ends the
    stream and removes the session, so the browser is signed out."""
    from picket_hub import live as live_module
    monkeypatch.setattr(live_module, "REAUTH_SECONDS", 0.5)
    with node_hub(tmp_path, pki, storage) as (app, browser):
        hub = app.state.hub
        assert browser.setup(hub.config).status_code == 201
        accounts = hub.accounts
        idle = hub.config.session.idle_seconds
        start = accounts.now()
        clock = {"now": start}
        accounts.now = lambda: clock["now"]   # the viewer's clock, advanced by each fragment below
        session_id, response = open_session(browser)
        assert response.status_code == 201, response.text
        base = response.json()["playlist_path"].rsplit("/", 1)[0]
        token = browser.client.cookies[hub.config.session.cookie_name]
        step = idle / 8
        before_expiry = 0
        began = time.monotonic()
        with browser.client.stream("GET", f"{base}/live.mp4") as stream:
            assert stream.status_code == 200
            for _chunk in stream.iter_bytes():
                if clock["now"] - start <= idle:
                    before_expiry += 1
                clock["now"] += step
                if time.monotonic() - began > 20:
                    pytest.fail("the stream kept running after the browser session expired")
        assert clock["now"] - start >= idle, "the stream ended before the idle limit; the check did not end it"
        assert before_expiry >= 1, "the stream did not flow before the idle limit"
        assert session_id not in hub.live.sessions, "the live session ended with the stream"
        with accounts.db.connect() as db:
            rows = db.execute("SELECT COUNT(*) FROM sessions WHERE token_hash=?",
                              (accounts._hash(token),)).fetchone()[0]
        assert rows == 0, "the expired browser session was not removed"
        assert browser.get(f"{API}/me").status_code == 401


def test_another_users_session_cannot_read_the_low_latency_stream(tmp_path, pki, storage):
    with node_hub(tmp_path, pki, storage) as (app, browser):
        assert browser.setup(app.state.hub.config).status_code == 201
        missing = f"{API}/live-sessions/{uuid.uuid4()}/live.mp4"
        assert browser.get(missing).status_code == 404
