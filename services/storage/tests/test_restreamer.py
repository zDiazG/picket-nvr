"""The restreamer: configuration generation and supervision, with a fake executable."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_restreamer  # noqa: E402
from picket_storage import restreamer  # noqa: E402
from picket_storage.config import Camera  # noqa: E402

PASSWORD = "s3cr3t:pw/with@odd chars"
USER = "admin"


def camera(cid: str, profile: str = "secondary", onvif: str = "192.0.2.21:5000") -> Camera:
    return Camera(id=cid, name=cid, vendor="acme", onvif=onvif, profile=profile, credential=f"camera-{cid}")


def wait_for(predicate, timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / "state"
        self.creds = self.base / "creds"
        self.creds.mkdir()
        self.record = self.base / "record"

    def credential(self, cid: str, text: str | None = None) -> None:
        (self.creds / f"camera-{cid}").write_text(text if text is not None else f"{USER}:{PASSWORD}\n")

    def restreamer(self, binary: Path, cameras, **extra) -> restreamer.Restreamer:
        extra.setdefault("backoff_start", 0.1)
        extra.setdefault("backoff_max", 0.4)
        extra.setdefault("stable_after", 0.5)
        r = restreamer.Restreamer(binary=str(binary), state_dir=self.state, cameras=cameras,
                                  credentials_dir=self.creds, **extra)
        self.addCleanup(r.stop)
        return r


class Generation(Base):
    def test_listens_on_loopback_only_and_switches_other_listeners_off(self) -> None:
        self.credential("cam01")
        r = self.restreamer(Path("unused"), [camera("cam01")], port=8600)
        text = r.build_config()
        self.assertIn('listen: "127.0.0.1:8600"', text)
        self.assertEqual(text.count("listen:"), 4)
        for line in text.splitlines():
            if "listen:" in line:
                self.assertTrue(line.strip() in ('listen: ""', 'listen: "127.0.0.1:8600"'), line)

    def test_only_configured_cameras_with_profile_names_and_encoded_credentials(self) -> None:
        for cid in ("cam01", "cam02", "cam03"):
            self.credential(cid)
        (self.creds / "camera-other").write_text("x:y")
        r = self.restreamer(Path("unused"), [camera("cam01"), camera("cam02", "primary")])
        text = r.build_config()
        self.assertIn("  cam01_main:", text)
        self.assertIn("  cam01_sub:", text)
        self.assertIn("  cam02_main:", text)
        self.assertIn("  cam02_sub:", text)
        self.assertNotIn("cam03", text)
        self.assertNotIn("other", text)
        self.assertIn("@192.0.2.21:554/onvif2", text)
        self.assertIn("@192.0.2.21:554/onvif1", text)
        self.assertIn('cam01_live_sd: ["rtsp://127.0.0.1:8554/cam01_sub?video=h264,h265", '
                      '"rtsp://127.0.0.1:8554/cam01_main?audio=aac"]', text)
        self.assertIn('cam01_main: ["rtsp://127.0.0.1:8554/cam01_main_raw?video=h264,h265", '
                      '"ffmpeg:rtsp://127.0.0.1:8554/cam01_main_raw?audio#audio=aac#raw=-ar 48000 -ac 1"]', text)
        self.assertNotIn("video=copy", text, "an encoder that also carries the video holds the sound back")
        self.assertNotIn(PASSWORD, text)   # present only percent-encoded
        self.assertIn("s3cr3t%3Apw%2Fwith%40odd%20chars", text)

    def test_stream_names_match_the_service(self) -> None:
        from picket_storage.service import restream_url
        for profile, suffix in (("primary", "main"), ("secondary", "sub")):
            c = camera("cam01", profile)
            self.assertEqual(restreamer.stream_name(c), f"cam01_{suffix}")
            self.assertTrue(restream_url(8554, c).endswith(f"/cam01_{suffix}"))
        self.assertEqual(restreamer.live_stream_name(camera("cam01"), "sd"), "cam01_live_sd")
        self.assertEqual(restreamer.live_stream_name(camera("cam01"), "hd"), "cam01_main")

    def test_each_profile_uses_its_own_configured_path(self) -> None:
        self.credential("cam01")
        configured = Camera("cam01", "a", "g", "192.0.2.21:80", "sub", "camera-cam01",
                            main_path="/main-stream", sub_path="/low-stream")
        r = self.restreamer(Path("unused"), [configured])
        text = r.build_config()
        self.assertIn("cam01_main:", text)
        self.assertIn(":554/main-stream", text)
        self.assertIn(":554/low-stream", text)

    def test_a_missing_or_malformed_credential_leaves_that_camera_out_without_leaking(self) -> None:
        self.credential("cam01")
        self.credential("cam03", "no-colon-here-secretvalue")
        r = self.restreamer(Path("unused"), [camera("cam01"), camera("cam02"), camera("cam03")])
        text = r.build_config()
        self.assertIn("cam01_main", text)
        self.assertIn("cam01_sub", text)
        self.assertNotIn("cam02_main", text)
        self.assertNotIn("cam02_sub", text)
        self.assertNotIn("cam03_main", text)
        self.assertNotIn("cam03_sub", text)
        error = r.state()["last_error"]
        self.assertIn("cam02", error)
        self.assertIn("cam03", error)
        self.assertNotIn("secretvalue", error)

    def test_no_usable_camera_raises_without_content(self) -> None:
        self.credential("cam01", "broken-secretvalue")
        r = self.restreamer(Path("unused"), [camera("cam01")])
        with self.assertRaises(restreamer.RestreamerError) as caught:
            r.build_config()
        self.assertNotIn("secretvalue", str(caught.exception))

    def test_write_private_is_0600_and_replaces(self) -> None:
        path = self.state / "x.yaml"
        restreamer.write_private(path, "one")
        restreamer.write_private(path, "two")
        self.assertEqual(path.read_text(), "two")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.state.iterdir()], ["x.yaml"])

    def test_port_is_checked(self) -> None:
        for bad in (0, 70000, True):
            with self.assertRaises(restreamer.RestreamerError):
                restreamer.render_config(bad, {"a": "rtsp://x"})


class Supervision(Base):
    def test_start_passes_only_the_config_path_and_a_private_file(self) -> None:
        self.credential("cam01")
        fake = fake_restreamer.make(self.base, self.record)
        r = self.restreamer(fake, [camera("cam01")])
        r.start()
        self.assertTrue(wait_for(lambda: (self.record / "start-0.json").exists()))
        seen = json.loads((self.record / "start-0.json").read_text())
        self.assertEqual(seen["args"], ["-config", str(self.state / "restreamer.yaml")])
        self.assertEqual(seen["mode"], "0o600")
        self.assertIn("cam01_sub", seen["config"])
        for part in seen["argv"]:
            self.assertNotIn("s3cr3t", part)
            self.assertNotIn("rtsp://", part)
        self.assertTrue(wait_for(lambda: r.down_since is None))
        state = r.state()
        self.assertTrue(state["running"])
        self.assertEqual(state["restarts"], 0)

    def test_restarts_after_a_crash_and_never_reports_the_credential(self) -> None:
        self.credential("cam01")
        fake = fake_restreamer.make(self.base, self.record, crashes=2, leak=True)
        r = self.restreamer(fake, [camera("cam01")])
        r.start()
        self.assertTrue(wait_for(lambda: (self.record / "start-2.json").exists()))
        self.assertTrue(wait_for(lambda: r.down_since is None and r.state()["running"]))
        state = r.state()
        self.assertEqual(state["restarts"], 2)
        self.assertIn("exited with 3", state["last_error"])
        self.assertIn("***", state["last_error"])
        for secret in ("s3cr3t", "odd", USER + ":"):
            self.assertNotIn(secret, json.dumps(state))

    def test_backoff_is_bounded_while_the_binary_is_missing(self) -> None:
        self.credential("cam01")
        r = self.restreamer(self.base / "missing", [camera("cam01")], backoff_start=0.05, backoff_max=0.1)
        r.start()
        self.assertTrue(wait_for(lambda: "cannot start" in r.state()["last_error"]))
        self.assertIsNotNone(r.down_since)
        self.assertFalse(r.state()["running"])

    def test_stop_ends_the_child_and_removes_the_configuration(self) -> None:
        self.credential("cam01")
        fake = fake_restreamer.make(self.base, self.record)
        r = self.restreamer(fake, [camera("cam01")])
        r.start()
        self.assertTrue(wait_for(lambda: r.state()["running"]))
        pid = r._proc.pid
        r.stop()
        self.assertFalse(r.state()["running"])
        self.assertFalse((self.state / "restreamer.yaml").exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_down_since_is_set_from_the_start_and_clears_only_when_stable(self) -> None:
        self.credential("cam01")
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        fake = fake_restreamer.make(self.base, self.record)
        r = self.restreamer(fake, [camera("cam01")], stable_after=0.6, clock=lambda: stamp)
        r.start()
        self.assertEqual(r.down_since, stamp)
        self.assertTrue(wait_for(lambda: r.down_since is None))


if __name__ == "__main__":
    unittest.main()
