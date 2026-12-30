"""Range exports against a stub storage node: real downloads over mutual TLS and real FFmpeg joins."""

import subprocess
import threading
import time
import uuid
from datetime import timedelta

import httpx
import pytest

from picket_hub import exports as exports_module
from picket_hub.auth import utc
from tests.conftest import PASSWORD, Browser, make_config, running
from tests.harness.media import make_fragmented_mp4, probe
from tests.harness.stub_storage import BASE, StubStorage, fmt, new_media_id

API = "/api/v1"


def order(browser, start="2026-11-14T10:00:00Z", end="2026-11-14T10:00:09Z", *, export_id=None, camera="cam01"):
    return browser.post(f"{API}/exports", json={"export_id": export_id or str(uuid.uuid4()), "camera_id": camera,
                                                "from_utc": start, "to_utc": end})


def settled(browser, export_id: str, seconds: float = 30) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = browser.get(f"{API}/exports/{export_id}").json()
        if job["state"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"the job did not finish: {job}")


def streams(path) -> list[str]:
    return subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, check=True, timeout=30).stdout.split()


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


def viewer(browser, name: str, *actions: str) -> Browser:
    """Another signed-in browser on the same hub, with the given actions on cam01."""
    accounts = browser.app.state.hub.accounts
    accounts.create_user(name, PASSWORD, "viewer")
    accounts.grant(name, "cam01", actions)
    other = Other(browser.client)
    signed = other.sign_in(name)
    assert signed.status_code == 200, signed.text
    return other


