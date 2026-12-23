"""Live view against a synthetic RTSP camera: real FFmpeg, real HLS files, real decoding."""

import re
import subprocess
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running
from tests.harness.media import probe
from tests.harness.rtsp_live import LiveRtspSource

CODECS = {"session_id": None, "accept_video_codecs": ["h264", "hevc"]}


@pytest.fixture
def camera(need_ffmpeg):
    source = LiveRtspSource(fps=10).start()
    yield source
    source.close()


@pytest.fixture
def live_hub(tmp_path, pki, camera, storage):
    config = make_config(tmp_path, pki, storage.url, rtsp=camera.url)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


def open_session(browser, codecs=("h264",), camera_id="cam01"):
    session_id = str(uuid.uuid4())
    response = browser.post(f"/api/v1/cameras/{camera_id}/live",
                            json={"session_id": session_id, "accept_video_codecs": list(codecs)})
    return session_id, response


def ffmpeg_children(hub) -> list[int]:
    return [p.pid for s in hub.app.state.hub.live.streams.values() if (p := s.process) and p.returncode is None]


def test_live_produces_playable_hls(live_hub, tmp_path):
    session_id, response = open_session(live_hub)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["video_codec"] == "h264" and body["container"] == "fmp4"
    assert body["connect_path"] == f"/api/v1/live-sessions/{session_id}"
    assert body["recheck_seconds"] == 30
    base = body["playlist_path"]
    assert base == f"/api/v1/live-sessions/{session_id}/index.m3u8"

    playlist = live_hub.get(base)
    assert playlist.status_code == 200 and playlist.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert playlist.headers["cache-control"] == "no-store"
    text = playlist.text
    assert '#EXT-X-MAP:URI="init.mp4"' in text and "#EXT-X-ENDLIST" not in text
    names = re.findall(r"^(seg\d+\.m4s)$", text, re.M)
    assert names, text

    init = live_hub.get(f"/api/v1/live-sessions/{session_id}/init.mp4")
    segment = live_hub.get(f"/api/v1/live-sessions/{session_id}/{names[0]}")
    assert init.status_code == segment.status_code == 200 and len(segment.content) > 1000
    playable = tmp_path / "live.mp4"
    playable.write_bytes(init.content + segment.content)
    facts = probe(playable)
    assert facts["codec"] == "h264" and facts["frames"] >= 10 and facts["width"] == 320   # copied, not re-encoded

    # later segments keep coming while the camera sends
    deadline = time.time() + 15
    while time.time() < deadline:
        newer = re.findall(r"^(seg\d+\.m4s)$", live_hub.get(base).text, re.M)
        if newer and newer[-1] not in names:
            break
        time.sleep(0.5)
    else:
        pytest.fail("the playlist did not advance")

    # only the fixed file names are served
    for bad in ("../index.m3u8", "seg1.m4s.tmp", "hub.sqlite3", "..%2f..%2fhub.sqlite3", "index.m3u8.bak"):
        assert live_hub.get(f"/api/v1/live-sessions/{session_id}/{bad}").status_code in (404, 400), bad


def test_viewers_share_one_stream_and_it_stops_after_the_last_one(live_hub, camera):
    first_id, first = open_session(live_hub)
    second_id, second = open_session(live_hub)
    assert first.status_code == second.status_code == 201
    assert live_hub.get(first.json()["playlist_path"]).status_code == 200
    streams = ffmpeg_children(live_hub)
    assert len(streams) == 1   # one transmux for both viewers
    # cam01 reads SD MSE, HD MSE and the lazy HLS packager; cam02 has the same source and its SD opens at start
    assert camera.sessions == 4

    again = live_hub.post("/api/v1/cameras/cam01/live", json={"session_id": first_id, "accept_video_codecs": ["h264"]})
    assert again.status_code == 200 and again.json()["session_id"] == first_id

    assert live_hub.delete(f"/api/v1/live-sessions/{first_id}").status_code == 204
    assert live_hub.delete(f"/api/v1/live-sessions/{first_id}").status_code == 204   # repeating is fine
    time.sleep(4.5)   # idle_stop_seconds is 3 in the test configuration
    assert ffmpeg_children(live_hub) == streams   # a viewer is still there

    assert live_hub.delete(f"/api/v1/live-sessions/{second_id}").status_code == 204
    deadline = time.time() + 12
    # The manager clears its process reference before awaiting termination and cleanup.
    # Wait for the observable shutdown, rather than treating that reference as a receipt.
    while time.time() < deadline:
        alive = subprocess.run(["kill", "-0", str(streams[0])], capture_output=True).returncode == 0
        if not alive and not (live_hub.config.data_dir / "live" / "cam01").exists():
            break
        time.sleep(0.5)
    assert ffmpeg_children(live_hub) == []
    assert subprocess.run(["kill", "-0", str(streams[0])], capture_output=True).returncode != 0   # really gone
    assert not (live_hub.config.data_dir / "live" / "cam01").exists()

    third_id, third = open_session(live_hub)   # and it starts again on demand
    assert third.status_code == 201 and ffmpeg_children(live_hub) == []
    assert live_hub.get(third.json()["playlist_path"]).status_code == 200
    assert len(ffmpeg_children(live_hub)) == 1


