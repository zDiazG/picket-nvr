"""Camera management routes (ADR-0028): create, patch, credentials, probe and test.

The recorder and the stream verification run for real: each camera's loopback source is a
live synthetic RTSP stream (harness.rtsp_live), read by FFmpeg and ffprobe. A camera whose
source is a closed port fails verification, which exercises the rollback.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import socket
import stat
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.fake_camera import FakeCamera  # noqa: E402
from harness.node import NodeFixture  # noqa: E402
from harness.rtsp_live import LiveRtspSource  # noqa: E402
from picket_storage import camera_api, config, portscan, restreamer  # noqa: E402

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
REQUIRE_FFMPEG = os.environ.get("PICKET_REQUIRE_FFMPEG") == "1"
PASSWORD = "s3cr3t:pw/with@odd chars"


def closed_port() -> int:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class CameraApiFixture(unittest.TestCase):
    """A prepared node with the camera routes. cam01 comes from the main file."""

    live = True

    def setUp(self) -> None:
        if self.live and not HAVE_FFMPEG:
            if REQUIRE_FFMPEG:
                self.fail("ffmpeg and ffprobe are required")
            self.skipTest("ffmpeg and ffprobe are not installed")
        self.sources: dict[str, str] = {}
        self.dead = f"rtsp://127.0.0.1:{closed_port()}/none"
        self.node = NodeFixture(self, extra_routes=camera_api.register_camera_routes)
        service = self.node.service
        service.config_path = self.node.base / "storage.toml"
        service.node_context = self.node.context
        service.source_for = lambda camera: self.sources.get(camera.id, self.dead)
        self.addCleanup(self.stop_recorders)
        patcher = mock.patch.object(camera_api, "VERIFY_SECONDS", 8.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        if self.live:
            self.stream = LiveRtspSource(fan_out=True).start()
            self.addCleanup(self.stream.close)

    def stop_recorders(self) -> None:
        for camera_id in list(self.node.service.recorder_stops):
            self.node.service.stop_recorder(camera_id, timeout=30)

    def call(self, method: str, path: str, body: dict | None = None, client: str = "hub"):
        raw = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if raw is not None else {}
        return self.node.call(method, path, client, body=raw, headers=headers, timeout=60)

    def create(self, camera_id: str = "cam02", live: bool = True, **extra):
        if live:
            self.sources[camera_id] = self.stream.url
        body = {"id": camera_id, "name": "Yard", "address": "192.0.2.22:80",
                "login": {"username": "admin", "password": PASSWORD}, **extra}
        return self.call("POST", "/v1/cameras", body)

    @property
    def managed(self) -> Path:
        return self.node.service.managed_dir / "90-ui.toml"

    def credential(self, name: str) -> Path:
        return self.node.service.managed_credentials_dir / name


class Create(CameraApiFixture):
    def test_create_writes_a_private_credential_starts_the_recorder_and_verifies(self) -> None:
        status, _r, body = self.create()
        self.assertEqual(status, 201, body)
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertNotIn("admin", json.dumps(body))
        self.assertNotIn("192.0.2.22", json.dumps(body))
        self.assertEqual(body["camera"], {"id": "cam02", "name": "Yard", "profile": "sub", "vendor": "generic",
                                          "ptz_profile": "standard", "managed": True, "credential_set": True,
                                          "capabilities": {"ptz": False, "zoom": False, "presets": False}})
        self.assertEqual(body["applied"], {"changed": True, "recorder_restarted": True,
                                           "restreamer_restarted": False, "verified": True,
                                           "effective": "new_segments"})
        path = self.credential("camera-cam02")
        info = path.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(path.read_text(), f"admin:{PASSWORD}\n")
        text = self.managed.read_text()
        self.assertIn('id = "cam02"', text)
        self.assertIn('onvif = "192.0.2.22:80"', text)
        self.assertIn('profile = "sub"', text)
        self.assertNotIn(PASSWORD, text)
        # The running node and a fresh load agree.
        loaded = config.load(self.node.service.config_path, managed_dir=self.node.service.managed_dir)
        self.assertEqual([c.id for c in loaded.cameras], ["cam01", "cam02"])
        self.assertEqual([c.id for c in self.node.context.config.cameras], ["cam01", "cam02"])
        thread = self.node.service.recorder_threads["cam02"]
        self.assertTrue(thread.is_alive())
        deadline = time.monotonic() + 15
        while self.stream.sessions < 2 and time.monotonic() < deadline:   # verifier, then the recorder
            time.sleep(0.2)
        self.assertGreaterEqual(self.stream.sessions, 2)
        status, _r, listing = self.call("GET", "/v1/cameras")
        self.assertEqual(status, 200)
        self.assertEqual([(c["id"], c["managed"], c["credential_set"]) for c in listing["cameras"]],
                         [("cam01", False, False), ("cam02", True, True)])

    def test_a_stream_that_fails_verification_is_rolled_back(self) -> None:
        status, _r, body = self.create(live=False, profile="main")
        self.assertEqual(status, 422, body)
        self.assertEqual(body["code"], "stream_test_failed")
        self.assertTrue(body["rolled_back"])
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertFalse(self.managed.exists())
        self.assertFalse(self.credential("camera-cam02").exists())
        self.assertEqual([c.id for c in self.node.service.config.cameras], ["cam01"])
        self.assertNotIn("cam02", self.node.service.recorder_threads)

    def test_a_bare_host_is_refused_with_port_required(self) -> None:
        status, _r, body = self.create(live=False, address="192.0.2.22")
        self.assertEqual((status, body["code"]), (400, "port_required"))
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertFalse(self.managed.exists())
        self.assertFalse(self.credential("camera-cam02").exists())
        self.assertEqual([c.id for c in self.node.service.config.cameras], ["cam01"])

    def test_a_failed_apply_leaves_no_files_behind(self) -> None:
        """When the node cannot take the change, the disk must not keep a camera the node does not run."""
        with mock.patch.object(self.node.service, "apply_cameras", side_effect=RuntimeError("apply broke")):
            status, _r, body = self.create(live=False, verify=False)
        self.assertEqual(status, 500, body)
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertFalse(self.managed.exists())
        self.assertFalse(self.credential("camera-cam02").exists())
        status, _r, body = self.create(live=False, verify=False)   # the lock was released and a retry works
        self.assertEqual(status, 201, body)

    def test_verify_false_keeps_an_offline_camera(self) -> None:
        status, _r, body = self.create(live=False, verify=False)
        self.assertEqual(status, 201, body)
        self.assertFalse(body["applied"]["verified"])
        self.assertIn("cam02", self.node.service.recorder_threads)

    def test_refusals(self) -> None:
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam09", "name": "x", "address": "192.0.2.9:80",
                                                             "login": {"use_login_of": "cam01"}}, client="vision")
        self.assertEqual((status, body["code"]), (403, "forbidden"))
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam01", "name": "x", "address": "192.0.2.9:80",
                                                             "login": {"username": "a", "password": "b"}})
        self.assertEqual((status, body["code"]), (409, "camera_exists"))
        status, _r, body = self.call("POST", "/v1/cameras", {
            "id": "cam09", "name": "x", "address": "192.0.2.9:80",
            "login": {"username": "a", "password": "b", "use_login_of": "cam01"}})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))
        # cam01 exists but its credential file does not, so its login cannot be reused.
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam09", "name": "x", "address": "192.0.2.9:80",
                                                             "login": {"use_login_of": "cam01"}})
        self.assertEqual((status, body["code"]), (422, "unknown_login"))
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam09", "name": "x", "address": "192.0.2.9:80",
                                                             "profile": "high", "login": {"use_login_of": "cam01"}})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam09", "name": "x", "address": "192.0.2.9:80",
                                                             "main_path": "/../x", "login": {"use_login_of": "cam01"}})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))
        self.assertFalse(self.managed.exists())

    def test_one_change_at_a_time(self) -> None:
        self.node.service.cameras_lock.acquire()
        try:
            status, _r, body = self.create()
        finally:
            self.node.service.cameras_lock.release()
        self.assertEqual((status, body["code"]), (409, "change_in_progress"))

    def test_use_login_of_shares_the_other_cameras_credential(self) -> None:
        self.assertEqual(self.create()[0], 201)
        self.sources["cam03"] = self.stream.url
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:8000",
                                                             "profile": "primary", "login": {"use_login_of": "cam02"}})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["camera"]["profile"], "main")
        cameras = {c.id: c for c in self.node.service.config.cameras}
        self.assertEqual(cameras["cam03"].credential, "camera-cam02")
        self.assertFalse(self.credential("camera-cam03").exists())


class Patch(CameraApiFixture):
    def test_the_ptz_profile_is_set_changed_and_validated(self) -> None:
        status, _r, body = self.create(ptz_profile="timed-step-ptz")
        self.assertEqual(status, 201, body)
        self.assertEqual(body["camera"]["ptz_profile"], "timed-step-ptz")
        self.assertIn('ptz_profile = "timed-step-ptz"', self.managed.read_text())
        self.assertEqual(self.node.service.config.cameras[-1].ptz_profile, "timed-step-ptz")
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"ptz_profile": "standard"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["camera"]["ptz_profile"], "standard")
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"ptz_profile": "other"})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))
        status, _r, body = self.create(camera_id="cam03", ptz_profile=5)
        self.assertEqual((status, body["code"]), (400, "invalid_field"))

    def test_a_profile_change_restarts_only_that_camera(self) -> None:
        self.sources["cam01"] = self.stream.url
        self.node.service.start_recorder(self.node.service.config.cameras[0])
        self.assertEqual(self.create()[0], 201)
        cam01_thread = self.node.service.recorder_threads["cam01"]
        cam02_thread = self.node.service.recorder_threads["cam02"]
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"profile": "main"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["camera"]["profile"], "main")
        self.assertTrue(body["applied"]["recorder_restarted"])
        self.assertIs(self.node.service.recorder_threads["cam01"], cam01_thread)
        self.assertTrue(cam01_thread.is_alive())
        self.assertIsNot(self.node.service.recorder_threads["cam02"], cam02_thread)
        self.assertFalse(cam02_thread.is_alive())
        self.assertEqual(self.node.service.recorders["cam02"].profile, "primary")   # sidecar word
        self.assertIn('profile = "main"', self.managed.read_text())

    def test_a_name_change_restarts_nothing(self) -> None:
        self.assertEqual(self.create()[0], 201)
        thread = self.node.service.recorder_threads["cam02"]
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"name": "Back yard"})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["applied"]["recorder_restarted"])
        self.assertIs(self.node.service.recorder_threads["cam02"], thread)
        self.assertEqual(body["camera"]["name"], "Back yard")

    def test_a_bare_host_change_is_refused_and_writes_nothing(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before = self.managed.read_bytes()
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"address": "192.0.2.99"})
        self.assertEqual((status, body["code"]), (400, "port_required"))
        self.assertEqual(self.managed.read_bytes(), before)
        self.assertEqual({c.id: c.onvif for c in self.node.service.config.cameras}["cam02"], "192.0.2.22:80")

    def test_a_bad_address_change_is_rolled_back(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before = self.managed.read_bytes()
        self.sources["cam02"] = self.dead
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02",
                                     {"address": "192.0.2.99:8000", "username": "admin", "password": PASSWORD})
        self.assertEqual((status, body["code"], body["rolled_back"]), (422, "stream_test_failed", True))
        self.assertEqual(self.managed.read_bytes(), before)
        self.assertEqual({c.id: c.onvif for c in self.node.service.config.cameras}["cam02"], "192.0.2.22:80")

    def test_a_main_file_camera_is_copied_and_a_pinned_one_refused(self) -> None:
        status, _r, body = self.call("PATCH", "/v1/cameras/cam01", {"name": "Porch", "verify": False})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["camera"]["managed"])
        text = self.managed.read_text()
        self.assertIn('name = "Porch"', text)
        self.assertIn('credential = "camera-cam01"', text)
        pins = self.node.base / "storage.d"
        pins.mkdir()
        (pins / "99-pin.toml").write_text('[[camera]]\nid = "cam01"\nname = "Pinned"\nvendor = "acme"\n'
                                          'onvif = "192.0.2.21:5000"\nprofile = "sub"\ncredential = "camera-cam01"\n')
        status, _r, body = self.call("PATCH", "/v1/cameras/cam01", {"name": "Again"})
        self.assertEqual((status, body["code"]), (409, "defined_by_operator"))
        self.assertIn("99-pin.toml", body["message"])

    def test_unknown_camera_and_empty_change(self) -> None:
        self.assertEqual(self.call("PATCH", "/v1/cameras/cam77", {"name": "x"})[0], 404)
        status, _r, body = self.call("PATCH", "/v1/cameras/cam01", {"verify": True})
        self.assertEqual((status, body["code"]), (400, "empty_change"))


class AddressLogin(CameraApiFixture):
    """A new host needs its own login. A port or path change keeps the stored one."""

    NEW_HOST = "192.0.2.99:8000"

    def stored(self) -> dict:
        return {c.id: c for c in self.node.service.config.cameras}

    def test_a_host_change_without_a_login_is_refused_and_writes_nothing(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before, credential = self.managed.read_bytes(), self.credential("camera-cam02").read_bytes()
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"address": self.NEW_HOST})
        self.assertEqual((status, body["code"]), (422, "login_required"))
        self.assertEqual(self.managed.read_bytes(), before)
        self.assertEqual(self.credential("camera-cam02").read_bytes(), credential)
        self.assertEqual(self.stored()["cam02"].onvif, "192.0.2.22:80")

    def test_a_host_change_with_a_login_applies_the_address_and_the_login(self) -> None:
        self.assertEqual(self.create()[0], 201)
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02",
                                     {"address": self.NEW_HOST, "username": "ops", "password": "new-pw"})
        self.assertEqual((status, body["applied"]["changed"]), (200, True), body)
        self.assertEqual(self.stored()["cam02"].onvif, self.NEW_HOST)
        self.assertEqual(self.credential("camera-cam02").read_text(), "ops:new-pw\n")
        self.assertIn(f'onvif = "{self.NEW_HOST}"', self.managed.read_text())
        self.assertNotIn("new-pw", self.managed.read_text())

    def test_a_port_change_keeps_the_stored_login(self) -> None:
        self.assertEqual(self.create()[0], 201)
        credential = self.credential("camera-cam02").read_bytes()
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"address": "192.0.2.22:8000"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.stored()["cam02"].onvif, "192.0.2.22:8000")
        self.assertEqual(self.stored()["cam02"].credential, "camera-cam02")
        self.assertEqual(self.credential("camera-cam02").read_bytes(), credential)

    def test_the_host_comparison_ignores_case(self) -> None:
        self.assertEqual(self.create(address="Cam.Example.test:80")[0], 201)
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02", {"address": "cam.example.TEST:8000"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.stored()["cam02"].onvif, "cam.example.TEST:8000")

    def test_use_login_of_reuses_the_other_cameras_login(self) -> None:
        self.assertEqual(self.create()[0], 201)
        self.assertEqual(self.create("cam03")[0], 201)
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02",
                                     {"address": self.NEW_HOST, "use_login_of": "cam03"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.stored()["cam02"].credential, "camera-cam03")
        self.assertEqual(self.stored()["cam02"].onvif, self.NEW_HOST)
        self.assertEqual(self.credential("camera-cam03").read_text(), f"admin:{PASSWORD}\n")

    def test_a_failed_verification_rolls_back_the_address_and_the_login(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before, credential = self.managed.read_bytes(), self.credential("camera-cam02").read_bytes()
        self.sources["cam02"] = self.dead
        status, _r, body = self.call("PATCH", "/v1/cameras/cam02",
                                     {"address": self.NEW_HOST, "username": "ops", "password": "new-pw"})
        self.assertEqual((status, body["code"], body["rolled_back"]), (422, "stream_test_failed", True))
        self.assertEqual(self.managed.read_bytes(), before)
        self.assertEqual(self.credential("camera-cam02").read_bytes(), credential)
        self.assertEqual(self.stored()["cam02"].onvif, "192.0.2.22:80")

    def test_login_refusals_write_nothing(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before = self.managed.read_bytes()
        cases = [
            ({"address": self.NEW_HOST, "username": "ops"}, 400, "invalid_field"),
            ({"address": self.NEW_HOST, "use_login_of": "cam02"}, 400, "invalid_field"),
            ({"address": self.NEW_HOST, "use_login_of": "cam77"}, 422, "unknown_login"),
        ]
        for change, status, code in cases:
            with self.subTest(change=change):
                got, _r, body = self.call("PATCH", "/v1/cameras/cam02", change)
                self.assertEqual((got, body["code"]), (status, code))
                self.assertEqual(self.managed.read_bytes(), before)


class Credentials(CameraApiFixture):
    def test_replacing_a_login_rewrites_the_private_file(self) -> None:
        self.assertEqual(self.create()[0], 201)
        status, _r, body = self.call("PUT", "/v1/cameras/cam02/credentials",
                                     {"username": "viewer", "password": "n3w-pass"})
        self.assertEqual(status, 200, body)
        self.assertNotIn("n3w-pass", json.dumps(body))
        path = self.credential("camera-cam02")
        self.assertEqual(path.read_text(), "viewer:n3w-pass\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertTrue(body["applied"]["recorder_restarted"])

    def test_a_shared_login_is_split_when_replaced(self) -> None:
        self.assertEqual(self.create()[0], 201)
        self.sources["cam03"] = self.stream.url
        self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:80",
                                          "login": {"use_login_of": "cam02"}})
        status, _r, body = self.call("PUT", "/v1/cameras/cam03/credentials", {"username": "u3", "password": "p3"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.credential("camera-cam02").read_text(), f"admin:{PASSWORD}\n")
        self.assertEqual(self.credential("camera-cam03").read_text(), "u3:p3\n")
        self.assertEqual({c.id: c.credential for c in self.node.service.config.cameras}["cam03"], "camera-cam03")

    def test_a_login_that_fails_is_restored(self) -> None:
        self.assertEqual(self.create()[0], 201)
        self.sources["cam02"] = self.dead
        status, _r, body = self.call("PUT", "/v1/cameras/cam02/credentials", {"username": "x", "password": "y"})
        self.assertEqual((status, body["code"]), (422, "stream_test_failed"))
        self.assertEqual(self.credential("camera-cam02").read_text(), f"admin:{PASSWORD}\n")

    def test_replacing_the_owners_login_keeps_the_login_of_cameras_that_share_it(self) -> None:
        """The owner's file is shared through use_login_of: the owner gets a fresh file, the other camera keeps the old login."""
        self.assertEqual(self.create("cam02")[0], 201)
        self.sources["cam03"] = self.stream.url
        self.assertEqual(self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:80",
                                                           "login": {"use_login_of": "cam02"}})[0], 201)
        status, _r, body = self.call("PUT", "/v1/cameras/cam02/credentials", {"username": "owner2", "password": "new-pw"})
        self.assertEqual(status, 200, body)
        cameras = {c.id: c for c in self.node.service.config.cameras}
        self.assertEqual(cameras["cam03"].credential, "camera-cam02")
        self.assertTrue(cameras["cam02"].credential.startswith("camera-cam02-"), cameras["cam02"].credential)
        self.assertEqual(self.credential(cameras["cam02"].credential).read_text(), "owner2:new-pw\n")
        self.assertEqual(self.credential("camera-cam02").read_text(), f"admin:{PASSWORD}\n")
        self.assertNotIn("new-pw", json.dumps(body))

    def test_a_camera_that_switches_to_another_login_removes_its_own_file(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        self.sources["cam03"] = self.stream.url
        self.assertEqual(self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:80",
                                                           "login": {"username": "u3", "password": "p3"}})[0], 201)
        self.assertTrue(self.credential("camera-cam03").exists())
        status, _r, body = self.call("PUT", "/v1/cameras/cam03/credentials", {"use_login_of": "cam02"})
        self.assertEqual(status, 200, body)
        self.assertFalse(self.credential("camera-cam03").exists())
        self.assertEqual(self.credential("camera-cam02").read_text(), f"admin:{PASSWORD}\n")

    def test_a_shared_file_is_removed_when_its_last_user_moves_on(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        self.sources["cam03"] = self.stream.url
        self.assertEqual(self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:80",
                                                           "login": {"use_login_of": "cam02"}})[0], 201)
        self.assertEqual(self.call("PUT", "/v1/cameras/cam02/credentials", {"username": "o2", "password": "p2"})[0], 200)
        self.assertTrue(self.credential("camera-cam02").exists())
        status, _r, body = self.call("PUT", "/v1/cameras/cam03/credentials", {"username": "u3", "password": "p3"})
        self.assertEqual(status, 200, body)
        self.assertFalse(self.credential("camera-cam02").exists())
        self.assertEqual(self.credential("camera-cam03").read_text(), "u3:p3\n")

    def test_a_username_with_a_trailing_line_break_is_refused(self) -> None:
        self.assertEqual(self.create()[0], 201)
        before = self.credential("camera-cam02").read_bytes()
        status, _r, body = self.call("PUT", "/v1/cameras/cam02/credentials", {"username": "viewer\n", "password": "x"})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))
        self.assertEqual(self.credential("camera-cam02").read_bytes(), before)