def test_an_export_joins_the_segments_into_one_playable_file(hub, tmp_path):
    ordered = order(hub)
    assert ordered.status_code == 202, ordered.text
    body = ordered.json()
    assert body["state"] in ("queued", "running") and body["byte_length"] is None and body["expires_utc"] is None
    job = settled(hub, body["id"])
    assert job["state"] == "ready" and job["failure_code"] is None and job["expires_utc"] > job["created_utc"]
    download = hub.get(f"{API}/exports/{job['id']}/download")
    assert download.status_code == 200 and download.headers["content-type"] == "video/mp4"
    assert 'filename="cam01-20261114T100000Z-20261114T100009Z.mp4"' in download.headers["content-disposition"]
    assert len(download.content) == job["byte_length"]
    path = tmp_path / "out.mp4"
    path.write_bytes(download.content)
    facts = probe(path)
    assert facts["codec"] == "h264" and facts["frames"] == 90 and abs(facts["duration"] - 9.0) < 0.2
    part = hub.get(f"{API}/exports/{job['id']}/download", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == download.content[100:200]
    listing = hub.get(f"{API}/exports").json()
    assert listing["jobs"] == [job]
    assert listing["quota"] == {"used_bytes": job["byte_length"], "max_bytes": 10 * 1024 ** 3}
    assert not list((hub.config.data_dir / "exports").glob("*.work"))


def test_the_range_is_cut_and_a_recording_gap_is_not_filled(hub, tmp_path):
    job = settled(hub, order(hub, "2026-11-14T10:00:01Z", "2026-11-14T10:02:02Z").json()["id"])
    assert job["state"] == "ready", job
    path = tmp_path / "out.mp4"
    path.write_bytes(hub.get(f"{API}/exports/{job['id']}/download").content)
    # 8 s of the first run and 2 s of the segment after the gap; the uncertain segment is left out
    assert abs(probe(path)["duration"] - 10.0) < 0.3


def test_repeating_a_request_returns_the_same_job(hub):
    first = order(hub).json()
    again = order(hub, export_id=first["id"])
    assert again.status_code == 200 and again.json()["id"] == first["id"]
    settled(hub, first["id"])
    assert len(hub.get(f"{API}/exports").json()["jobs"]) == 1


def test_bad_requests_are_refused(hub):
    assert order(hub, end="2026-11-14T11:00:01Z").json()["code"] == "window_too_large"
    assert order(hub, end="2026-11-14T10:00:00Z").json()["code"] == "invalid_window"
    assert order(hub, start="yesterday").json()["code"] == "invalid_timestamp"
    empty = order(hub, "2026-11-14T10:00:20Z", "2026-11-14T10:00:30Z")
    assert empty.status_code == 404 and empty.json()["code"] == "no_footage"
    assert order(hub, camera="cam99").status_code == 404
    assert order(hub, export_id="../../etc/passwd").status_code == 400
    assert hub.get(f"{API}/exports/{uuid.uuid4()}").status_code == 404
    assert hub.get(f"{API}/exports").json()["jobs"] == []


def test_only_the_creator_and_admins_see_a_job_and_the_grant_is_checked_again(hub):
    maker, other = viewer(hub, "maker", "export"), viewer(hub, "other", "view_live", "view_archive")
    refused = order(other)
    assert refused.status_code == 403
    export_id = order(maker).json()["id"]
    settled(maker, export_id)
    url = f"{API}/exports/{export_id}"
    assert [other.get(url).status_code, other.get(f"{url}/download").status_code, other.delete(url).status_code] == [404] * 3
    assert other.get(f"{API}/exports").json()["jobs"] == []
    assert order(hub, export_id=export_id).json()["code"] == "export_exists"
    assert hub.get(url).status_code == 200 and hub.get(f"{url}/download").status_code == 200
    assert maker.get(f"{url}/download").status_code == 200
    user_id = maker.get(f"{API}/me").json()["id"]
    changed = hub.request("PUT", f"{API}/users/{user_id}/grants",
                          json={"grants": [{"camera_id": "cam01", "actions": ["view_live"]}]})
    assert changed.status_code == 200
    assert maker.get(f"{url}/download").status_code == 404 and order(maker).status_code == 403


def test_the_emergency_identities_never_carry_the_export_action(hub):
    viewer(hub, "maker", "export", "view_live")
    records = {r["user_name"]: r["grants"] for r in hub.app.state.hub.accounts.emergency_identity_records({"cam01"})}
    assert records["owner"] == [{"camera_id": "cam01", "actions": ["view_live", "view_archive", "ptz"]}]
    assert records["maker"] == [{"camera_id": "cam01", "actions": ["view_live"]}]


def test_the_quota_counts_waiting_jobs_and_a_delete_frees_it(tmp_path, pki, storage, media):
    one = sum(media.files[m].stat().st_size for m in media.recorded[:3])
    config = make_config(tmp_path, pki, storage.url, exports={"quota_bytes": int(one * 1.5)})
    with running(config) as (_app, browser):
        browser.setup(config)
        first = order(browser)
        assert first.status_code == 202
        refused = order(browser)   # the first one waits, runs or is ready: it counts in every state
        assert refused.status_code == 409 and refused.json()["code"] == "export_quota_exceeded"
        settled(browser, first.json()["id"])
        url = f"{API}/exports/{first.json()['id']}"
        assert browser.delete(url).status_code == 204 and browser.delete(url).status_code == 204
        assert browser.get(f"{url}/download").status_code == 404
        assert browser.get(f"{API}/exports").json() == {"jobs": [], "quota": {"used_bytes": 0, "max_bytes": int(one * 1.5)}}
        assert list((config.data_dir / "exports").iterdir()) == []
        assert order(browser).status_code == 202


def test_a_full_disk_is_refused_before_the_job_starts(hub, monkeypatch):
    monkeypatch.setattr(exports_module, "FREE_MARGIN_BYTES", 2 ** 62)
    refused = order(hub)
    assert refused.status_code == 409 and refused.json()["code"] == "export_no_space"


def test_the_disk_check_counts_the_jobs_that_wait(hub, monkeypatch):
    jobs = hub.app.state.hub.exports
    user = type("U", (), {"id": hub.get(f"{API}/me").json()["id"]})
    monkeypatch.setattr(jobs, "_take", lambda: None)   # nothing runs, so every job keeps its reservation
    size = 1000
    monkeypatch.setattr(exports_module.shutil, "disk_usage",
                        lambda _path: type("D", (), {"free": exports_module.FREE_MARGIN_BYTES + 3 * size}))
    window = ("cam01", "2026-11-14T10:00:00Z", "2026-11-14T10:00:09Z", size)
    first = str(uuid.uuid4())
    jobs.create(first, user, *window)
    jobs.create(str(uuid.uuid4()), user, *window)
    with pytest.raises(exports_module.NoSpace):
        jobs.create(str(uuid.uuid4()), user, *window)
    assert jobs.create(first, user, *window)[1] is False, "a repeated request is answered on a full disk too"


def test_deleting_a_running_job_stops_it(hub, monkeypatch):
    started, stopped = threading.Event(), threading.Event()

    async def slow(self, entry, target):
        import asyncio
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()

    monkeypatch.setattr(exports_module.Exports, "_fetch", slow)
    export_id = order(hub).json()["id"]
    assert started.wait(10)
    assert hub.get(f"{API}/exports/{export_id}/download").json()["code"] == "export_not_ready"
    assert hub.delete(f"{API}/exports/{export_id}").status_code == 204
    assert stopped.wait(10)
    monkeypatch.undo()
    assert settled(hub, order(hub).json()["id"])["state"] == "ready", "the worker goes on with the next job"
    assert hub.get(f"{API}/exports/{export_id}").json()["state"] == "cancelled"


def test_footage_removed_before_the_job_runs_fails_it(hub, storage, monkeypatch):
    original = exports_module.Exports._fetch

    async def removed(self, entry, target):
        storage.files = {}
        await original(self, entry, target)

    monkeypatch.setattr(exports_module.Exports, "_fetch", removed)
    job = settled(hub, order(hub).json()["id"])
    assert (job["state"], job["failure_code"], job["byte_length"]) == ("failed", "source_expired", None)
    assert hub.get(f"{API}/exports").json()["quota"]["used_bytes"] == 0


def test_an_old_export_expires_and_its_file_goes(hub):
    export_id = order(hub).json()["id"]
    settled(hub, export_id)
    exports = hub.app.state.hub.exports
    with exports.db.connect() as db:
        db.execute("UPDATE exports SET expires_utc=?", (utc(time.time() - 1),))
    assert hub.get(f"{API}/exports/{export_id}/download").status_code == 410   # before any sweep
    exports.sweep()
    assert hub.get(f"{API}/exports/{export_id}").json()["state"] == "expired"
    assert not exports.path(export_id).exists()


def test_a_restart_fails_the_running_job_keeps_the_queue_and_leaves_other_files_alone(tmp_path, pki, storage):
    config = make_config(tmp_path, pki, storage.url)
    with running(config) as (app, browser):
        browser.setup(config)
        user = browser.get(f"{API}/me").json()["id"]
        database = app.state.hub.db
    running_id, queued_id = str(uuid.uuid4()), str(uuid.uuid4())
    with database.connect() as db:
        for export_id, state in ((running_id, "running"), (queued_id, "queued")):
            db.execute("INSERT INTO exports(id, user_id, camera_id, from_utc, to_utc, state, reserved_bytes, created_utc) "
                       "VALUES (?,?,'cam01','2026-11-14T10:00:00Z','2026-11-14T10:00:09Z',?,1,?)",
                       (export_id, user, state, utc(time.time())))
    folder = config.data_dir / "exports"
    (folder / f"{running_id}.work").mkdir()
    (folder / f"{uuid.uuid4()}.mp4").write_bytes(b"left over")
    (folder / "holiday.mp4").write_bytes(b"not ours")
    with running(config) as (_app, browser):
        browser.sign_in("owner")
        job = browser.get(f"{API}/exports/{running_id}").json()
        assert (job["state"], job["failure_code"]) == ("failed", "interrupted")
        assert settled(browser, queued_id)["state"] == "ready"
        assert sorted(p.name for p in folder.iterdir()) == sorted([f"{queued_id}.mp4", "holiday.mp4"])


@pytest.fixture
def mixed(tmp_path, pki, need_ffmpeg):
    """Three segments of 3 s: complete sound, no audio track, sound that stops after 1 s."""
    files, segments = {}, []
    for index, (seconds, complete) in enumerate(((3, True), (0, None), (1, False))):
        media_id = new_media_id()
        plain = make_fragmented_mp4(tmp_path / f"{index}.mp4", seconds=3.0)
        if seconds:
            target = tmp_path / f"{index}-sound.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(plain), "-f", "lavfi", "-t", str(seconds),
                            "-i", "sine=frequency=440:sample_rate=16000", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                            "-c:a", "aac", "-movflags", "empty_moov+default_base_moof+frag_keyframe", str(target)],
                           check=True, timeout=60)
            plain = target
        files[media_id] = plain
        segments.append({"media_id": media_id, "start_utc": fmt(BASE + timedelta(seconds=3 * index)),
                         "duration_ms": 3000, "audio_complete": complete})
    intervals = [{"start": BASE, "end": BASE + timedelta(seconds=9), "state": "recorded",
                  "media_ids": list(files), "segments": segments}]
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, files, intervals) as stub:
        config = make_config(tmp_path, pki, stub.url)
        with running(config) as (_app, browser):
            browser.setup(config)
            yield browser