def test_codec_the_browser_cannot_play_is_refused(live_hub):
    _, response = open_session(live_hub, codecs=("vp9",))
    assert response.status_code == 409 and response.json()["code"] == "codec_unsupported"


def test_live_needs_the_grant_and_belongs_to_its_user(live_hub, tmp_path):
    session_id, response = open_session(live_hub)
    assert response.status_code == 201
    app_hub = live_hub.app.state.hub
    app_hub.accounts.create_user("viewer1", "viewer password 1", "viewer")
    viewer = Browser(TestClient(live_hub.app, base_url=ORIGIN))
    assert viewer.sign_in("viewer1", "viewer password 1").status_code == 200

    assert viewer.post("/api/v1/cameras/cam01/live", json={"session_id": str(uuid.uuid4()),
                                                          "accept_video_codecs": ["h264"]}).status_code == 404   # no grant
    app_hub.accounts.grant("viewer1", "cam01")
    # another user's session is invisible, and so is its file set
    assert viewer.get(f"/api/v1/live-sessions/{session_id}/index.m3u8").status_code == 404
    assert viewer.delete(f"/api/v1/live-sessions/{session_id}").status_code == 403
    mine, response = open_session(viewer)
    assert response.status_code == 201
    # Start the lazy HLS packager on the app's primary TestClient loop before using this
    # second client, which has a separate event loop around the same app object.
    assert live_hub.get(response.json()["playlist_path"]).status_code == 200
    assert viewer.get(f"/api/v1/live-sessions/{mine}/index.m3u8").status_code == 200
    # taking over another user's session ID is refused
    stolen = viewer.post("/api/v1/cameras/cam01/live", json={"session_id": session_id, "accept_video_codecs": ["h264"]})
    assert stolen.status_code == 409
    # an admin may look at it, and revoking the grant cuts the viewer off
    assert live_hub.get(f"/api/v1/live-sessions/{mine}/index.m3u8").status_code == 200
    with app_hub.db.connect() as db:
        db.execute("DELETE FROM grants")
    assert viewer.get(f"/api/v1/live-sessions/{mine}/index.m3u8").status_code == 403
    assert viewer.get(f"/api/v1/live-sessions/{mine}/index.m3u8").status_code == 404   # and the session is gone

    anonymous = Browser(TestClient(live_hub.app, base_url=ORIGIN))
    assert anonymous.get(f"/api/v1/live-sessions/{session_id}/index.m3u8").status_code == 401


def test_still_is_a_jpeg_of_the_camera(live_hub):
    response = live_hub.get("/api/v1/cameras/cam01/still?max_width=160")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8") and "captured-at" in response.headers
    assert response.headers["cache-control"] == "no-store"
    assert live_hub.get("/api/v1/cameras/cam01/still?max_width=10").status_code == 400


def test_camera_offline_is_reported_not_hidden(tmp_path, pki, storage):
    config = make_config(tmp_path, pki, storage.url, rtsp="rtsp://127.0.0.1:9/none",
                         live={"start_timeout_seconds": 3})
    with running(config) as (_app, browser):
        assert browser.setup(config).status_code == 201
        _, response = open_session(browser)
        assert response.status_code == 503 and response.json()["code"] == "camera_offline"
        assert "rtsp://" not in response.text
        assert browser.get("/api/v1/cameras/cam01/still").status_code == 503
