"""The service: wiring of restreamer, capture, recording, spool, status and alerts."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_restreamer, storage_stub, synthetic  # noqa: E402
from harness.fake_uploader import FakeUploader  # noqa: E402
from picket_vision import config, service  # noqa: E402
from picket_vision.health_server import _hub_peer  # noqa: E402


def wait_for(predicate, timeout: float = 30.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def configuration(base: Path, mode: str = "all", fallback_after: int = 10, tls: dict | None = None) -> dict:
    tls = tls or {}
    return {
        "schema": 1, "instance_id": "7b0f1c52-9d3e-4f6a-8a21-5c4d3e2f1a09", "node_id": "vision-main",
        "listen": {"address": "127.0.0.1", "port": 8791, "tls_certificate": str(tls.get("cert", "/etc/wp/vision.crt")),
                   "tls_key_credential": "vision-tls-key", "client_ca": str(tls.get("ca", "/etc/wp/ca.crt"))},
        "storage": {"url": "https://127.0.0.1:8790", "instance_id": storage_stub.STORAGE_ID,
                    "node_id": storage_stub.STORAGE_NODE},
        "spool": {"path": str(base / "spool"), "max_bytes": 10**9, "max_age_seconds": 3600,
                  "fallback_after_seconds": fallback_after},
        "cache": {"path": str(base / "cache"), "max_age_seconds": 600},
        "recording": {"mode": mode, "pre_capture_seconds": 0, "post_capture_seconds": 0},
        "camera": [{"id": "cam01", "name": "Test", "onvif": "192.0.2.21:5000", "profile": "main",
                    "restreamer_source": "cam01-main", "credential": "camera-cam01"}],
    }


class Base(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.creds = self.base / "creds"
        self.creds.mkdir()
        (self.creds / "camera-cam01").write_text("admin:s3cr3t\n")
        self.source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=6, fps=10)
        self.fake = FakeUploader()

    def service(self, mode: str = "all", fallback_after: int = 10, **extra) -> service.Service:
        loaded = config.parse(configuration(self.base, mode, fallback_after))
        svc = service.Service(
            loaded, self.base / "state", credentials_dir=self.creds, uploader=self.fake, segment_seconds=2,
            source_for=lambda camera: f"file:{self.source}", **extra)
        return svc

    def run_in_thread(self, svc: service.Service) -> threading.Thread:
        thread = threading.Thread(target=lambda: svc.run(tick_seconds=0.5), daemon=True)
        thread.start()
        self.assertTrue(wait_for(lambda: svc.manager is not None and svc.captures, 10), "the service started")
        return thread

    def finish(self, svc: service.Service, thread: threading.Thread) -> None:
        svc.stop.set()
        thread.join(60)
        self.assertFalse(thread.is_alive(), "the service stopped")


class Running(Base):
    def test_health_snapshot_reads_persisted_status_and_exposes_fallback_state(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0]["fallback_only"] = True
        data["camera"][0].pop("profile")
        svc = service.Service(config.parse(data), self.base / "health-state", credentials_dir=self.creds,
                              uploader=self.fake, source_for=lambda _camera: f"file:{self.source}")
        svc.prepare()
        svc.maintenance()
        health = svc.health_snapshot()
        self.assertTrue(health["ready"])
        self.assertEqual(health["role"], "vision")
        self.assertEqual(health["cameras"][0]["fallback"],
                         {"enabled": True, "sessions": 1, "profile": "sub", "audio_state": "waiting",
                          "state": "waiting"})
        self.assertEqual(health["spool"]["max_bytes"], 10**9)
        svc.shutdown()

    def test_segments_are_kept_uploaded_and_reported_and_shutdown_is_clean(self) -> None:
        binary = fake_restreamer.make(self.base, self.base / "record")
        svc = self.service(restreamer_binary=str(binary))
        thread = self.run_in_thread(svc)
        self.assertTrue(wait_for(lambda: len(self.fake.store) >= 2))
        self.assertTrue(wait_for(lambda: svc.last_tick.get("restreamer", {}).get("running")))
        status = json.loads((self.base / "state" / "status.json").read_text())
        self.assertEqual(status["node_id"], "vision-main")
        self.assertEqual(status["detection"], {"enabled": False, "state": "off"})
        self.assertEqual(status["cameras"]["cam01"]["capture"]["state"], "running")
        self.assertEqual(status["recording"]["fallback_active"], False)
        self.assertTrue(status["restreamer"]["enabled"])
        self.assertNotIn("s3cr3t", json.dumps(status))
        capture = svc.captures["cam01"]
        proc = capture._proc
        self.finish(svc, thread)
        self.assertEqual(capture.health()["state"], "stopped")
        self.assertIsNotNone(proc.poll(), "the capture child is gone")

    def test_fallback_only_capture_waits_for_storage_outage_and_stops_after_overlap(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0]["fallback_only"] = True
        data["camera"][0]["profile"] = "sub"
        loaded = config.parse(data)
        self.fake.online = False
        svc = service.Service(loaded, self.base / "fallback-state", credentials_dir=self.creds,
                              uploader=self.fake, segment_seconds=2,
                              source_for=lambda _camera: f"file:{self.source}")
        svc.prepare()
        svc.start_captures()
        self.assertEqual(svc.captures, {}, "fallback-only cameras stay idle while Storage answers")
        now = svc.clock()
        svc.manager.down_since = now - timedelta(seconds=11)
        svc._sync_fallback_captures(now)
        self.assertIn("cam01", svc.captures)
        capture = svc.captures["cam01"]
        self.assertTrue(wait_for(lambda: capture.health()["state"] == "running"))
        self.assertFalse(capture.settings.require_audio)
        # A capture that is stopped before its first segment closes has nothing to keep.
        self.assertTrue(wait_for(lambda: capture.health()["segments"] >= 1, 60))
        recovered = now + timedelta(seconds=1)
        svc.manager.report_link(True, recovered)
        svc._sync_fallback_captures(recovered)
        self.assertEqual(svc._fallback_status(loaded.cameras[0], recovered)["state"], "draining")
        svc._sync_fallback_captures(recovered + timedelta(seconds=2))
        self.assertNotIn("cam01", svc.captures)
        svc.manager.report_link(False, recovered + timedelta(seconds=3))
        self.assertTrue(wait_for(lambda: bool(svc.manager.spool.items())))
        self.assertEqual(svc.manager.spool.items()[0].metadata["profile"], "sub")
        self.assertEqual(svc._fallback_status(loaded.cameras[0], recovered)["audio_state"], "with_audio")
        svc.shutdown()

    def test_sub_fallback_records_picture_without_sound_and_retries_when_sound_returns(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0].update(fallback_only=True, profile="sub")
        loaded = config.parse(data)
        silent_source = synthetic.make_camera_like_source(self.base / "silent.mkv", seconds=6, audio=False)
        sound_available = {"value": False}
        svc = service.Service(
            loaded, self.base / "audio-fallback-state", credentials_dir=self.creds,
            uploader=self.fake, segment_seconds=1,
            source_for=lambda _camera: f"file:{self.source if sound_available['value'] else silent_source}",
            fallback_picture_source_for=lambda _camera: f"file:{silent_source}",
        )
        svc.prepare()
        now = svc.clock()
        svc.manager.down_since = now - timedelta(seconds=11)
        svc._sync_fallback_captures(now)
        capture = svc.captures["cam01"]
        self.assertTrue(wait_for(lambda: capture.health()["segments"] >= 1))
        self.assertTrue(wait_for(lambda: svc.fallback_audio_state.get("cam01") == "video_only"))
        svc._sync_fallback_captures(svc.clock())
        self.assertEqual(svc.fallback_audio_mode["cam01"], "picture_only")
        self.assertEqual(svc.captures["cam01"].source_url, f"file:{silent_source}")

        sound_available["value"] = True
        svc.fallback_audio_retry_at["cam01"] = svc.clock()
        svc._sync_fallback_captures(svc.clock())
        self.assertEqual(svc.fallback_audio_mode["cam01"], "configured")
        self.assertEqual(svc._fallback_status(loaded.cameras[0], svc.clock())["audio_state"], "retrying")
        self.assertTrue(wait_for(lambda: svc.fallback_audio_state.get("cam01") == "with_audio"))

        svc._note_fallback_audio(loaded.cameras[0], False)  # segment probe observed sound lost mid-run
        svc._sync_fallback_captures(svc.clock())
        self.assertEqual(svc.fallback_audio_mode["cam01"], "picture_only")
        self.assertEqual(svc._fallback_status(loaded.cameras[0], svc.clock())["audio_state"], "video_only")
        self.assertTrue(wait_for(lambda: svc.captures["cam01"].health()["segments"] >= 1))
        svc.shutdown()
        items = sorted(svc.manager.spool.items(), key=lambda item: item.start)
        self.assertGreaterEqual(len(items), 3)
        self.assertTrue(all("video" in [kind for kind, _codec in synthetic.probe(item.path)["streams"]]
                            for item in items))
        gaps = [(right.start - left.end).total_seconds() for left, right in zip(items, items[1:])]
        self.assertLessEqual(max(gaps, default=0.0), 1.5, gaps)

    def test_sound_retries_back_off_and_start_over_once_sound_returns(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0].update(fallback_only=True)
        loaded = config.parse(data)
        svc = service.Service(loaded, self.base / "backoff-state", credentials_dir=self.creds,
                              uploader=self.fake, source_for=lambda _camera: f"file:{self.source}")
        waits = [svc._next_audio_retry("cam01").total_seconds() for _ in range(6)]
        self.assertEqual(waits, [300, 600, 1200, 2400, 3600, 3600])
        svc._note_fallback_audio(loaded.cameras[0], True)
        self.assertEqual(svc._next_audio_retry("cam01").total_seconds(), 300)

    def test_zero_fallback_sessions_disables_fallback_for_the_camera(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0].update(fallback_only=True, fallback_sessions=0)
        loaded = config.parse(data)
        svc = service.Service(loaded, self.base / "disabled-state", credentials_dir=self.creds,
                              uploader=self.fake, source_for=lambda _camera: f"file:{self.source}")
        svc.prepare()
        now = svc.clock()
        svc.manager.down_since = now - timedelta(seconds=11)
        svc._sync_fallback_captures(now)
        self.assertEqual(svc.captures, {})
        self.assertEqual(svc._fallback_status(loaded.cameras[0], now),
                         {"enabled": False, "sessions": 0, "profile": "main", "state": "disabled"})
        svc.shutdown()
        final = json.loads((self.base / "disabled-state" / "status.json").read_text())
        self.assertEqual(final["recording"]["spooled_segments"], 0)
        self.assertEqual(final["recording"]["dropped_by_mode"], 0)
        self.assertEqual(self.fake.store, {})

    def test_fallback_reports_retry_delay_when_capture_fails_without_an_error_string(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0]["fallback_only"] = True
        loaded = config.parse(data)
        svc = service.Service(loaded, self.base / "refused-state", credentials_dir=self.creds,
                              uploader=self.fake, source_for=lambda _camera: f"file:{self.source}")
        svc.prepare()
        svc.manager.down_since = svc.clock() - timedelta(seconds=11)

        class FailedCapture:
            def health(self):
                return {"state": "failed", "last_error": "", "consecutive_failures": 2}

        svc.captures["cam01"] = FailedCapture()
        self.assertEqual(svc._fallback_status(loaded.cameras[0], svc.clock()),
                         {"enabled": True, "sessions": 1, "profile": "main", "audio_state": "waiting",
                          "state": "refused",
                          "retry_after_seconds": 60})
        svc.captures.clear()
        svc.shutdown()


class Activity(Base):
    def test_activity_windows_reach_storage_while_footage_uploads_unfiltered(self) -> None:
        svc = self.service(mode="motion")
        thread = self.run_in_thread(svc)
        now = svc.clock()
        svc.manager.mark_active("cam01", now, now + timedelta(seconds=3), "motion", {"motion_score": 0.5})
        self.assertTrue(wait_for(lambda: len(self.fake.activity) == 1, 15))
        self.assertTrue(wait_for(lambda: len(self.fake.store) >= 2, 30), "motion mode does not filter the upload")
        self.finish(svc, thread)
        self.assertEqual(svc.last_tick["recording"]["activity"]["sent"], 1)
        self.assertEqual(svc.last_tick["recording"]["dropped_by_mode"], 0)


class FallbackAndReturn(Base):
    def test_storage_down_then_back_spools_the_stream_and_drains_it(self) -> None:
        svc = self.service(mode="motion", fallback_after=10)
        self.fake.online = False
        thread = self.run_in_thread(svc)
        svc.manager.ping_interval = 0.5
        self.assertTrue(wait_for(lambda: svc.manager.fallback_active, 40))
        self.assertTrue(wait_for(lambda: any(i.kind == "segment" for i in svc.manager.spool.items()), 20))
        self.assertTrue(wait_for(lambda: "storage-unreachable" in svc.last_tick.get("open_alerts", []), 10))
        self.assertEqual(self.fake.store, {})
        self.fake.online = True
        self.assertTrue(wait_for(lambda: not svc.manager.fallback_active, 20))
        self.assertTrue(wait_for(lambda: len(self.fake.store) >= 1 and not svc.manager.spool.items(), 30))
        self.assertTrue(all(kind == "segment" for _, _, kind in self.fake.store.values()))
        self.assertTrue(wait_for(lambda: "storage-unreachable" not in svc.last_tick.get("open_alerts", []), 10))
        self.finish(svc, thread)


class RestartResume(Base):
    def test_footage_spooled_before_a_restart_is_delivered_after_it(self) -> None:
        self.fake.online = False
        svc = self.service(mode="all")
        thread = self.run_in_thread(svc)
        self.assertTrue(wait_for(lambda: len(svc.manager.spool.items()) >= 1, 30))
        self.finish(svc, thread)
        waiting = len(svc.manager.spool.items())
        self.assertGreaterEqual(waiting, 1)
        self.assertEqual(self.fake.store, {})
        self.fake.online = True
        again = self.service(mode="all")
        again.prepare()
        self.assertGreaterEqual(len(again.manager.spool.items()), waiting)
        self.assertGreaterEqual(again.manager.drain(), waiting)


class Command(unittest.TestCase):
    def run_main(self, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        return subprocess.run([sys.executable, "-m", "picket_vision.service", *args], env=env,
                              capture_output=True, text=True, timeout=timeout)

    def test_a_bad_configuration_exits_78_without_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "vision.toml"
            bad.write_text('schema = 1\nstorage_password = "hunter2-value"\n')
            result = self.run_main("--config", str(bad), "--state-dir", tmp)
        self.assertEqual(result.returncode, 78)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("hunter2-value", result.stderr)

    def test_hardware_decode_needs_a_device(self) -> None:
        result = self.run_main("--hwaccel", "vaapi")
        self.assertEqual(result.returncode, 78)
        self.assertIn("vaapi-device", result.stderr)

    def test_a_configuration_without_the_storage_node_id_refuses_to_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = configuration(base)
            del data["storage"]["node_id"]
            creds = base / "creds"
            creds.mkdir()
            (creds / "vision-tls-key").write_text("x")
            svc = service.Service(config.parse(data), base / "state", credentials_dir=creds)
            with self.assertRaisesRegex(service.StartRefused, "node_id"):
                svc.prepare()

    def test_a_spool_inside_the_default_cache_directory_refuses_to_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = configuration(base)
            del data["cache"]["path"]
            data["spool"]["path"] = str(base / "state" / "cache" / "spool")
            svc = service.Service(config.parse(data), base / "state", uploader=FakeUploader())
            with self.assertRaisesRegex(service.StartRefused, "must not contain"):
                svc.prepare()

    def test_missing_tls_material_refuses_to_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            toml = base / "vision.toml"
            toml.write_text(_toml(configuration(base)))
            result = self.run_main("--config", str(toml), "--state-dir", str(base / "state"),
                                   "--credentials-dir", str(base), "--restreamer-binary", "none")
        self.assertEqual(result.returncode, 78)
        self.assertIn("refusing to start", result.stderr)

    def test_health_endpoint_accepts_only_a_hub_identity(self) -> None:
        hub = {"subject": ((("organizationalUnitName", "hub"),),),
               "subjectAltName": (("URI", "urn:picket:node:hub:hub-main"),)}
        wrong_role = {"subject": ((("organizationalUnitName", "storage"),),),
                      "subjectAltName": (("URI", "urn:picket:node:hub:hub-main"),)}
        no_identity = {"subject": ((("organizationalUnitName", "hub"),),), "subjectAltName": ()}
        self.assertTrue(_hub_peer(hub))
        self.assertFalse(_hub_peer(wrong_role))
        self.assertFalse(_hub_peer(no_identity))

    def test_sigterm_stops_the_process_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            holder = unittest.TestCase()
            storage_stub.require_openssl(holder)
            pki = storage_stub.make_pki(base / "pki")
            creds = base / "creds"
            creds.mkdir()
            (creds / "vision-tls-key").write_text(pki["client.key"].read_text())
            toml = base / "vision.toml"
            toml.write_text(_toml(configuration(base, tls={"cert": pki["client.crt"], "ca": pki["ca.crt"]})))
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
            proc = subprocess.Popen(
                [sys.executable, "-m", "picket_vision.service", "--config", str(toml), "--state-dir",
                 str(base / "state"), "--credentials-dir", str(creds), "--restreamer-binary", "none",
                 "--tick-seconds", "0.5"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(wait_for(lambda: (base / "state" / "status.json").exists(), 20))
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=40), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                out, err = proc.communicate()
            self.assertIn("ready:", out)
            self.assertNotIn("Traceback", err)


def _toml(data: dict) -> str:
    """Just enough TOML for the shapes used above."""
    def value(v) -> str:
        return json.dumps(v) if not isinstance(v, bool) else str(v).lower()
    lines = ["schema = 1", f'instance_id = "{data["instance_id"]}"', f'node_id = "{data["node_id"]}"']
    for table in ("listen", "storage", "spool", "cache", "recording"):
        lines.append(f"\n[{table}]")
        lines += [f"{k} = {value(v)}" for k, v in data[table].items()]
    for camera in data["camera"]:
        lines.append("\n[[camera]]")
        lines += [f"{k} = {value(v)}" for k, v in camera.items()]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    unittest.main()