def test_segments_without_complete_sound_get_silence_so_the_rest_keeps_its_own(mixed, tmp_path):
    job = settled(mixed, order(mixed).json()["id"])
    assert job["state"] == "ready", job
    path = tmp_path / "out.mp4"
    path.write_bytes(mixed.get(f"{API}/exports/{job['id']}/download").content)
    assert streams(path) == ["video", "audio"]
    facts = probe(path)
    assert facts["frames"] == 90 and abs(facts["duration"] - 9.0) < 0.3

    def loudness(at: float) -> float:
        out = subprocess.run(["ffmpeg", "-nostdin", "-ss", str(at), "-t", "1", "-i", str(path), "-vn", "-af", "volumedetect",
                              "-f", "null", "-"], capture_output=True, text=True, check=True, timeout=30).stderr
        return float(out.split("mean_volume:")[1].split("dB")[0])

    assert loudness(1) > -40 and loudness(4.5) < -80 and loudness(7.5) < -80


def test_without_any_complete_sound_the_file_has_picture_only(mixed, tmp_path):
    job = settled(mixed, order(mixed, "2026-11-14T10:00:04Z", "2026-11-14T10:00:08Z").json()["id"])
    path = tmp_path / "out.mp4"
    path.write_bytes(mixed.get(f"{API}/exports/{job['id']}/download").content)
    assert streams(path) == ["video"] and abs(probe(path)["duration"] - 4.0) < 0.3