class CredentialFiles(CameraApiFixture):
    """Which credential files a change deletes: only this node's camera-* names that no camera, ntfy token or
    TLS key uses. The main file names camera-tls as the TLS key and camera-ntfy as the ntfy token."""

    def setUp(self) -> None:
        super().setUp()
        main = self.node.base / "storage.toml"
        text = main.read_text().replace('tls_key_credential = "storage-tls-key"', 'tls_key_credential = "camera-tls"')
        main.write_text(text.replace('token_credential = "ntfy-token"', 'token_credential = "camera-ntfy"'))
        managed = self.node.service.managed_credentials_dir
        managed.mkdir(parents=True, exist_ok=True)
        for name in ("camera-tls", "camera-ntfy", "camera-orphan"):
            (managed / name).write_text("token\n")

    def camera(self, camera_id: str) -> config.Camera:
        return next(c for c in self.node.service.config.cameras if c.id == camera_id)

    def manager(self) -> camera_api.Manager:
        return camera_api.Manager(self.node.context)

    def test_a_successful_change_sweeps_the_orphans_and_keeps_what_the_configuration_names(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        self.assertFalse(self.credential("camera-orphan").exists())
        self.assertTrue(self.credential("camera-tls").exists())
        self.assertTrue(self.credential("camera-ntfy").exists())
        self.assertTrue(self.credential("camera-cam02").exists())

    def test_a_remove_keeps_a_camera_name_that_the_ntfy_token_uses(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        camera = dataclasses.replace(self.camera("cam02"), credential="camera-ntfy")
        result = self.manager().remove(camera, [])
        self.assertFalse(result["credential_removed"])
        self.assertTrue(self.credential("camera-ntfy").exists())
        self.assertFalse(self.credential("camera-cam02").exists(), "the change also sweeps the camera's own file")

    def test_a_remove_never_deletes_a_login_file_of_another_naming(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        legacy = self.credential("legacy-login")
        legacy.write_text("admin:old\n")
        camera = dataclasses.replace(self.camera("cam02"), credential="legacy-login")
        result = self.manager().remove(camera, [])
        self.assertFalse(result["credential_removed"])
        self.assertEqual(legacy.read_text(), "admin:old\n")

    def test_a_retired_credential_is_kept_while_the_tls_key_names_it(self) -> None:
        loaded = config.load(self.node.base / "storage.toml")
        previous = dataclasses.replace(self.camera("cam01"), credential="camera-tls")
        target = dataclasses.replace(previous, credential="camera-other")
        self.manager()._retire_credential(previous, target, loaded)
        self.assertTrue(self.credential("camera-tls").exists())
        previous = dataclasses.replace(previous, credential="camera-orphan")
        self.manager()._retire_credential(previous, target, loaded)
        self.assertFalse(self.credential("camera-orphan").exists())

    def test_a_stream_test_of_a_stored_login_waits_for_no_change(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        body = {"camera_id": "cam02", "address": f"127.0.0.1:{closed_port()}"}
        self.assertTrue(self.node.service.cameras_lock.acquire(blocking=False))
        try:
            status, _r, answer = self.call("POST", "/v1/cameras/test", body)
        finally:
            self.node.service.cameras_lock.release()
        self.assertEqual((status, answer["code"]), (409, "change_in_progress"))
        status, _r, answer = self.call("POST", "/v1/cameras/test", body)
        self.assertEqual(status, 200, answer)


class Probe(CameraApiFixture):
    live = False

    def test_probe_lists_profiles_without_the_login(self) -> None:
        camera = FakeCamera(username="admin", password=PASSWORD)
        self.addCleanup(camera.close)
        status, _r, body = self.call("POST", "/v1/cameras/probe", {
            "address": camera.onvif_address, "login": {"username": "admin", "password": PASSWORD}})
        self.assertEqual(status, 200, body)
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertTrue(body["profiles"])
        self.assertIn("main", body["suggested"])
        self.assertIsInstance(body["ptz"], bool)
        for profile in body["profiles"]:
            self.assertTrue(profile["path"] is None or profile["path"].startswith("/"))

    def test_probe_reports_a_rejected_login(self) -> None:
        camera = FakeCamera(username="admin", password="right")
        self.addCleanup(camera.close)
        status, _r, body = self.call("POST", "/v1/cameras/probe", {
            "address": camera.onvif_address, "login": {"username": "admin", "password": "wrong"}})
        self.assertEqual((status, body["code"]), (422, "camera_auth_failed"))
        self.assertNotIn("wrong", body["message"])

    def test_probe_needs_a_target(self) -> None:
        status, _r, body = self.call("POST", "/v1/cameras/probe", {"address": "192.0.2.9"})
        self.assertEqual((status, body["code"]), (400, "missing_field"))

    def discovery(self, *ports: tuple[int, str]) -> tuple[list[int], object]:
        """Use a fixed table of (port, protocol) for discovery and record every connect."""
        attempts: list[int] = []

        def connect(address, timeout):
            attempts.append(address[1])
            return socket.create_connection(address, timeout)

        table = tuple(portscan.PortSpec(port, protocol, "test port") for port, protocol in ports)
        self.node.context.extra["port_discovery"] = lambda host, port_hint=None: portscan.discover(
            host, port_hint, table=table, connect=connect, answer_timeout=1.0)
        return attempts, table

    def test_a_probe_of_a_bare_host_finds_the_onvif_port_first(self) -> None:
        camera = FakeCamera(username="admin", password=PASSWORD)
        self.addCleanup(camera.close)
        closed = closed_port()
        attempts, table = self.discovery((closed, "rtsp"), (camera.onvif_port, "onvif"))
        status, _r, body = self.call("POST", "/v1/cameras/probe", {
            "address": "127.0.0.1", "login": {"username": "admin", "password": PASSWORD}})
        self.assertEqual(status, 200, body)
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertTrue(body["profiles"])
        self.assertEqual(body["discovery"]["onvif_port"], camera.onvif_port)
        self.assertEqual(body["discovery"]["address"], "127.0.0.1")
        self.assertEqual([p["port"] for p in body["discovery"]["ports"]], [camera.onvif_port])
        self.assertEqual(sorted(attempts), sorted(spec.port for spec in table))   # the table only, no range

    def test_a_bare_host_without_an_onvif_port_is_422(self) -> None:
        attempts, table = self.discovery((closed_port(), "onvif"), (closed_port(), "http"))
        status, _r, body = self.call("POST", "/v1/cameras/probe", {
            "address": "127.0.0.1", "login": {"username": "admin", "password": PASSWORD}})
        self.assertEqual((status, body["code"]), (422, "onvif_port_not_found"))
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertEqual(len(attempts), len(table))

    def test_a_host_with_a_port_is_probed_without_discovery(self) -> None:
        attempts, _table = self.discovery((closed_port(), "onvif"))
        camera = FakeCamera(username="admin", password=PASSWORD)
        self.addCleanup(camera.close)
        status, _r, body = self.call("POST", "/v1/cameras/probe", {
            "address": camera.onvif_address, "login": {"username": "admin", "password": PASSWORD}})
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["discovery"])
        self.assertEqual(attempts, [])

    def test_discover_route_lists_the_ports_of_one_host_for_the_hub_only(self) -> None:
        attempts, table = self.discovery((closed_port(), "rtsp"), (closed_port(), "onvif"))
        status, _r, body = self.call("POST", "/v1/cameras/discover", {"address": "127.0.0.1"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"address": "127.0.0.1", "onvif_port": None, "ports": []})
        self.assertEqual(sorted(attempts), sorted(spec.port for spec in table))
        status, _r, body = self.call("POST", "/v1/cameras/discover", {"address": "127.0.0.1"}, client="vision")
        self.assertEqual((status, body["code"]), (403, "forbidden"))
        status, _r, body = self.call("POST", "/v1/cameras/discover", {"host": "127.0.0.1"})
        self.assertEqual((status, body["code"]), (400, "unknown_field"))
        status, _r, body = self.call("POST", "/v1/cameras/discover", {"address": "127.0.0.1/24"})
        self.assertEqual((status, body["code"]), (400, "invalid_field"))


class StreamTest(CameraApiFixture):
    def test_a_configured_camera_is_read_from_its_loopback_stream(self) -> None:
        self.sources["cam01"] = self.stream.url
        status, _r, body = self.call("POST", "/v1/cameras/test", {"camera_id": "cam01", "seconds": 2})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["mode"], "restreamer")
        self.assertEqual((body["codec"], body["width"], body["height"]), ("h264", 320, 240))
        self.assertIsNone(body["audio"])

    def test_a_bare_host_is_refused_so_no_default_port_is_guessed(self) -> None:
        status, _r, body = self.call("POST", "/v1/cameras/test", {
            "address": "192.0.2.9", "login": {"username": "admin", "password": "x"}, "seconds": 1})
        self.assertEqual((status, body["code"]), (400, "port_required"))

    def test_an_unreadable_stream_is_a_result_not_an_error(self) -> None:
        status, _r, body = self.call("POST", "/v1/cameras/test", {"camera_id": "cam01", "seconds": 1})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        self.assertEqual(body["failure"]["code"], "stream_unreadable")


class Aliases(unittest.TestCase):
    def test_profile_aliases_map_to_canonical_names(self) -> None:
        for alias, canonical in (("primary", "main"), ("secondary", "sub"), ("main", "main"), ("sub", "sub")):
            camera = config.Camera("cam01", "x", "generic", "192.0.2.1:80", alias, "c")
            self.assertEqual(camera.profile, canonical)
        self.assertEqual(restreamer.stream_name(config.Camera("cam01", "x", "g", "h:1", "primary", "c")), "cam01_main")
        self.assertIsNone(config.canonical_profile("high"))

    def test_the_managed_drop_in_applies_after_an_operator_file_of_the_same_name(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a.d").mkdir()
            (base / "m").mkdir()
            for path in (base / "a.d" / "90-ui.toml", base / "m" / "90-ui.toml", base / "a.d" / "99-pin.toml",
                         base / "a.d" / "10-x.toml"):
                path.write_text("")
            order = config.dropin_files(base / "main.toml", base / "a.d", base / "m")
            self.assertEqual([(p.parent.name, p.name) for p in order],
                             [("a.d", "10-x.toml"), ("a.d", "90-ui.toml"), ("m", "90-ui.toml"), ("a.d", "99-pin.toml")])


class RestreamerReload(unittest.TestCase):
    def test_reconfigure_restarts_the_child_without_counting_a_failure(self) -> None:
        import tempfile
        from harness import fake_restreamer
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            record = base / "record"
            record.mkdir()
            creds = base / "creds"
            creds.mkdir()
            (creds / "c1").write_text("admin:pw\n")
            fake = fake_restreamer.make(base, record)
            one = config.Camera("cam01", "a", "g", "192.0.2.1:80", "sub", "c1")
            two = config.Camera("cam02", "b", "g", "192.0.2.2:80", "main", "c1")
            r = restreamer.Restreamer(binary=str(fake), state_dir=base / "state", cameras=[one],
                                      credentials_dir=[base / "none", creds], backoff_start=0.05, stable_after=0.2)
            r.start()
            try:
                deadline = time.monotonic() + 10
                while not list(record.glob("start-*.json")) and time.monotonic() < deadline:
                    time.sleep(0.05)
                r.reconfigure([one, two])
                while len(list(record.glob("start-*.json"))) < 2 and time.monotonic() < deadline:
                    time.sleep(0.05)
                starts = sorted(record.glob("start-*.json"))
                self.assertEqual(len(starts), 2)
                config_text = json.loads(starts[-1].read_text())["config"]
                self.assertIn("cam02_main", config_text)
                self.assertEqual(r.state()["restarts"], 0)
            finally:
                r.stop()


class Delete(CameraApiFixture):
    """DELETE /v1/cameras/{camera}: the managed entry, the recorder and the credential go;
    recorded media stays."""

    def publish_media(self, camera_id: str) -> Path:
        from datetime import datetime, timedelta, timezone
        from harness.node import sidecar
        # Recent media: retention removes continuous footage older than its limit, and this test
        # checks that DELETE keeps the footage, not what retention does with old footage.
        start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
        row = sidecar(camera_id, "7c0a8e1e-2f5a-4b49-9a1b-5d1e0c3f6a21", start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      (start + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        path = self.node.media / row["relative_path"]
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x" * 10)
        self.node.service.index.add_sidecar(row)
        return path

    def test_delete_removes_the_camera_stops_its_recorder_and_keeps_the_media(self) -> None:
        self.assertEqual(self.create()[0], 201)
        media = self.publish_media("cam02")
        service = self.node.service
        service.emergency = type("E", (), {"cameras": {}, "ptz": type("P", (), {"targets": {"cam02": 1, "cam01": 2}})()})()
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"camera_id": "cam02", "removed": True, "recorder_stopped": True,
                                "restreamer_restarted": False, "credential_removed": True, "media": "retained"})
        self.assertFalse(self.managed.exists(), "the last managed camera leaves no empty drop-in")
        self.assertFalse(self.credential("camera-cam02").exists())
        self.assertNotIn("cam02", service.recorder_threads)
        self.assertEqual([c.id for c in service.config.cameras], ["cam01"])
        self.assertEqual([c.id for c in config.load(service.config_path, managed_dir=service.managed_dir).cameras],
                         ["cam01"])
        self.assertEqual(service.emergency.ptz.targets, {"cam01": 2})
        self.assertTrue(media.exists())
        self.assertEqual(service.index.media_entry("7c0a8e1e-2f5a-4b49-9a1b-5d1e0c3f6a21")[3], "verified")
        status, _r, listing = self.call("GET", "/v1/cameras")
        self.assertEqual([c["id"] for c in listing["cameras"]], ["cam01"])
        # Retention leaves the footage alone while it is inside the limits.
        service.maintenance()
        self.assertTrue(media.exists())
        status, _r, again = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual((status, again["code"]), (404, "not_found"))

    def test_other_managed_cameras_stay(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        self.assertEqual(self.create("cam03")[0], 201)
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual(status, 200, body)
        text = self.managed.read_text()
        self.assertIn('id = "cam03"', text)
        self.assertNotIn('id = "cam02"', text)
        self.assertTrue(self.credential("camera-cam03").exists())
        self.assertTrue(self.node.service.recorder_threads["cam03"].is_alive())
        self.assertTrue(self.managed.with_name("90-ui.toml.prev").exists())

    def test_a_credential_another_camera_uses_is_kept_until_the_last_user_goes(self) -> None:
        self.assertEqual(self.create("cam02")[0], 201)
        self.sources["cam03"] = self.stream.url
        status, _r, body = self.call("POST", "/v1/cameras", {"id": "cam03", "name": "Gate", "address": "192.0.2.23:80",
                                                              "login": {"use_login_of": "cam02"}})
        self.assertEqual(status, 201, body)
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual((status, body["credential_removed"]), (200, False))
        self.assertTrue(self.credential("camera-cam02").exists())
        status, _r, body = self.call("DELETE", "/v1/cameras/cam03")
        self.assertEqual((status, body["credential_removed"]), (200, True))
        self.assertFalse(self.credential("camera-cam02").exists())

    def test_a_camera_of_the_main_file_cannot_be_removed(self) -> None:
        status, _r, body = self.call("DELETE", "/v1/cameras/cam01")
        self.assertEqual((status, body["code"]), (409, "defined_by_main_file"))
        self.assertFalse(self.managed.exists())
        self.assertEqual([c.id for c in self.node.service.config.cameras], ["cam01"])
        # Changing it copies it into the drop-in; removing the copy would bring the main file back.
        status, _r, body = self.call("PATCH", "/v1/cameras/cam01", {"name": "Door", "verify": False})
        self.assertEqual(status, 200, body)
        before = self.managed.read_bytes()
        status, _r, body = self.call("DELETE", "/v1/cameras/cam01")
        self.assertEqual((status, body["code"]), (409, "defined_by_main_file"))
        self.assertEqual(self.managed.read_bytes(), before)

    def test_a_camera_pinned_by_the_operator_is_refused(self) -> None:
        self.assertEqual(self.create()[0], 201)
        dropins = self.node.service.config_path.with_suffix(".d")
        dropins.mkdir()
        (dropins / "99-pin.toml").write_text(
            '[[camera]]\nid = "cam02"\nname = "Pinned"\nvendor = "generic"\nonvif = "192.0.2.22:80"\n'
            'profile = "sub"\ncredential = "camera-cam02"\n')
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual((status, body["code"]), (409, "defined_by_operator"))
        self.assertTrue(self.credential("camera-cam02").exists())

    def test_only_the_hub_may_remove_and_the_identifier_is_checked(self) -> None:
        self.assertEqual(self.create()[0], 201)
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02", client="vision")
        self.assertEqual((status, body["code"]), (403, "forbidden"))
        status, _r, body = self.call("DELETE", "/v1/cameras/NOPE")
        self.assertEqual((status, body["code"]), (400, "invalid_identifier"))
        self.assertTrue(self.managed.exists())


class WithRestreamerApi(CameraApiFixture):
    """Create and remove through the restreamer's control API: no restart (ADR-0029)."""

    def setUp(self) -> None:
        super().setUp()
        from harness import fake_restreamer
        service = self.node.service
        self.record = self.node.base / "record"
        creds = self.node.base / "creds"
        creds.mkdir()
        (creds / "camera-cam01").write_text("admin:pw\n")
        service.credentials_dir = creds
        fake = fake_restreamer.make(self.node.base, self.record)
        service.restreamer_binary = str(fake)
        service.start_restreamer()
        self.addCleanup(service.restreamer.stop)
        deadline = time.monotonic() + 10
        while not service.restreamer.api_ready and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(service.restreamer.api_ready)

    def calls(self) -> list[tuple[str, str]]:
        path = self.record / "api.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [(r["method"], r["name"]) for r in rows]

    def test_create_and_delete_leave_the_restreamer_running(self) -> None:
        status, _r, body = self.create()
        self.assertEqual(status, 201, body)
        self.assertFalse(body["applied"]["restreamer_restarted"])
        self.assertEqual(self.calls(), [("PUT", "cam02_live_sd"), ("PUT", "cam02_main"),
                                        ("PUT", "cam02_main_raw"), ("PUT", "cam02_sub")])
        status, _r, body = self.call("DELETE", "/v1/cameras/cam02")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["restreamer_restarted"])
        self.assertEqual(self.calls(), [("PUT", "cam02_live_sd"), ("PUT", "cam02_main"),
                                        ("PUT", "cam02_main_raw"), ("PUT", "cam02_sub"),
                                        ("DELETE", "cam02_live_sd"), ("DELETE", "cam02_main"),
                                        ("DELETE", "cam02_main_raw"), ("DELETE", "cam02_sub")])
        self.assertEqual(len(list(self.record.glob("start-*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
