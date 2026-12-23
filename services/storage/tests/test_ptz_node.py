"""PTZ for the hub (ADR-0030): ``/v1/ptz/{camera}`` over mutual TLS against the fake ONVIF camera.

The fake camera logs every PTZ operation it receives, so each test asserts what the camera
was (or was not) sent, not only what the node answered.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import unittest
import unittest.mock
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.fake_camera import FakeCamera, Faults  # noqa: E402
from harness.node import NodeFixture  # noqa: E402
from picket_storage import camera_api, ptz_node  # noqa: E402

USER, SECRET = "admin", "s3cr3t-pass'word"
COMMAND = "0b8f6c1e-5f0a-4d6e-9a53-2f6c1d9d4a{:02d}"


def wait_for(predicate, timeout: float = 4.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class PtzCase(unittest.TestCase):
    vendor = "generic"
    ptz_profile: str | None = None

    def build(self, **faults) -> FakeCamera:
        """A node whose only camera is the fake; the node is probed once, synchronously."""
        self.camera = FakeCamera(Faults(**faults), username=USER, password=SECRET)
        self.addCleanup(self.camera.close)
        text = (f'[[camera]]\nid = "cam01"\nname = "Gate"\nvendor = "{self.vendor}"\n'
                + (f'ptz_profile = "{self.ptz_profile}"\n' if self.ptz_profile else "") +
                f'onvif = "{self.camera.onvif_address}"\nprofile = "main"\ncredential = "camera-cam01"\n')
        self.node = NodeFixture(self, cameras_text=text, extra_routes=self.routes)
        service = self.node.service
        service.managed_credentials_dir.mkdir(parents=True, exist_ok=True)
        (service.managed_credentials_dir / "camera-cam01").write_text(f"{USER}:{SECRET}\n")
        self.audit: list[tuple] = []
        self.ptz = ptz_node.PtzNode(service, lambda *row: self.audit.append(row))
        self.addCleanup(self.ptz.close)
        service.ptz_node = self.ptz
        self._lease_id = str(uuid.uuid4())
        self._sequence = 0
        self._lease_started = False
        self._lease_lock = threading.Lock()
        return self.camera

    @staticmethod
    def routes(router) -> None:
        ptz_node.register_ptz_routes(router)
        camera_api.register_camera_routes(router)

    def probe(self) -> None:
        self.ptz.probe_due()

    def send(self, body, client: str = "hub", camera: str = "cam01"):
        if client == "hub" and camera == "cam01" and isinstance(body, dict) and "lease_id" not in body:
            with self._lease_lock:
                if not self._lease_started:
                    first_stop = {"command_id": str(uuid.uuid4()), "lease_id": self._lease_id,
                                  "sequence": 1, "action": "stop"}
                    status, _, _ = self.node.call("POST", "/v1/ptz/cam01", client,
                                                  body=json.dumps(first_stop).encode(),
                                                  headers={"Content-Type": "application/json"})
                    if status == 202:
                        self._lease_started = True
                        self._sequence = 1
                        self.camera.ptz_log.clear()
                        self.audit.clear()
                self._sequence += 1
                body = {**body, "lease_id": self._lease_id, "sequence": self._sequence}
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.node.call("POST", f"/v1/ptz/{camera}", client, body=raw,
                              headers={"Content-Type": "application/json"})

    def move(self, number: int = 1, **fields):
        return self.send({"command_id": COMMAND.format(number), "action": "move", "duration_ms": 300, **fields})

    def log(self, name: str) -> list[tuple]:
        return [entry for entry in self.camera.ptz_log if entry[0] == name]

    def audit_details(self) -> list[str]:
        return [row[3] for row in self.audit if row[0] == "ptz"]


class Capabilities(PtzCase):
    def test_nothing_is_reported_or_sent_before_the_probe_has_run(self) -> None:
        self.build(onvif_zoom=True)
        status, _, body = self.node.call("GET", "/v1/ptz/cam01/capabilities", "hub")
        self.assertEqual((status, body), (200, {"camera_id": "cam01", "probed": False, "ptz": False, "zoom": False,
                                                 "presets": False, "max_duration_ms": 5000}))
        status, response, body = self.move(pan=0.5)
        self.assertEqual((status, body["code"], response.getheader("Retry-After")), (503, "ptz_unavailable", "5"))
        self.assertEqual(self.camera.ptz_log, [])

    def test_the_probe_reports_what_the_camera_advertises(self) -> None:
        self.build(onvif_zoom=True)
        self.probe()
        status, _, body = self.node.call("GET", "/v1/ptz/cam01/capabilities", "hub")
        self.assertEqual((status, body), (200, {"camera_id": "cam01", "probed": True, "ptz": True, "zoom": True,
                                                 "presets": True, "max_duration_ms": 5000}))
        _, _, listing = self.node.call("GET", "/v1/cameras", "hub")
        self.assertEqual(listing["cameras"][0]["capabilities"], {"ptz": True, "zoom": True, "presets": True})

    def test_zoom_and_presets_are_false_when_the_camera_does_not_say_otherwise(self) -> None:
        self.build(onvif_missing=frozenset({"GetPresets"}))
        self.probe()
        _, _, body = self.node.call("GET", "/v1/ptz/cam01/capabilities", "hub")
        self.assertEqual((body["ptz"], body["zoom"], body["presets"]), (True, False, False))
        _, _, listing = self.node.call("GET", "/v1/cameras", "hub")
        self.assertEqual(listing["cameras"][0]["capabilities"], {"ptz": True, "zoom": False, "presets": False})

    def test_a_camera_without_a_ptz_service_answers_but_cannot_move(self) -> None:
        self.build(onvif_ptz=False, onvif_ptz_profiles=False)
        self.probe()
        _, _, body = self.node.call("GET", "/v1/ptz/cam01/capabilities", "hub")
        self.assertEqual((body["probed"], body["ptz"]), (True, False))
        status, _, error = self.move(pan=0.5)
        self.assertEqual((status, error["code"]), (409, "ptz_unsupported"))
        self.assertEqual(self.camera.ptz_log, [])

    def test_a_camera_that_does_not_answer_is_unavailable_and_probed_again_later(self) -> None:
        self.build(mode="offline")
        now = [1000.0]
        self.ptz.clock = lambda: now[0]
        self.ptz.retry_failed = 60.0
        self.assertEqual(self.ptz.probe_due(), ["cam01"])
        self.assertEqual(self.ptz.probe_due(), [], "a failed probe waits for its retry time")
        now[0] += 61
        self.assertEqual(self.ptz.probe_due(), ["cam01"])
        _, _, body = self.node.call("GET", "/v1/ptz/cam01/capabilities", "hub")
        self.assertFalse(body["probed"])
        status, _, error = self.move(pan=0.5)
        self.assertEqual((status, error["code"]), (503, "ptz_unavailable"))

    def test_a_request_brings_the_retry_forward(self) -> None:
        self.build()
        now = [1000.0]
        self.ptz.clock = lambda: now[0]
        self.camera.faults.mode = "auth_failure"
        self.probe()
        self.assertEqual(self.ptz.status("cam01").outcome, ptz_node.FAILED)
        self.assertEqual(self.ptz.probe_due(), [])
        self.camera.faults.mode = "ok"
        now[0] += 6    # past REQUEST_REPROBE_SECONDS, well before the minute
        self.move(pan=0.5)
        self.assertEqual(self.ptz.probe_due(), ["cam01"])
        self.assertEqual(self.ptz.status("cam01").outcome, ptz_node.READY)

    def test_forgetting_a_moving_camera_stops_it_and_an_idle_one_is_not_touched(self) -> None:
        self.build()
        self.probe()
        self.ptz.forget(["cam01"])
        self.assertEqual(self.camera.ptz_log, [], "an idle camera needs no stop")
        self.probe()
        self.send({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 5000})
        self.ptz.forget(["cam01"])
        self.assertEqual(len(self.log("Stop")), 1)
        time.sleep(0.3)
        self.assertEqual(len(self.log("Stop")), 1)

    def test_a_changed_camera_is_probed_again(self) -> None:
        self.build()
        self.probe()
        self.assertEqual(self.ptz.probe_due(), [])
        self.ptz.forget(["cam01"])
        self.assertEqual(self.ptz.capabilities("cam01"), {"ptz": False, "zoom": False, "presets": False})
        self.assertNotIn("cam01", self.ptz.controller.targets)
        self.assertEqual(self.ptz.probe_due(), ["cam01"])
        self.assertTrue(self.ptz.capabilities("cam01")["ptz"])


class Access(PtzCase):
    def test_only_the_hub_role_may_call_the_routes(self) -> None:
        self.build()
        self.probe()
        for client in ("vision", "vision2"):
            for method, path, body in (("POST", "/v1/ptz/cam01", json.dumps({"command_id": COMMAND.format(1),
                                                                          "action": "stop"}).encode()),
                                       ("GET", "/v1/ptz/cam01/capabilities", None),
                                       ("GET", "/v1/ptz/cam01/presets", None)):
                with self.subTest(client=client, path=path):
                    status, _, error = self.node.call(method, path, client, body=body)
                    self.assertEqual((status, error["code"]), (403, "forbidden"))
        self.assertEqual(self.camera.ptz_log, [])

    def test_an_unknown_camera_is_404(self) -> None:
        self.build()
        self.probe()
        missing_camera_stop = {"command_id": COMMAND.format(1), "lease_id": str(uuid.uuid4()),
                               "sequence": 1, "action": "stop"}
        self.assertEqual(self.send(missing_camera_stop, camera="cam99")[0], 404)
        self.assertEqual(self.node.call("GET", "/v1/ptz/cam99/capabilities", "hub")[0], 404)
        self.assertEqual(self.node.call("GET", "/v1/ptz/cam99/presets", "hub")[0], 404)


class Moves(PtzCase):
    def setUp(self) -> None:
        self.build(onvif_zoom=True)
        self.probe()

    def test_a_move_is_sent_with_its_timeout_and_ends_by_itself(self) -> None:
        status, _, body = self.move(pan=0.5, tilt=-0.25)
        self.assertEqual((status, body), (202, {"command_id": COMMAND.format(1), "outcome": "accepted"}))
        move = self.log("ContinuousMove")
        self.assertEqual(len(move), 1)
        _, token, x, y, z, timeout = move[0]
        self.assertEqual((x, y, z, timeout), (0.5, -0.25, 0.0, "PT0.3S"))
        self.assertEqual(self.log("Stop"), [], "the node stops the camera when the time is up, not before")
        self.assertTrue(wait_for(lambda: self.log("Stop")), "no stop was sent at the end of the move")
        self.assertTrue(wait_for(lambda: any("stop-timeout" in d for d in self.audit_details())))
        self.assertEqual(self.log("Stop")[0][1], token)

    def test_a_stop_ends_the_move_at_once_and_the_timer_does_not_stop_again(self) -> None:
        self.send({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 800})
        status, _, body = self.send({"command_id": COMMAND.format(2), "action": "stop"})
        self.assertEqual((status, body["outcome"]), (202, "accepted"))
        self.assertEqual(len(self.log("Stop")), 1)
        time.sleep(1.2)
        self.assertEqual(len(self.log("Stop")), 1, "the cancelled timer must not stop a second time")

    def test_a_newer_move_replaces_the_running_one_and_only_the_last_is_stopped_by_timer(self) -> None:
        self.send({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 600})
        time.sleep(0.2)
        self.send({"command_id": COMMAND.format(2), "action": "move", "tilt": 1, "duration_ms": 600})
        self.assertEqual(len(self.log("ContinuousMove")), 2)
        self.assertTrue(wait_for(lambda: self.log("Stop"), 3.0))
        time.sleep(0.9)
        self.assertEqual(len(self.log("Stop")), 1, "the replaced move's timer must be cancelled")
        # The stop comes about 0.6 s after the second move, not after the first.
        self.assertTrue(any("stop-timeout" in d for d in self.audit_details()))

    def test_a_repeated_command_id_is_not_run_again(self) -> None:
        first = self.move(pan=0.5)
        again = self.move(pan=0.5)
        self.assertEqual((first[0], first[2]["outcome"]), (202, "accepted"))
        self.assertEqual((again[0], again[2]["outcome"]), (202, "duplicate"))
        self.assertEqual(len(self.log("ContinuousMove")), 1)


class LeaseOrdering(PtzCase):
    def setUp(self) -> None:
        self.build(onvif_zoom=True)
        self.probe()

    def command(self, number: int, lease: str, sequence: int, action: str, **fields):
        return {"command_id": COMMAND.format(number), "lease_id": lease,
                "sequence": sequence, "action": action, **fields}

    def test_new_lease_stop_retires_old_lease_before_delayed_move_or_stop(self) -> None:
        old, new = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertEqual(self.send(self.command(1, old, 1, "stop"))[0], 202)
        self.assertEqual(self.send(self.command(2, old, 2, "move", pan=0.5, duration_ms=1000))[0], 202)
        self.assertEqual(self.send(self.command(3, new, 1, "stop"))[0], 202)

        for stale in (self.command(4, old, 3, "move", pan=0.7, duration_ms=1000),
                      self.command(5, old, 4, "stop"),
                      self.command(6, old, 5, "move", tilt=0.5, duration_ms=1000)):
            with self.subTest(action=stale["action"], sequence=stale["sequence"]):
                status, _, error = self.send(stale)
                self.assertEqual((status, error["code"]), (409, "ptz_control_superseded"))
        self.assertEqual(len(self.log("ContinuousMove")), 1)
        self.assertEqual(len(self.log("Stop")), 1, "only the takeover of a moving camera stops it")

    def test_taking_control_of_an_idle_camera_sends_it_nothing(self) -> None:
        # Some firmware drops a move sent right after a stop, which would be the user's first press.
        lease = str(uuid.uuid4())
        self.assertEqual(self.send(self.command(1, lease, 1, "stop"))[0], 202)
        self.assertEqual(self.camera.ptz_log, [])
        self.assertEqual(self.send(self.command(2, lease, 2, "move", pan=0.5, duration_ms=300))[0], 202)
        self.assertEqual(len(self.log("ContinuousMove")), 1)
        self.assertEqual(self.send(self.command(3, lease, 3, "stop"))[0], 202)
        self.assertEqual(len(self.log("Stop")), 1, "a stop inside the lease always reaches the camera")

    def test_new_lease_must_start_with_stop_and_old_sequence_is_rejected(self) -> None:
        lease = str(uuid.uuid4())
        status, _, error = self.send(self.command(1, lease, 1, "move", pan=0.5, duration_ms=300))
        self.assertEqual((status, error["code"]), (409, "ptz_control_expired"))
        self.assertEqual(self.send(self.command(2, lease, 1, "stop"))[0], 202)
        self.assertEqual(self.send(self.command(3, lease, 3, "move", pan=0.5, duration_ms=300))[0], 202)
        status, _, error = self.send(self.command(4, lease, 2, "stop"))
        self.assertEqual((status, error["code"]), (409, "stale_ptz_command"))
        self.assertEqual(len(self.log("ContinuousMove")), 1)

    def test_a_refused_command_may_be_sent_again_with_its_id(self) -> None:
        self.assertEqual(self.move(pan=5)[0], 400)
        self.assertEqual(self.move(pan=0.5)[2]["outcome"], "accepted")

    def test_zoom_is_sent_when_the_camera_has_it(self) -> None:
        status, _, _ = self.move(zoom=0.5)
        self.assertEqual(status, 202)
        self.assertEqual(self.log("ContinuousMove")[0][2:5], (0.0, 0.0, 0.5))

    def test_invalid_commands_never_reach_the_camera(self) -> None:
        cases = [
            ({"action": "move", "pan": 0.5, "duration_ms": 300}, "invalid_field"),                         # no id
            ({"command_id": "nope", "action": "stop"}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "spin"}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 2, "duration_ms": 300}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": "1", "duration_ms": 300}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": True, "duration_ms": 300}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 1}, "invalid_field"),               # no duration
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 5001}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 0}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 1.5}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "move", "duration_ms": 300}, "no_movement"),
            ({"command_id": COMMAND.format(1), "action": "move", "pan": 0, "tilt": 0, "duration_ms": 300},
             "no_movement"),
            ({"command_id": COMMAND.format(1), "action": "recall_preset"}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "../x"}, "invalid_field"),
            ({"command_id": COMMAND.format(1), "action": "stop", "speed": 1}, "unknown_field"),
        ]
        for body, code in cases:
            with self.subTest(body=body):
                status, _, error = self.send(body)
                self.assertEqual((status, error["code"]), (400, code))
        self.assertEqual(self.send(b"not json")[0], 400)
        self.assertEqual(self.send(b"[1]")[2]["code"], "invalid_body")
        self.assertEqual(self.camera.ptz_log, [])

    def test_one_move_row_per_start_in_the_node_audit(self) -> None:
        for number in range(1, 6):
            self.move(number, pan=0.5)
        rows = [d for d in self.audit_details() if " move " in d]
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("camera=cam01", rows[0])
        self.assertTrue(all(row[1] == "hub:hub-01" for row in self.audit))

    def test_shutdown_stops_a_moving_camera(self) -> None:
        self.send({"command_id": COMMAND.format(1), "action": "move", "pan": 1, "duration_ms": 5000})
        self.assertEqual(self.log("Stop"), [])
        self.ptz.close()
        self.assertEqual(len(self.log("Stop")), 1)
        self.assertEqual(self.move(2, pan=0.5)[0], 503, "a closed node accepts no more moves")


class WithoutZoom(PtzCase):
    def test_zoom_is_refused_and_pan_still_works(self) -> None:
        self.build()
        self.probe()
        status, _, error = self.move(zoom=0.5)
        self.assertEqual((status, error["code"]), (409, "zoom_unsupported"))
        self.assertEqual(self.camera.ptz_log, [])
        self.assertEqual(self.move(2, pan=0.5, zoom=0)[0], 202)
        self.assertEqual(len(self.log("ContinuousMove")), 1)


class Presets(PtzCase):
    def test_a_hub_recall_costs_two_camera_calls_the_list_and_the_recall(self) -> None:
        self.build()
        self.probe()
        self.camera.onvif_calls.clear()
        status, _, _ = self.send({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "2"})
        self.assertEqual(status, 202)
        self.assertEqual(self.camera.onvif_calls, ["GetPresets", "GotoPreset"])

    def test_presets_are_listed_and_recalled_by_the_camera_token(self) -> None:
        self.build()
        self.probe()
        status, _, body = self.node.call("GET", "/v1/ptz/cam01/presets", "hub")
        self.assertEqual((status, body), (200, {"presets": [{"id": "1", "name": "Preset 1"},
                                                            {"id": "2", "name": "Preset 2"},
                                                            {"id": "3", "name": "Preset 3"}]}))
        status, _, body = self.send({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "2"})
        self.assertEqual((status, body["outcome"]), (202, "accepted"))
        self.assertEqual(self.log("GotoPreset")[0][2], "2")

    def test_an_unknown_preset_is_404_and_nothing_is_sent(self) -> None:
        self.build()
        self.probe()
        status, _, error = self.send({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "9"})
        self.assertEqual((status, error["code"]), (404, "preset_not_found"))
        self.assertEqual(self.log("GotoPreset"), [])

    def test_a_camera_without_presets_says_so(self) -> None:
        self.build(onvif_missing=frozenset({"GetPresets"}))
        self.probe()
        status, _, error = self.node.call("GET", "/v1/ptz/cam01/presets", "hub")
        self.assertEqual((status, error["code"]), (409, "presets_unsupported"))
        status, _, error = self.send({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "1"})
        self.assertEqual((status, error["code"]), (409, "presets_unsupported"))
        self.assertEqual(self.log("GotoPreset"), [])


class PresetWrites(PtzCase):
    def save(self, body, client: str = "hub"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.node.call("POST", "/v1/ptz/cam01/presets", client, body=raw,
                              headers={"Content-Type": "application/json"})

    def remove(self, preset: str, client: str = "hub"):
        return self.node.call("DELETE", f"/v1/ptz/cam01/presets/{preset}", client)

    def test_a_saved_preset_is_listed_and_can_be_recalled(self) -> None:
        self.build()
        self.probe()
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual((status, body), (201, {"id": "4", "name": "Gate"}))
        self.assertEqual(self.log("SetPreset"), [("SetPreset", "profile_main", "Gate", "")])
        status, _, listed = self.node.call("GET", "/v1/ptz/cam01/presets", "hub")
        self.assertIn({"id": "4", "name": "Gate"}, listed["presets"])
        status, _, body = self.send({"command_id": COMMAND.format(1), "action": "recall_preset", "preset_id": "4"})
        self.assertEqual((status, body["outcome"]), (202, "accepted"))
        self.assertEqual(self.log("GotoPreset")[-1][2], "4")

    def test_a_token_in_the_request_overwrites_that_preset(self) -> None:
        self.build()
        self.probe()
        status, _, body = self.save({"name": "Door", "preset_id": "2"})
        self.assertEqual((status, body), (201, {"id": "2", "name": "Door"}))
        self.assertEqual(self.log("SetPreset")[-1], ("SetPreset", "profile_main", "Door", "2"))

    def test_a_new_preset_is_refused_at_the_limit_and_an_overwrite_is_not(self) -> None:
        self.build()
        self.probe()
        with unittest.mock.patch.object(ptz_node, "MAX_PRESETS", 3):
            status, _, body = self.save({"name": "Gate"})
            self.assertEqual((status, body["code"]), (409, "presets_full"))
            self.assertEqual(self.log("SetPreset"), [], "a refused save sends the camera nothing")
            status, _, body = self.save({"name": "Gate", "preset_id": "2"})
            self.assertEqual(status, 201)
        self.assertEqual(len(self.log("SetPreset")), 1)

    def test_names_outside_the_rules_are_refused_before_the_camera_is_contacted(self) -> None:
        self.build()
        self.probe()
        bodies = [{"name": ""}, {"name": "   "}, {"name": "x" * 101}, {"name": "line\nbreak"}, {"name": 7},
                  {}, {"name": "ok", "preset_id": "bad id"}, {"name": "ok", "preset_id": 2},
                  {"name": "ok", "extra": True}, b"[]", b"{not json"]
        for body in bodies:
            with self.subTest(body=body):
                status, _, _ = self.save(body)
                self.assertEqual(status, 400)
        self.assertEqual(self.log("SetPreset"), [])

    def test_a_removed_preset_is_gone_and_a_second_removal_is_404(self) -> None:
        self.build()
        self.probe()
        status, _, body = self.remove("2")
        self.assertEqual((status, body), (200, {"id": "2"}))
        self.assertEqual(self.log("RemovePreset"), [("RemovePreset", "profile_main", "2")])
        status, _, body = self.remove("2")
        self.assertEqual((status, body["code"]), (404, "preset_not_found"))
        self.assertEqual(len(self.log("RemovePreset")), 1)
        status, _, body = self.remove("bad.id")
        self.assertEqual((status, body["code"]), (404, "preset_not_found"))

    def test_only_the_hub_role_may_save_or_remove(self) -> None:
        self.build()
        self.probe()
        for client in ("vision", "vision2"):
            with self.subTest(client=client):
                status, _, body = self.save({"name": "Gate"}, client)
                self.assertEqual((status, body["code"]), (403, "forbidden"))
                status, _, body = self.remove("1", client)
                self.assertEqual((status, body["code"]), (403, "forbidden"))
        self.assertEqual(self.camera.ptz_log, [])

    def test_a_moving_camera_refuses_a_save_until_it_stops(self) -> None:
        self.build()
        self.probe()
        status, _, _ = self.move(duration_ms=5000, pan=0.5)
        self.assertEqual(status, 202)
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual((status, body["code"]), (409, "ptz_busy"))
        self.assertEqual(self.log("SetPreset"), [])
        self.send({"command_id": COMMAND.format(2), "action": "stop"})
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual(status, 201)

    def test_a_camera_that_refuses_the_operation_or_faults_says_so(self) -> None:
        self.build(onvif_missing=frozenset({"SetPreset"}))
        self.probe()
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual((status, body["code"]), (409, "presets_unsupported"))
        status, _, body = self.remove("1")
        self.assertEqual(status, 200)

    def test_a_camera_fault_on_a_write_is_unavailable_and_is_audited(self) -> None:
        self.build(onvif_faulted=frozenset({"SetPreset", "RemovePreset"}))
        self.probe()
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual((status, body["code"]), (503, "ptz_unavailable"))
        status, _, body = self.remove("1")
        self.assertEqual((status, body["code"]), (503, "ptz_unavailable"))
        self.assertTrue(any("failed=OnvifFault" in d for d in self.audit_details()))
        self.assertEqual(len(self.camera.presets), 3)

    def test_a_camera_without_presets_cannot_save_or_remove(self) -> None:
        self.build(onvif_missing=frozenset({"GetPresets"}))
        self.probe()
        status, _, body = self.save({"name": "Gate"})
        self.assertEqual((status, body["code"]), (409, "presets_unsupported"))
        status, _, body = self.remove("1")
        self.assertEqual((status, body["code"]), (409, "presets_unsupported"))
        self.assertEqual(self.camera.ptz_log, [])

    def test_a_camera_the_controller_has_no_ptz_for_is_409_ptz_unsupported_not_503(self) -> None:
        self.build()
        self.probe()
        # The probe and the controller disagree for a moment: the controller's target lost its PTZ.
        self.ptz.controller.targets["cam01"].capabilities["ptz"] = False
        status, response, error = self.move(pan=0.5)
        self.assertEqual((status, error["code"], response.getheader("Retry-After")),
                         (409, "ptz_unsupported", None))
        self.assertEqual(self.camera.ptz_log, [])

    def test_a_recall_on_a_camera_that_drops_its_preset_list_is_409_not_503(self) -> None:
        self.build()
        self.probe()
        self.camera.faults.onvif_missing = frozenset({"GetPresets"})
        status, response, error = self.send({"command_id": COMMAND.format(1), "action": "recall_preset",
                                             "preset_id": "1"})
        self.assertEqual((status, error["code"], response.getheader("Retry-After")),
                         (409, "presets_unsupported", None))
        self.assertEqual(self.log("GotoPreset"), [])
        self.assertTrue(any("unsupported" in d for d in self.audit_details()), self.audit_details())

    def test_saves_and_removals_are_audited_with_the_preset_token(self) -> None:
        self.build()
        self.probe()
        self.save({"name": "Gate"})
        self.remove("1")
        details = self.audit_details()
        self.assertTrue(any(d.endswith("preset-save preset=4") for d in details), details)
        self.assertTrue(any("preset-remove preset=1" in d for d in details), details)


class ControlConnection(PtzCase):
    def test_a_camera_that_stops_answering_is_503_and_the_id_can_be_retried(self) -> None:
        self.build()
        self.probe()
        self.send({"command_id": COMMAND.format(99), "action": "stop"})
        self.camera.close()
        status, response, error = self.move(pan=0.5)
        self.assertEqual((status, error["code"], response.getheader("Retry-After")), (503, "ptz_unavailable", "5"))
        self.assertNotIn(self.camera.onvif_address, json.dumps(error))
        self.assertEqual(self.ptz.controller._timers, {}, "a failed move leaves no timer behind")
        self.assertTrue(any("failed" in d for d in self.audit_details()))

    def test_one_command_runs_per_camera_and_the_next_waits_then_is_refused(self) -> None:
        self.build()
        self.probe()
        self.send({"command_id": COMMAND.format(99), "action": "stop"})
        self.ptz.controller.lock_wait = 0.2
        self.camera.faults.mode = "slow"
        self.camera.faults.delay = 1.0
        results: list = []
        first = threading.Thread(target=lambda: results.append(self.move(1, pan=0.5)))
        first.start()
        time.sleep(0.3)
        status, _, error = self.move(2, tilt=0.5)
        first.join()
        self.assertEqual((status, error["code"]), (409, "ptz_busy"))
        self.assertEqual(results[0][0], 202)
        self.assertEqual(len(self.log("ContinuousMove")), 1)


class ProfileInTheLog(PtzCase):
    ptz_profile = "timed-step-ptz"

    def test_the_line_names_the_profile_and_the_duration_after_the_cap(self) -> None:
        self.build()
        self.probe()
        self.move(1)
        body = {"command_id": COMMAND.format(2), "lease_id": self._lease_id, "sequence": self._sequence + 1,
                "action": "move", "pan": 0.25, "duration_ms": 4000}
        with self.assertLogs("picket_storage.ptz_node", "INFO") as logs:
            status, _, _ = self.node.call("POST", "/v1/ptz/cam01", "hub", body=json.dumps(body).encode(),
                                          headers={"Content-Type": "application/json"})
        self.assertEqual(status, 202)
        (line,) = [r for r in logs.output if "action=move " in r]
        self.assertIn("ptz_profile=timed-step-ptz", line)
        self.assertIn("duration_ms=1000 ", line, "the profile cuts a 4 s move to one second")


class PtzProfileBehavior(PtzCase):
    vendor = "acme"
    ptz_profile = "timed-step-ptz"

    def test_a_camera_that_needs_addressing_is_still_driven(self) -> None:
        self.build(require_addressing=True)
        self.probe()
        self.assertEqual(self.move(pan=0.5)[0], 202)
        self.assertEqual(len(self.log("ContinuousMove")), 1)

    def test_the_target_carries_the_profile_move_limit(self) -> None:
        self.build()
        self.probe()
        self.assertEqual(self.ptz.controller.targets["cam01"].max_seconds, 1.0)


class FixedSteps(PtzCase):
    """A camera that turns one step per move, drops commands that come too soon and has slack in its
    tilt gears. The fake counts the steps it performed, so these tests see what a user would see."""

    ptz_profile = "timed-step-ptz"

    def setUp(self) -> None:
        self.build(step_busy=0.8, tilt_slack=2, require_addressing=True)
        self.probe()

    def press(self, number: int, **speeds) -> None:
        self.assertEqual(self.move(number, duration_ms=800, **speeds)[0], 202)

    def settled(self) -> list[int]:
        """The steps performed once the node has no move left to finish."""
        self.assertTrue(wait_for(lambda: not self.ptz.controller.moving("cam01"), 12))
        return list(self.camera.steps)

    def test_the_first_press_of_a_new_lease_turns_the_camera_at_once(self) -> None:
        began = time.monotonic()
        self.press(1, pan=0.25)
        self.assertEqual(self.camera.steps, [1, 0], "the first step is performed before the answer")
        self.assertLess(time.monotonic() - began, 0.8)
        self.assertEqual(self.settled(), [2, 0], "800 ms are two steps")

    def test_a_shorter_move_is_one_step(self) -> None:
        self.assertEqual(self.move(1, duration_ms=300, pan=-0.25)[0], 202)
        self.assertEqual(self.settled(), [-1, 0])

    def test_quick_presses_are_all_performed_and_none_is_dropped_by_the_camera(self) -> None:
        for number in (1, 2, 3):
            self.press(number, pan=0.25)
        self.assertEqual(self.settled(), [4, 0], "a newer press replaces what is left of the one before")
        self.assertEqual(self.camera.ignored, 0)

    def test_no_stop_is_sent_because_the_camera_would_drop_the_next_move_for_it(self) -> None:
        self.press(1, pan=0.25)
        self.settled()
        self.press(2, pan=-0.25)
        self.assertEqual(self.settled(), [0, 0])
        self.assertEqual(self.log("Stop"), [])
        self.assertNotIn((0.0, 0.0), [entry[2:4] for entry in self.log("ContinuousMove")])

    def test_a_stop_drops_the_steps_that_are_left(self) -> None:
        self.press(1, pan=0.25)
        self.assertEqual(self.send({"command_id": COMMAND.format(2), "action": "stop"})[0], 202)
        time.sleep(1.2)
        self.assertEqual(self.camera.steps, [1, 0])
        self.assertEqual(len(self.log("ContinuousMove")), 1)

    def test_the_first_tilt_press_after_a_turn_back_moves_as_far_as_the_next(self) -> None:
        reached = []
        for number, tilt in enumerate((0.25, 0.25, -0.25, -0.25), 1):
            self.press(number, tilt=tilt)
            reached.append(self.settled()[1])
        self.assertEqual(reached, [2, 4, 2, 0])

    def test_slack_that_a_replaced_move_did_not_take_up_is_added_to_the_next(self) -> None:
        self.press(1, tilt=0.25)
        self.press(2, tilt=0.25)
        self.assertEqual(self.settled(), [0, 2])

    def test_a_step_that_fails_ends_the_move_and_is_audited(self) -> None:
        self.press(1, pan=0.25)
        self.camera.faults.onvif_missing = frozenset({"ContinuousMove"})
        with self.assertLogs("picket_storage.emergency.ptz", "WARNING"):
            self.assertTrue(wait_for(lambda: any("step failed=" in d for d in self.audit_details())))
        self.assertEqual(self.settled(), [1, 0])


class CommandLog(PtzCase):
    """One INFO line per command: the claim, the waits before the camera, the SOAP time and the
    stop result. The hub's request id is the one on the line, and nothing secret is written."""

    def line(self, logs, action: str) -> str:
        (line,) = [r for r in logs.output if f"action={action} " in r]
        return line

    def test_a_move_logs_its_claim_waits_and_the_hub_request_id(self) -> None:
        self.build()
        self.probe()
        self.move(1)
        body = {"command_id": COMMAND.format(2), "lease_id": self._lease_id, "sequence": self._sequence + 1,
                "action": "move", "pan": 0.25, "duration_ms": 300}
        with self.assertLogs("picket_storage.ptz_node", "INFO") as logs:
            status, _, _ = self.node.call("POST", "/v1/ptz/cam01", "hub", body=json.dumps(body).encode(),
                                          headers={"Content-Type": "application/json",
                                                   "X-Request-Id": "0123456789abcdef"})
        self.assertEqual(status, 202)
        line = self.line(logs, "move")
        self.assertRegex(line, r"camera='cam01' ptz_profile=standard request=0123456789abcdef claim=accepted "
                               r"outcome=accepted duration_ms=300 settle_ms=\d+ interval_ms=\d+ soap_ms=\d+ stop=-$")
        self.assertNotIn(self._lease_id, line)
        self.assertNotIn(SECRET, line)

    def test_a_stop_while_moving_logs_that_the_camera_was_stopped(self) -> None:
        self.build()
        self.probe()
        self.move(1)
        with self.assertLogs("picket_storage.ptz_node", "INFO") as logs:
            status, _, _ = self.send({"command_id": COMMAND.format(2), "action": "stop"})
        self.assertEqual(status, 202)
        self.assertRegex(self.line(logs, "stop"), r"claim=accepted outcome=accepted duration_ms=- settle_ms=0 "
                                                  r"interval_ms=0 soap_ms=\d+ stop=ok$")

    def test_a_stop_on_an_idle_camera_that_takes_control_is_logged_as_skipped(self) -> None:
        self.build()
        self.probe()
        with self.assertLogs("picket_storage.ptz_node", "INFO") as logs:
            status, _, _ = self.send({"command_id": COMMAND.format(2), "action": "stop"})
        self.assertEqual(status, 202)
        lines = [r for r in logs.output if "action=stop " in r]
        self.assertEqual(len(lines), 2, "the lease's first stop, then the stop that was asked for")
        self.assertIn("stop=skipped", lines[0])
        self.assertIn("stop=ok", lines[1])

    def test_the_stop_at_the_end_of_a_move_is_logged_by_the_controller(self) -> None:
        self.build()
        self.probe()
        with self.assertLogs("picket_storage.emergency.ptz", "DEBUG") as logs:
            status, _, _ = self.move(1, pan=0.5)
            self.assertEqual(status, 202)
            self.assertTrue(wait_for(lambda: any("timer stop" in r for r in logs.output)))
        self.assertTrue(any(re.search(r"timer stop camera='cam01' stop=ok soap_ms=\d+$", r) for r in logs.output))


if __name__ == "__main__":
    unittest.main()