@pytest.fixture
def two_recorders(tmp_path, pki, need_ffmpeg):
    """Segments of two recorders: another size and sound rate, the second starting 2 s before the first ends."""
    files, segments = {}, []
    for index, (offset, size, rate) in enumerate(((0, "320x240", 48000), (4, "640x480", 16000), (10, "320x240", 48000))):
        media_id = new_media_id()
        plain, target = make_fragmented_mp4(tmp_path / f"{index}.mp4", seconds=6.0, size=size), tmp_path / f"{index}-s.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(plain), "-f", "lavfi", "-t", "6", "-i",
                        f"sine=frequency=440:sample_rate={rate}", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a",
                        "aac", "-movflags", "empty_moov+default_base_moof+frag_keyframe", str(target)],
                       check=True, timeout=60)
        files[media_id] = target
        segments.append({"media_id": media_id, "start_utc": fmt(BASE + timedelta(seconds=offset)),
                         "duration_ms": 6000, "audio_complete": True})
    intervals = [{"start": BASE, "end": BASE + timedelta(seconds=16), "state": "recorded",
                  "media_ids": list(files), "segments": segments}]
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, files, intervals) as stub:
        config = make_config(tmp_path, pki, stub.url)
        with running(config) as (_app, browser):
            browser.setup(config)
            yield browser


def test_two_recorders_join_without_repeated_footage_or_broken_sound(two_recorders, tmp_path):
    job = settled(two_recorders, order(two_recorders, end="2026-11-14T10:00:16Z").json()["id"])
    assert job["state"] == "ready", job
    path = tmp_path / "out.mp4"
    path.write_bytes(two_recorders.get(f"{API}/exports/{job['id']}/download").content)
    facts = probe(path)
    assert facts["frames"] == 160 and abs(facts["duration"] - 16.0) < 0.3
    decoded = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "null", "-"],
                             capture_output=True, text=True, check=True, timeout=60)
    assert decoded.stderr == ""
