"""Storage node and hub together: one synthetic camera is recorded, its live stream plays through
the hub, and its archive plays through the hub as segments and as an HLS playlist.

Run through `ci/check`, which provides the hub's locked dependencies. The test is slow on
purpose: it waits for real recording to close segments.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stack  # noqa: E402
from harness import synthetic  # noqa: E402  (storage suite helpers: probe and MP4 box offsets)

MEDIA_LINE = re.compile(r"^/api/v1/media/([0-9a-f-]{36})$")
RECORDING_WAIT_SECONDS = 90


def require_tools() -> None:
    for tool in ("ffmpeg", "ffprobe", "openssl"):
        if subprocess.run(["sh", "-c", f"command -v {tool}"], capture_output=True).returncode != 0:
            raise unittest.SkipTest(f"{tool} is required by the integration test")


class LiveAndArchive(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_tools()
        # PICKET_INTEGRATION_WORKDIR keeps the run's logs and files for inspection after a failure.
        kept = os.environ.get("PICKET_INTEGRATION_WORKDIR")
        if kept:
            cls.work = Path(kept)
            cls.work.mkdir(parents=True, exist_ok=True)
        else:
            tmp = tempfile.TemporaryDirectory()
            cls.addClassCleanup(tmp.cleanup)
            cls.work = Path(tmp.name)
        cls.stack = stack.Stack(cls.work / f"run-{os.getpid()}")
        cls.addClassCleanup(cls.stack.close)   # registered first, so the state directory is removed on any failure
        cls.stack.base.mkdir()
        cls.stack.start_node()
        cls.stack.start_hub(Path(sys.executable))
        cls.cookie, cls.csrf = stack.sign_in(cls.stack.hub_url)
        cls.client = httpx.Client(base_url=cls.stack.hub_url, timeout=30)
        cls.addClassCleanup(cls.client.close)

    # -- helpers ----------------------------------------------------------------------------

    def auth(self, write: bool = False) -> dict[str, str]:
        headers = {"Cookie": f"__Host-picket-session={self.cookie}"}
        if write:
            headers.update({"Origin": stack.HUB_ORIGIN, "X-CSRF-Token": self.csrf})
        return headers

    def window(self) -> dict[str, str]:
        start = self.stack.started_utc - timedelta(seconds=5)
        return {"from": stack.utc_text(start), "to": stack.utc_text(datetime.now(timezone.utc))}

    def playlist_entries(self, window: dict[str, str] | None = None) -> list[dict]:
        response = self.client.get(f"/api/v1/cameras/{stack.CAMERA}/playlist", params=window or self.window(),
                                   headers={**self.auth(), "Accept": "application/json"})
        self.assertEqual(response.status_code, 200, response.text[:300])
        return response.json()["entries"]

    def wait_for_segments(self, count: int) -> list[dict]:
        deadline = time.monotonic() + RECORDING_WAIT_SECONDS
        entries: list[dict] = []
        while time.monotonic() < deadline:
            entries = self.playlist_entries()
            if len(entries) >= count:
                return entries
            time.sleep(1)
        self.fail(f"only {len(entries)} archive segment(s) after {RECORDING_WAIT_SECONDS} s")

    def ffmpeg_writers(self) -> int:
        """How many running FFmpeg processes read this run's camera source file."""
        listing = subprocess.run(["pgrep", "-af", "ffmpeg"], capture_output=True, text=True)
        return sum(1 for line in listing.stdout.splitlines() if str(self.stack.source) in line)

    # -- scenarios, in order --------------------------------------------------------------------

    def test_a_camera_is_listed_and_recorded(self) -> None:
        response = self.client.get("/api/v1/cameras", headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertIn(stack.CAMERA, response.text)
        self.wait_for_segments(2)
        # One writer per camera: exactly one FFmpeg process reads this camera's source.
        self.assertEqual(self.ffmpeg_writers(), 1)

    def test_b_live_stream_decodes(self) -> None:
        created = self.client.post(f"/api/v1/cameras/{stack.CAMERA}/live", headers=self.auth(write=True),
                                   json={"session_id": str(uuid.uuid4()), "accept_video_codecs": ["h264"]})
        self.assertIn(created.status_code, (200, 201), created.text[:300])
        connect = created.json()["connect_path"]
        data = bytearray()
        try:
            with self.client.stream("GET", f"{connect}/live.mp4", headers=self.auth(), timeout=20) as response:
                self.assertEqual(response.status_code, 200)
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    # Two complete fragments plus the start of a third are enough to play.
                    if len(synthetic.box_offsets(bytes(data), (b"moof",))[b"moof"]) >= 3:
                        break
        except httpx.HTTPError:
            pass   # the client leaves the open stream; the bytes read so far are the test
        self.client.delete(connect, headers=self.auth(write=True))
        # Keep only whole fragments: cut before the last moof, which may be incomplete.
        moofs = synthetic.box_offsets(bytes(data), (b"moof",))[b"moof"]
        self.assertGreaterEqual(len(moofs), 2, "the live stream carried fewer than two fragments")
        playable = bytes(data[:moofs[-1]])
        path = self.work / "live.mp4"
        path.write_bytes(playable)
        probed = synthetic.probe(path)
        self.assertIn(("video", "h264"), probed["streams"])
        self.assertGreater(probed["duration"], 0.5)

    def test_c_archive_plays_as_segments_and_hls(self) -> None:
        entries = self.wait_for_segments(2)
        window = self.window()   # one window for every request below, so the lists are comparable
        for entry in entries[:2]:
            response = self.client.get(f"/api/v1/media/{entry['media_id']}", headers=self.auth())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.content), entry["byte_length"],
                             "the hub relayed a different length than the playlist declares")
            path = self.work / f"{entry['media_id']}.mp4"
            path.write_bytes(response.content)
            probed = synthetic.probe(path)
            self.assertIn(("video", "h264"), probed["streams"])
            self.assertGreater(probed["duration"], 1.0)

        first = entries[0]["media_id"]
        ranged = self.client.get(f"/api/v1/media/{first}", headers={**self.auth(), "Range": "bytes=0-99"})
        self.assertEqual(ranged.status_code, 206)
        self.assertEqual(len(ranged.content), 100)

        hls = self.client.get(f"/api/v1/cameras/{stack.CAMERA}/playlist", params=window,
                              headers=self.auth())
        self.assertEqual(hls.status_code, 200)
        self.assertIn("#EXT-X-ENDLIST", hls.text)
        listed = [m.group(1) for m in (MEDIA_LINE.match(line) for line in hls.text.splitlines()) if m]
        self.assertEqual(listed, [e["media_id"] for e in self.playlist_entries(window)])

        # FFmpeg plays the archive. The hub's segment URLs carry no file extension, and FFmpeg's
        # HLS demuxer rejects those unless an option lifts its allow-list; that option differs
        # between FFmpeg releases. So the segments are downloaded and the playlist points at local
        # files named .mp4, which every FFmpeg accepts. Browsers play the hub playlist through hls.js.
        local = self.work / "archive"
        local.mkdir(exist_ok=True)
        for media_id in listed:
            response = self.client.get(f"/api/v1/media/{media_id}", headers=self.auth())
            self.assertEqual(response.status_code, 200)
            (local / f"{media_id}.mp4").write_bytes(response.content)
        local_playlist = re.sub(r"/api/v1/media/([0-9a-f-]{36})", r"\1.mp4", hls.text)
        (local / "archive.m3u8").write_text(local_playlist)
        done = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(local / "archive.m3u8"),
                               "-f", "null", "-"], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])

    def test_d_archive_needs_a_session(self) -> None:
        response = self.client.get(f"/api/v1/cameras/{stack.CAMERA}/playlist", params=self.window())
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
