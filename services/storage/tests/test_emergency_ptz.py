import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness.emergency_env import EmergencyCase, IP, make_request  # noqa: E402
from harness.fake_camera import FakeCamera, Faults  # noqa: E402
from picket_storage import onvif  # noqa: E402
from picket_storage.emergency import PtzController, PtzTarget  # noqa: E402

USER, SECRET = "admin", "s3cr3t-pass'word"


def wait_for(predicate, timeout: float = 4.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class PtzCase(EmergencyCase):
    def setUp(self) -> None:
        super().setUp()
        self.camera = self.fake()
        self.controller = self.controller_for(self.camera)
        self.app = self.make_app(ptz=self.controller)
        self.addCleanup(self.controller.close)
        self.token, self.csrf = self.sign_in("ana", app=self.app)

    def fake(self, **faults) -> FakeCamera:
        camera = FakeCamera(Faults(**faults), username=USER, password=SECRET)
        self.addCleanup(camera.close)
        return camera

    def controller_for(self, camera: FakeCamera, camera_id: str = "cam01") -> PtzController:
        def factory():
            return onvif.OnvifClient(camera.onvif_address, USER, SECRET, sleep=lambda s: None)
        client = factory()
        capabilities = client.probe_capabilities()
        profile = client.get_profiles()[0].token
        return PtzController({camera_id: PtzTarget(camera_id, factory, profile, capabilities)},
                             audit=self.store.record, sleep=lambda s: None)

    def post(self, action: str, body: dict | None = None, token=None, csrf=None, camera: str = "cam01", raw=None):
        payload = raw if raw is not None else json.dumps(body or {}).encode()
        return self.app.dispatch(make_request("POST", f"/emergency/api/ptz/{camera}/{action}",
                                              cookie=self.token if token is None else token,
                                              csrf=self.csrf if csrf is None else csrf, json_body=payload))

    def ptz_calls(self, name: str) -> list[tuple]:
        return [c for c in self.camera.ptz_log if c[0] == name]

    def audit_details(self) -> list[str]:
        return [r["detail"] for r in self.store.audit_rows(100) if r["event"] == "ptz"]


class Moves(PtzCase):
    def test_move_is_bounded_and_always_followed_by_a_stop(self) -> None:
        response = self.post("move", {"pan": 0.5, "tilt": -0.25, "seconds": 0.3})
        self.assertEqual(response.status, 200, response.read_all())
        self.assertEqual(len(self.ptz_calls("ContinuousMove")), 1)
        move = self.ptz_calls("ContinuousMove")[0]
        self.assertAlmostEqual(float(move[2]), 0.5, places=2)
        self.assertEqual(self.ptz_calls("Stop"), [])
        self.assertTrue(wait_for(lambda: self.ptz_calls("Stop")), "the server timer must stop the move")
        self.assertTrue(wait_for(lambda: any("stop-timeout" in d for d in self.audit_details())))

    def test_the_stop_when_a_move_runs_out_is_marked_as_the_nodes_own(self) -> None:
        seen: list[bool] = []

        class Spy(onvif.OnvifClient):
            def ptz_stop(self, profile_token, expired=False):
                seen.append(expired)
                super().ptz_stop(profile_token, expired=expired)

        camera = self.fake()
        client = Spy(camera.onvif_address, USER, SECRET, sleep=lambda s: None)
        profile = client.get_profiles()[0].token
        controller = PtzController({"cam01": PtzTarget("cam01", lambda: client, profile, client.probe_capabilities())},
                                   audit=self.store.record, sleep=lambda s: None)
        self.addCleanup(controller.close)
        controller.move("cam01", "ana", "127.0.0.1", pan=0.5, seconds=0.2)
        self.assertTrue(wait_for(lambda: seen))
        self.assertEqual(seen, [True])
        controller.stop("cam01", "ana", "127.0.0.1")
        self.assertEqual(seen, [True, False], "an operator's stop is not the node's own")

    def test_duration_and_speed_are_clamped(self) -> None:
        body = json.loads(self.post("move", {"pan": 9, "seconds": 999}).read_all())
        self.assertEqual(body["seconds"], 5.0)
        self.controller.stop("cam01", "ana", IP)
        move = self.ptz_calls("ContinuousMove")[0]
        self.assertAlmostEqual(float(move[2]), 1.0, places=2)
        self.assertEqual(json.loads(self.post("move", {"pan": 1, "seconds": 0}).read_all())["seconds"], 0.1)

    def test_a_camera_limit_below_the_pad_limit_bounds_the_move(self) -> None:
        # A camera that ends ContinuousMove after 1 s: the pad must not hold a 5 s timer or report 5 s.
        target = self.controller.targets["cam01"]
        self.controller.targets["cam01"] = PtzTarget(target.camera_id, target.client_factory, target.profile_token,
                                                     target.capabilities, max_seconds=1.0)
        body = json.loads(self.post("move", {"pan": 1, "seconds": 5}).read_all())
        self.assertEqual(body["seconds"], 1.0)
        self.assertTrue(any("seconds=1 " in d or d.endswith("seconds=1") for d in self.audit_details()), self.audit_details())
        self.assertTrue(wait_for(lambda: self.ptz_calls("Stop"), timeout=2.5), "the timer must follow the camera limit")

    def test_bad_input_is_rejected_without_touching_the_camera(self) -> None:
        for body in ({"pan": "fast"}, {"pan": float("nan")}, {"pan": 1, "seconds": "long"}, {}, {"zoom": 0}):
            raw = json.dumps(body).replace("NaN", "NaN").encode()
            self.assertEqual(self.post("move", raw=raw).status, 400, body)
        self.assertEqual(self.post("move", raw=b"not json").status, 400)
        self.assertEqual(self.post("move", raw=b"[1]").status, 400)
        self.assertEqual(self.camera.ptz_log, [])

    def test_explicit_stop_cancels_the_timer_and_stops_once(self) -> None:
        self.post("move", {"pan": 1, "seconds": 0.5})
        self.assertEqual(self.post("stop").status, 200)
        time.sleep(0.8)
        self.assertEqual(len(self.ptz_calls("Stop")), 1)

    def test_a_new_move_replaces_the_timer_of_the_old_one(self) -> None:
        self.post("move", {"pan": 1, "seconds": 0.4})
        self.post("move", {"tilt": 1, "seconds": 1.2})
        time.sleep(0.7)
        self.assertEqual(self.ptz_calls("Stop"), [], "the first timer must not stop the second move")
        self.assertTrue(wait_for(lambda: self.ptz_calls("Stop")))
        self.assertEqual(len(self.ptz_calls("Stop")), 1)

    def test_close_stops_a_moving_camera(self) -> None:
        self.post("move", {"pan": 1, "seconds": 5})
        self.app.close()
        self.assertEqual(len(self.ptz_calls("Stop")), 1)
        self.assertEqual(self.post("move", {"pan": 1}).status, 503)

    def test_a_failing_stop_is_retried_and_reported(self) -> None:
        self.camera.faults.onvif_missing = frozenset({"Stop", "ContinuousMove"})
        self.assertEqual(self.post("stop").status, 502)
        self.assertTrue(any(d.endswith("stop failed") for d in self.audit_details()))

    def test_a_failed_timer_stop_is_logged_as_a_warning(self) -> None:
        self.post("move", {"pan": 1, "seconds": 0.3})
        # the stop falls back to a zero-velocity ContinuousMove, so both operations must fail
        self.camera.faults.onvif_missing = frozenset({"Stop", "ContinuousMove"})
        with self.assertLogs("picket_storage.emergency.ptz", level="WARNING") as logs:
            self.assertTrue(wait_for(lambda: any(d.endswith("stop-timeout failed") for d in self.audit_details())))
        self.assertTrue(any("WARNING" in line and "stop=failed" in line for line in logs.output), logs.output)

    def test_a_successful_timer_stop_is_not_a_warning(self) -> None:
        self.post("move", {"pan": 1, "seconds": 0.3})
        with self.assertNoLogs("picket_storage.emergency.ptz", level="WARNING"):
            self.assertTrue(wait_for(lambda: any(d.endswith("stop-timeout") for d in self.audit_details())))

    def test_a_failed_move_attempts_a_stop(self) -> None:
        self.camera.faults.onvif_missing = frozenset({"ContinuousMove"})
        self.assertEqual(self.post("move", {"pan": 1}).status, 502)
        self.assertEqual(len(self.ptz_calls("Stop")), 1)
        self.assertTrue(any("failed=" in d for d in self.audit_details()))

    def test_presets_list_and_goto(self) -> None:
        info = json.loads(self.app.dispatch(make_request("GET", "/emergency/api/ptz/cam01", cookie=self.token)).read_all())
        self.assertTrue(info["ptz"])
        self.assertTrue(info["presets"])
        token = info["presets"][0]["token"]
        self.assertEqual(self.post("preset", {"preset": token}).status, 200)
        self.assertEqual(self.ptz_calls("GotoPreset")[0][2], token)
        self.assertEqual(self.post("preset", {"preset": ""}).status, 400)
        for bad in ("x<y", "a" * 200, 5, None):
            self.assertEqual(self.post("preset", {"preset": bad}).status, 400, bad)
        self.assertEqual(len(self.ptz_calls("GotoPreset")), 1)

    def test_every_call_is_audited_with_account_and_source(self) -> None:
        self.post("move", {"pan": 1, "seconds": 0.2})
        self.post("stop")
        self.post("preset", {"preset": "1"})
        rows = [r for r in self.store.audit_rows(100) if r["event"] == "ptz"]
        details = " | ".join(r["detail"] for r in rows)
        for expected in ("move", "stop", "preset=1"):
            self.assertIn(expected, details)
        self.assertTrue(all(r["username"] == "ana" and r["source"] == IP for r in rows))
        self.assertNotIn(SECRET, repr(rows))


class Gating(PtzCase):
    def test_viewers_cannot_move_and_the_attempt_is_audited(self) -> None:
        self.store.create_account("val", "correct horse battery", "viewer")
        token, csrf = self.sign_in("val", app=self.app)
        response = self.post("move", {"pan": 1}, token=token, csrf=csrf)
        self.assertEqual(response.status, 403)
        self.assertEqual(self.camera.ptz_log, [])
        self.assertTrue(any("denied role" in d for d in self.audit_details()))
        page = self.app.dispatch(make_request("GET", "/emergency/live/cam01", cookie=token)).read_all().decode()
        self.assertNotIn('id="ptz-pad"', page)

    def test_csrf_and_origin_are_required(self) -> None:
        self.assertEqual(self.post("move", {"pan": 1}, csrf="wrong").status, 403)
        no_origin = self.app.dispatch(make_request("POST", "/emergency/api/ptz/cam01/move", cookie=self.token,
                                                   csrf=self.csrf, origin=None, json_body=b'{"pan":1}'))
        self.assertEqual(no_origin.status, 403)
        anonymous = self.app.dispatch(make_request("POST", "/emergency/api/ptz/cam01/move", csrf=self.csrf,
                                                   json_body=b'{"pan":1}'))
        self.assertEqual(anonymous.status, 401)
        self.assertEqual(self.camera.ptz_log, [])

    def test_a_camera_without_ptz_is_refused_and_hidden(self) -> None:
        bare = self.fake(onvif_ptz=False)
        controller = self.controller_for(bare)
        self.addCleanup(controller.close)
        self.assertFalse(controller.targets["cam01"].capabilities["ptz"])
        app = self.make_app(ptz=controller)
        token, csrf = self.sign_in("ana", app=app)
        response = app.dispatch(make_request("POST", "/emergency/api/ptz/cam01/move", cookie=token, csrf=csrf,
                                             json_body=b'{"pan":1}'))
        self.assertEqual(response.status, 409)
        self.assertEqual(bare.ptz_log, [])
        page = app.dispatch(make_request("GET", "/emergency/live/cam01", cookie=token)).read_all().decode()
        self.assertNotIn('id="ptz-pad"', page)

    def test_camera_outside_the_account_does_not_exist(self) -> None:
        self.store.create_account("cam2only", "correct horse battery", "operator", cameras=["cam02"])
        token, csrf = self.sign_in("cam2only", app=self.app)
        self.assertEqual(self.post("move", {"pan": 1}, token=token, csrf=csrf).status, 404)
        self.assertEqual(self.post("move", {"pan": 1}, camera="cam99").status, 404)
        self.assertEqual(self.camera.ptz_log, [])

    def test_operator_sees_the_pad_and_presets_on_the_live_page(self) -> None:
        page = self.app.dispatch(make_request("GET", "/emergency/live/cam01", cookie=self.token)).read_all().decode()
        self.assertIn('id="ptz-pad"', page)
        self.assertIn('id="preset-select"', page)
        self.assertIn('data-pan="-0.5"', page)

    def test_no_controller_means_no_ptz(self) -> None:
        app = self.make_app()
        token, csrf = self.sign_in("ana", app=app)
        response = app.dispatch(make_request("POST", "/emergency/api/ptz/cam01/stop", cookie=token, csrf=csrf,
                                             json_body=b"{}"))
        self.assertEqual(response.status, 409)



class Timing(PtzCase):
    def test_a_move_reports_its_waits_and_soap_time_for_the_log(self) -> None:
        trace: dict = {}
        self.controller.move("cam01", "ana", IP, 0.25, 0, 0, 0.5, trace=trace)
        self.assertEqual(set(trace), {"settle", "interval", "soap"})
        self.assertTrue(all(value >= 0 for value in trace.values()), trace)
        self.assertEqual(len(self.ptz_calls("ContinuousMove")), 1)


class PresetRefusal(PtzCase):
    def test_a_recall_costs_two_camera_calls_the_list_and_the_recall(self) -> None:
        # The emergency path lists the presets before the recall, as the hub path already did.
        self.camera.onvif_calls.clear()
        self.assertEqual(self.post("preset", {"preset": "2"}).status, 200)
        self.assertEqual(self.camera.onvif_calls, ["GetPresets", "GotoPreset"])

    def test_an_unknown_preset_is_refused_before_the_recall_is_sent(self) -> None:
        self.controller.move("cam01", "ana", IP, 0.25, 0, 0, 0.5)
        response = self.post("preset", {"preset": "no-such-preset"})
        self.assertEqual(response.status, 404)
        self.assertEqual(json.loads(response.read_all())["code"], "preset-not-found")
        self.assertEqual(self.ptz_calls("GotoPreset"), [])
        self.assertTrue(self.controller.moving("cam01"), "a refused preset does not stop a move in progress")
        self.controller.stop("cam01", "ana", IP)

    def test_a_camera_without_preset_lists_is_presets_unsupported_not_preset_not_found(self) -> None:
        self.camera.faults.onvif_missing = frozenset({"GetPresets"})
        response = self.post("preset", {"preset": "2"})
        self.assertEqual(response.status, 409)
        self.assertEqual(json.loads(response.read_all())["code"], "presets-unsupported")
        self.assertEqual(self.ptz_calls("GotoPreset"), [])


class ListTiming(unittest.TestCase):
    """The recall's trace counts the preset list as well as the recall, and starts from zero."""

    class Stub:
        def __init__(self) -> None:
            self.timing = {"settle": 0.0, "interval": 0.0, "soap": 9.0}   # left over from an earlier call

        def take_timing(self) -> dict:
            timing, self.timing = self.timing, {"settle": 0.0, "interval": 0.0, "soap": 0.0}
            return timing

        def ptz_get_presets(self, profile: str) -> list[dict]:
            self.timing["soap"] += 0.5
            return [{"token": "2", "name": "Gate"}]

        def ptz_goto_preset(self, profile: str, token: str) -> None:
            self.timing["soap"] += 0.25

    def test_soap_time_counts_the_list_and_the_recall_only(self) -> None:
        stub = self.Stub()
        controller = PtzController({"cam01": PtzTarget("cam01", lambda: stub, "p1", {"ptz": True})},
                                   audit=lambda *args: None, sleep=lambda s: None)
        self.addCleanup(controller.close)
        trace: dict = {}
        controller.goto_preset("cam01", "ana", IP, "2", trace=trace)
        self.assertAlmostEqual(trace["soap"], 0.75)


if __name__ == "__main__":
    unittest.main()
