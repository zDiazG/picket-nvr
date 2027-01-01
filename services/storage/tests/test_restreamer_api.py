"""The restreamer's control API (ADR-0029): one camera's stream is added, replaced or removed
without restarting the process, and the process still restarts when the API is not usable.

The restreamer binary is the fake of harness.fake_restreamer, which serves the part of
go2rtc's API the node calls on the socket named in the configuration it was given.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_restreamer  # noqa: E402
from picket_storage import config, restreamer  # noqa: E402


def wait_for(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


class Rendering(unittest.TestCase):
    def test_the_socket_is_the_only_api_listener(self) -> None:
        text = restreamer.render_config(8554, {"a_sub": "rtsp://u:p@h:554/x"}, "/run/x/api.sock")
        self.assertIn('api:\n  listen: ""\n  unix_listen: "/run/x/api.sock"\n', text)
        self.assertNotIn("0.0.0.0", text)
        self.assertIn('rtsp:\n  listen: "127.0.0.1:8554"', text)

    def test_without_a_socket_the_api_stays_off(self) -> None:
        text = restreamer.render_config(8554, {"a_sub": "rtsp://u:p@h:554/x"})
        self.assertNotIn("unix_listen", text)
        self.assertIn('api:\n  listen: ""\n', text)


class Control(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.record = self.base / "record"
        self.creds = self.base / "creds"
        self.creds.mkdir()
        (self.creds / "c1").write_text("admin:pw-one\n")
        (self.creds / "c2").write_text("root:pw-two\n")
        self.fake = fake_restreamer.make(self.base, self.record)
        self.one = config.Camera("cam01", "a", "g", "192.0.2.1:80", "sub", "c1")
        self.two = config.Camera("cam02", "b", "g", "192.0.2.2:80", "main", "c1")
        self.socket = self.base / "state" / "api" / "api.sock"

    def start(self, cameras, **kwargs) -> restreamer.Restreamer:
        r = restreamer.Restreamer(binary=str(self.fake), state_dir=self.base / "state", cameras=cameras,
                                  credentials_dir=[self.creds], backoff_start=0.05, stable_after=0.2,
                                  api_socket=kwargs.pop("api_socket", self.socket), **kwargs)
        r.start()
        self.addCleanup(r.stop)
        if r.api_socket is not None:
            self.assertTrue(wait_for(lambda: r.api_ready), "the fake's API did not come up")
        else:
            self.assertTrue(wait_for(lambda: self.starts() == 1 and r.state()["running"]))
        return r

    def starts(self) -> int:
        return len(list(self.record.glob("start-*.json")))

    def calls(self) -> list[dict]:
        path = self.record / "api.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_the_child_is_told_where_the_socket_is_and_the_directory_is_private(self) -> None:
        self.start([self.one])
        started = json.loads(next(self.record.glob("start-*.json")).read_text())
        self.assertIn(f'unix_listen: "{self.socket}"', started["config"])
        self.assertEqual(started["mode"], "0o600")
        self.assertEqual(stat.S_IMODE(self.socket.parent.stat().st_mode), 0o700)

    def test_a_new_camera_is_added_without_a_restart(self) -> None:
        r = self.start([self.one])
        self.assertFalse(r.reconfigure([self.one, self.two]))
        self.assertEqual(self.starts(), 1, "the process must not restart")
        added = [c for c in self.calls() if c["method"] == "PUT"]
        self.assertEqual(sorted(c["name"] for c in added),
                         ["cam02_live_sd", "cam02_main", "cam02_main_raw", "cam02_sub"])
        raw = next(c for c in added if c["name"] == "cam02_main_raw")
        self.assertEqual(raw["src"], "rtsp://admin:pw-one@192.0.2.2:554/onvif1")
        encoded = next(c for c in added if c["name"] == "cam02_main")["src"]
        self.assertEqual(encoded, [
            f"rtsp://127.0.0.1:{r.port}/cam02_main_raw?video=h264,h265",
            f"ffmpeg:rtsp://127.0.0.1:{r.port}/cam02_main_raw?audio#audio=aac#raw=-ar 48000 -ac 1",
        ])
        self.assertNotIn("pw-one", "".join(encoded), "the encoder's address never carries the login")
        sd = next(c for c in added if c["name"] == "cam02_live_sd")["src"]
        self.assertEqual(sd, [
            f"rtsp://127.0.0.1:{r.port}/cam02_sub?video=h264,h265",
            f"rtsp://127.0.0.1:{r.port}/cam02_main?audio=aac",
        ])
        self.assertEqual(r.state()["restarts"], 0)
        self.assertTrue(r.state()["running"])

    def test_a_camera_is_removed_and_the_others_are_not_touched(self) -> None:
        r = self.start([self.one, self.two])
        self.assertFalse(r.reconfigure([self.two]))
        self.assertEqual(sorted((c["method"], c["name"]) for c in self.calls()),
                         sorted([("DELETE", "cam01_live_sd"), ("DELETE", "cam01_main"),
                                 ("DELETE", "cam01_main_raw"), ("DELETE", "cam01_sub")]))
        self.assertEqual(self.starts(), 1)

    def test_only_a_changed_source_is_replaced(self) -> None:
        r = self.start([self.one, self.two])
        moved = config.Camera("cam02", "b", "g", "192.0.2.9:80", "main", "c1")
        self.assertFalse(r.reconfigure([self.one, moved]))
        self.assertEqual(sorted((c["method"], c["name"]) for c in self.calls()),
                         sorted([("PUT", "cam02_main_raw"), ("PUT", "cam02_sub")]))
        self.assertFalse(r.reconfigure([self.one, moved]), "nothing changed")
        self.assertEqual(len(self.calls()), 2)
        (self.creds / "c1").write_text("admin:changed\n")   # same camera table, new credential content
        self.assertFalse(r.reconfigure([self.one, moved]))
        # The login-carrying raw sources and the sub sources are replaced; the encoded main sources
        # only read the raw one by loopback address, so they keep their configuration.
        self.assertEqual(sorted(c["name"] for c in self.calls()[2:]),
                         ["cam01_main_raw", "cam01_sub", "cam02_main_raw", "cam02_sub"])
        self.assertEqual(self.starts(), 1)

    def test_a_recording_profile_change_keeps_both_live_sources(self) -> None:
        r = self.start([self.one])
        main = config.Camera("cam01", "a", "g", "192.0.2.1:80", "main", "c1")
        self.assertFalse(r.reconfigure([main]))
        self.assertEqual(self.calls(), [])

    def test_removing_the_last_camera_keeps_the_process_and_a_later_camera_returns(self) -> None:
        r = self.start([self.one])
        self.assertFalse(r.reconfigure([]))
        self.assertEqual(self.starts(), 1)
        self.assertTrue(r.state()["running"])
        self.assertFalse(r.reconfigure([self.two]))
        self.assertEqual(sorted((c["method"], c["name"]) for c in self.calls()),
                         sorted([("DELETE", "cam01_live_sd"), ("DELETE", "cam01_main"),
                                 ("DELETE", "cam01_main_raw"), ("DELETE", "cam01_sub"),
                                 ("PUT", "cam02_live_sd"), ("PUT", "cam02_main"),
                                 ("PUT", "cam02_main_raw"), ("PUT", "cam02_sub")]))
        self.assertEqual(self.starts(), 1)

    def test_a_credential_that_cannot_be_read_removes_only_that_stream(self) -> None:
        r = self.start([self.one, self.two])
        broken = config.Camera("cam02", "b", "g", "192.0.2.2:80", "main", "missing")
        self.assertFalse(r.reconfigure([self.one, broken]))
        self.assertEqual(sorted((c["method"], c["name"]) for c in self.calls()),
                         sorted([("DELETE", "cam02_live_sd"), ("DELETE", "cam02_main"),
                                 ("DELETE", "cam02_main_raw"), ("DELETE", "cam02_sub")]))

    def test_without_a_usable_socket_the_process_restarts(self) -> None:
        far = self.base / ("x" * 120) / "api.sock"   # longer than a Unix socket path may be
        r = self.start([self.one], api_socket=far)
        self.assertIsNone(r.api_socket)
        self.assertFalse(r.api_ready)
        started = json.loads(next(self.record.glob("start-*.json")).read_text())
        self.assertNotIn("unix_listen", started["config"])
        self.assertTrue(r.reconfigure([self.one, self.two]))
        self.assertTrue(wait_for(lambda: self.starts() == 2))
        self.assertIn("cam02_main", json.loads(sorted(self.record.glob("start-*.json"))[-1].read_text())["config"])
        self.assertEqual(r.state()["restarts"], 0, "a reload is not a failure")

    def test_an_api_that_does_not_answer_falls_back_to_a_restart(self) -> None:
        r = self.start([self.one])
        os.unlink(self.socket)   # the child still runs, but nothing can reach its API
        self.assertTrue(r.reconfigure([self.one, self.two]))
        self.assertTrue(wait_for(lambda: self.starts() == 2))
        self.assertEqual([c for c in self.calls() if c["method"] != "GET"], [])

    def test_with_no_camera_and_no_api_the_child_idles_without_raising_an_alert(self) -> None:
        r = self.start([self.one], api_socket=self.base / ("y" * 120) / "api.sock")
        self.assertTrue(r.reconfigure([]))
        self.assertTrue(wait_for(lambda: not r.state()["running"]))
        time.sleep(0.5)
        state = r.state()
        self.assertEqual((state["running"], state["restarts"], state["down_since_utc"]), (False, 0, ""))
        self.assertIsNone(r.down_since)
        self.assertTrue(r.reconfigure([self.two]))
        self.assertTrue(wait_for(lambda: self.starts() == 2 and r.state()["running"]))


if __name__ == "__main__":
    unittest.main()
