"""The restreamer: configuration generation and supervision, with a fake executable.

Adapted from the storage node's tests: the vision node serves each camera's main profile
under its configured source name."""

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
from picket_vision import restreamer  # noqa: E402
from picket_vision.config import Camera, RecordingPolicy  # noqa: E402

PASSWORD = "s3cr3t:pw/with@odd chars"
USER = "admin"


def camera(cid: str, onvif: str = "192.0.2.21:5000", source: str | None = None,
           profile: str = "main") -> Camera:
    return Camera(id=cid, name=cid, onvif=onvif, profile=profile, restreamer_source=source or f"{cid}-{profile}",
                  credential=f"camera-{cid}",
                  recording=RecordingPolicy("all", 5, 5), raw={})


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

    def test_only_configured_cameras_with_source_names_and_encoded_credentials(self) -> None:
        for cid in ("cam01", "cam02", "cam03"):
            self.credential(cid)
        (self.creds / "camera-other").write_text("x:y")
        r = self.restreamer(Path("unused"), [camera("cam01"), camera("cam02", source="garage")])
        text = r.build_config()
        self.assertIn("  cam01-main:", text)
        self.assertIn("  garage:", text)
        self.assertNotIn("cam03", text)
        self.assertNotIn("other", text)
        self.assertIn("@192.0.2.21:554/onvif1", text)
        self.assertNotIn(PASSWORD, text)   # present only percent-encoded
        self.assertIn("s3cr3t%3Apw%2Fwith%40odd%20chars", text)
        self.assertTrue(all(line.split('"')[1].startswith("rtsp://")
                            for line in text.splitlines() if line.startswith(("  cam01-main", "  garage"))))

    def test_unsafe_sources_are_refused(self) -> None:
        for bad in ("exec:rm -rf /", "ffmpeg:rtsp://x#video=h264", "http://192.0.2.5/a", "file:///etc/passwd",
                    "rtsp://x\nexec:y"):
            with self.subTest(bad), self.assertRaises(restreamer.RestreamerError):
                restreamer.render_config(8554, {"cam01-main": bad})
        with self.assertRaises(restreamer.RestreamerError):
            restreamer.render_config(8554, {"cam01": ["rtsp://127.0.0.1:8554/anything?video=h264",
                                                       "ffmpeg:exec:cat /etc/passwd"]})
        with self.assertRaises(restreamer.RestreamerError):
            restreamer.render_config(8554, {"cam01": [None, 42]})
        for bad_name in ("../x", "a b", "A", "x:y", ""):
            with self.subTest(bad_name), self.assertRaises(restreamer.RestreamerError):
                restreamer.render_config(8554, {bad_name: "rtsp://192.0.2.5/a"})

    def test_an_address_with_a_scheme_or_path_leaves_the_camera_out(self) -> None:
        self.credential("cam01")
        self.credential("cam02")
        r = self.restreamer(Path("unused"), [camera("cam01"), camera("cam02", onvif="exec:calc/x:80")])
        text = r.build_config()
        self.assertIn("cam01-main", text)
        self.assertNotIn("cam02", text)
        self.assertNotIn("exec", text)
        self.assertIn("cam02", r.state()["last_error"])

    def test_stream_names_match_what_capture_reads(self) -> None:
        self.assertEqual(restreamer.stream_name(camera("cam01", source="front-door")), "front-door")

    def test_configured_profile_selects_the_matching_camera_stream(self) -> None:
        for profile, path in (("main", "/onvif1"), ("sub", "/onvif2")):
            self.assertEqual(restreamer.camera_stream_path(camera("cam01", profile=profile)), path)

    def test_sub_source_joins_picture_to_main_audio_and_exposes_raw_main(self) -> None:
        self.credential("cam01")
        r = self.restreamer(Path("unused"), [camera("cam01", source="fallback", profile="sub")])
        text = r.build_config()
        self.assertIn('  cam01_sub_raw: "rtsp://', text)
        self.assertIn('  cam01_main_raw: "rtsp://', text)
        self.assertIn('  fallback: ["rtsp://127.0.0.1:8554/cam01_sub_raw?video=h264,h265", '
                      '"ffmpeg:rtsp://127.0.0.1:8554/cam01_main_raw?audio#audio=aac#raw=-ar 48000 -ac 1"]',
                      text)
        self.assertNotIn(PASSWORD, text)

    def test_a_missing_or_malformed_credential_leaves_that_camera_out_without_leaking(self) -> None:
        self.credential("cam01")
        self.credential("cam03", "no-colon-here-secretvalue")
        r = self.restreamer(Path("unused"), [camera("cam01"), camera("cam02"), camera("cam03")])
        text = r.build_config()
        self.assertIn("cam01-main", text)
        self.assertNotIn("cam02-main", text)
        self.assertNotIn("cam03-main", text)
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
        self.assertIn("cam01-main", seen["config"])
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
