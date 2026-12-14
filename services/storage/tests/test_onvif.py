import http.server
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness.fake_camera import FakeCamera, Faults, STALE_HOST  # noqa: E402
from picket_storage import onvif  # noqa: E402

USER, PASSWORD = "admin", "s3cr3t-pass'word"


def client(camera: FakeCamera, ptz_profile: str | None = None, password: str = PASSWORD, **kw) -> onvif.OnvifClient:
    return onvif.OnvifClient(camera.onvif_address, USER, password, ptz_profile=ptz_profile,
                             sleep=lambda s: None, **kw)


class Base(unittest.TestCase):
    def camera(self, **faults) -> FakeCamera:
        cam = FakeCamera(Faults(**faults), username=USER, password=PASSWORD)
        self.addCleanup(cam.close)
        return cam


class Discovery(Base):
    def test_capabilities_report_media_and_ptz_and_keep_only_the_path(self) -> None:
        cam = self.camera(media_path="/onvif/custom_media", stale_uri=True)
        c = client(cam)
        caps = c.probe_capabilities()
        self.assertEqual((caps["media"], caps["ptz"], caps["source"]), (True, True, "GetCapabilities"))
        # The advertised host is unreachable; the client still reaches the camera by path.
        self.assertEqual(len(c.get_profiles()), 2)

    def test_addresses_named_after_another_service_are_ignored(self) -> None:
        # Observed firmware advertises Media at the PTZ path and PTZ at the device I/O path.
        cam = self.camera(shifted_addresses=True)
        c = client(cam)
        caps = c.probe_capabilities()
        self.assertEqual((caps["media"], caps["ptz"]), (True, True))
        self.assertEqual(len(c.get_profiles()), 2)
        c.ptz_continuous_move("profile_main", pan=0.5, seconds=0.5)
        self.assertIn("ContinuousMove", cam.onvif_calls)

    def test_getservices_is_the_fallback_when_getcapabilities_is_missing(self) -> None:
        cam = self.camera(onvif_missing=frozenset({"GetCapabilities"}))
        caps = client(cam).probe_capabilities()
        self.assertEqual(caps["source"], "GetServices")
        self.assertEqual(caps["unsupported"], ["GetCapabilities"])
        self.assertTrue(caps["ptz"])

    def test_missing_discovery_is_reported_not_raised(self) -> None:
        cam = self.camera(onvif_missing=frozenset({"GetCapabilities", "GetServices"}))
        caps = client(cam).probe_capabilities()
        self.assertIsNone(caps["source"])
        self.assertEqual(caps["unsupported"], ["GetCapabilities", "GetServices"])
        self.assertFalse(caps["ptz"])

    def test_a_camera_without_ptz_reports_it(self) -> None:
        cam = self.camera(onvif_ptz=False)
        c = client(cam)
        self.assertFalse(c.probe_capabilities()["ptz"])
        with self.assertRaises(onvif.OnvifUnsupported):
            c.ptz_get_presets("profile_main")


class Media(Base):
    def test_profiles_carry_codec_resolution_bitrate_and_audio(self) -> None:
        profiles = {p.token: p for p in client(self.camera()).get_profiles()}
        main = profiles["profile_main"]
        self.assertEqual((main.video_codec, main.width, main.height, main.fps, main.bitrate_kbps),
                         ("H264", 1920, 1080, 15.0, 2048))
        self.assertEqual(main.audio_codec, "AAC")
        self.assertTrue(main.has_ptz)
        self.assertIsNone(profiles["profile_sub"].audio_codec)

    def test_stream_uri_uses_the_configured_host_and_no_credentials(self) -> None:
        cam = self.camera(stale_uri=True)
        uri = client(cam).get_stream_uri("profile_sub")
        self.assertEqual(uri, f"rtsp://127.0.0.1:{cam.port}/stream2")
        self.assertNotIn(STALE_HOST, uri)

    def test_encoder_configurations(self) -> None:
        c = client(self.camera())
        configs = c.get_video_encoder_configurations()
        self.assertEqual([x["bitrate_kbps"] for x in configs], [2048, 256])
        self.assertEqual(c.get_video_encoder_configuration("v_profile_sub")["width"], 640)

    def test_strip_credentials_removes_userinfo_and_secret_query_values(self) -> None:
        out = onvif.strip_credentials("rtsp://admin:pw@192.0.2.1:554/live?channel=1&password=abc&user=u")
        self.assertEqual(out, "rtsp://192.0.2.1:554/live?channel=1&password=REDACTED&user=REDACTED")

    def test_unsafe_tokens_never_reach_the_wire(self) -> None:
        cam = self.camera()
        c = client(cam)
        with self.assertRaises(ValueError):
            c.get_stream_uri("x</m:ProfileToken><evil/>")
        self.assertEqual(cam.onvif_calls, [])


class Faulted(Base):
    def test_wrong_password_is_an_auth_error_without_the_secret(self) -> None:
        cam = self.camera()
        with self.assertRaises(onvif.OnvifAuthError) as raised:
            client(cam, password="wrong-password-123").get_profiles()
        self.assertNotIn("wrong-password-123", str(raised.exception))
        self.assertNotIn(PASSWORD, repr(raised.exception))

    def test_auth_failure_mode_soap_and_http401(self) -> None:
        for http401 in (False, True):
            with self.subTest(http401=http401):
                cam = self.camera(mode="auth_failure", onvif_http_401=http401)
                with self.assertRaises(onvif.OnvifAuthError):
                    client(cam).probe_capabilities()

    def test_offline_and_slow_are_unavailable(self) -> None:
        offline = self.camera(mode="offline")
        with self.assertRaises(onvif.OnvifUnavailable):
            client(offline, timeout=1).get_profiles()
        slow = self.camera(mode="slow", delay=1.0)
        with self.assertRaises(onvif.OnvifUnavailable) as raised:
            client(slow, timeout=0.2).get_profiles()
        self.assertIn("timed out", str(raised.exception))

    def test_oversized_and_dtd_responses_are_refused(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            body = b""

            def log_message(self, *a): pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Length", str(len(self.body)))
                self.end_headers()
                self.wfile.write(self.body)

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        c = onvif.OnvifClient(f"127.0.0.1:{server.server_address[1]}", USER, PASSWORD, sleep=lambda s: None)
        Handler.body = b"<a>" + b"x" * (onvif.MAX_RESPONSE + 10) + b"</a>"
        with self.assertRaises(onvif.OnvifUnavailable) as raised:
            c.get_profiles()
        self.assertIn("too large", str(raised.exception))
        Handler.body = b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>'
        with self.assertRaises(onvif.OnvifUnavailable) as raised:
            c.get_profiles()
        self.assertIn("DTD", str(raised.exception))

    def test_repr_and_exceptions_hide_credentials(self) -> None:
        cam = self.camera()
        c = client(cam)
        self.assertNotIn(PASSWORD, repr(c))
        self.assertNotIn(USER, repr(c))


class Ptz(Base):
    def test_move_is_clamped_and_bounded_then_stop(self) -> None:
        cam = self.camera()
        c = client(cam)
        c.ptz_continuous_move("profile_main", pan=5, tilt=-5, zoom=0.5, seconds=999)
        c.ptz_stop("profile_main")
        move, stop = cam.ptz_log
        self.assertEqual(move[:5], ("ContinuousMove", "profile_main", 1.0, -1.0, 0.5))
        self.assertEqual(move[5], "PT10.0S")
        self.assertEqual(stop, ("Stop", "profile_main"))

    def test_a_timed_step_move_is_cut_to_one_second(self) -> None:
        cam = self.camera()
        c = client(cam, ptz_profile="timed-step-ptz")
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=5)
        self.assertEqual(cam.ptz_log[0][5], "PT1.0S")
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        self.assertEqual(cam.ptz_log[1][5], "PT0.8S")

    def test_a_camera_that_reads_velocity_as_text_moves_and_stops(self) -> None:
        # Observed firmware ignores a PanTilt whose first attribute is a namespace
        # declaration but still acknowledges the request.
        cam = self.camera(textual_velocity=True)
        c = client(cam, ptz_profile="timed-step-ptz")
        c.ptz_continuous_move("profile_main", pan=0.5, tilt=-0.25, seconds=1)
        c.ptz_stop("profile_main")
        move, stop = cam.ptz_log
        self.assertEqual(move[2:4], (0.5, -0.25))
        self.assertEqual(stop[:4], ("ContinuousMove", "profile_main", 0.0, 0.0))

    def test_presets_and_goto(self) -> None:
        cam = self.camera()
        c = client(cam)
        self.assertEqual([p["token"] for p in c.ptz_get_presets("profile_main")], ["1", "2", "3"])
        c.ptz_goto_preset("profile_main", "2")
        self.assertEqual(cam.ptz_log[-1], ("GotoPreset", "profile_main", "2"))
        self.assertEqual(c.ptz_get_configurations()[0]["token"], "ptz1")

    def test_features_come_from_the_camera_and_never_from_the_profile(self) -> None:
        self.assertEqual(client(self.camera(), ptz_profile="timed-step-ptz").ptz_features("profile_main"),
                         {"zoom": False, "presets": True})
        self.assertEqual(client(self.camera(onvif_zoom=True)).ptz_features("profile_main"),
                         {"zoom": True, "presets": True})
        self.assertEqual(client(self.camera(onvif_missing=frozenset({"GetPresets", "GetConfigurations"})))
                         .ptz_features("profile_main"), {"zoom": False, "presets": False})

    def test_features_read_false_when_the_camera_drops_optional_ptz_calls(self) -> None:
        # Observed firmware closes the connection for GetConfigurations and GetPresets.
        cam = self.camera(onvif_dropped=frozenset({"GetConfigurations", "GetPresets"}))
        c = client(cam)
        self.assertTrue(c.probe_capabilities()["ptz"])
        self.assertEqual(c.ptz_features("profile_main"), {"zoom": False, "presets": False})

    def test_features_raise_for_a_camera_that_refuses_the_login_instead_of_reporting_false(self) -> None:
        with self.assertRaises(onvif.OnvifAuthError):
            client(self.camera(mode="auth_failure")).ptz_features("profile_main")

    def test_stop_falls_back_to_zero_velocity_when_stop_is_missing(self) -> None:
        cam = self.camera(onvif_missing=frozenset({"Stop"}))
        client(cam).ptz_stop("profile_main")
        self.assertEqual(cam.ptz_log[-1][:5], ("ContinuousMove", "profile_main", 0.0, 0.0, 0.0))


class PresetWrites(Base):
    def test_set_preset_sends_the_name_and_returns_the_token_the_camera_picks(self) -> None:
        cam = self.camera()
        c = client(cam)
        token = c.ptz_set_preset("profile_main", "  Gate  ")
        self.assertEqual(cam.ptz_log[-1], ("SetPreset", "profile_main", "Gate", ""))
        self.assertEqual(token, "4")
        self.assertEqual(cam.presets["4"], "Gate")
        self.assertIn("4", [p["token"] for p in c.ptz_get_presets("profile_main")])

    def test_set_preset_with_a_token_overwrites_that_preset(self) -> None:
        cam = self.camera()
        token = client(cam).ptz_set_preset("profile_main", "Door", "2")
        self.assertEqual((token, cam.ptz_log[-1]), ("2", ("SetPreset", "profile_main", "Door", "2")))
        self.assertEqual(cam.presets["2"], "Door")
        self.assertEqual(len(cam.presets), 3)

    def test_names_keep_their_characters_on_the_wire(self) -> None:
        cam = self.camera()
        name = 'Tom & "Jerry" <yard>'
        client(cam).ptz_set_preset("profile_main", name)
        self.assertEqual(cam.ptz_log[-1][2], name)

    def test_names_and_tokens_are_checked_before_anything_is_sent(self) -> None:
        cam = self.camera()
        c = client(cam)
        for name in ("", "   ", "x" * 101, "line\nbreak", "nul\x00", None, 7):
            with self.subTest(name=name), self.assertRaises(ValueError):
                c.ptz_set_preset("profile_main", name)
        with self.assertRaises(ValueError):
            c.ptz_set_preset("profile_main", "Gate", "2</m:PresetToken><evil/>")
        with self.assertRaises(ValueError):
            c.ptz_remove_preset("profile_main", "2 3")
        self.assertEqual(cam.onvif_calls, [])

    def test_the_longest_name_is_accepted(self) -> None:
        cam = self.camera()
        client(cam).ptz_set_preset("profile_main", "x" * 100)
        self.assertEqual(cam.ptz_log[-1][2], "x" * 100)

    def test_remove_preset_sends_the_token_and_the_camera_forgets_it(self) -> None:
        cam = self.camera()
        c = client(cam)
        c.ptz_remove_preset("profile_main", "2")
        self.assertEqual(cam.ptz_log[-1], ("RemovePreset", "profile_main", "2"))
        self.assertEqual([p["token"] for p in c.ptz_get_presets("profile_main")], ["1", "3"])

    def test_removing_an_unknown_preset_is_a_fault(self) -> None:
        cam = self.camera()
        with self.assertRaises(onvif.OnvifFault):
            client(cam).ptz_remove_preset("profile_main", "9")
        self.assertEqual(len(cam.presets), 3)

    def test_a_camera_without_the_operations_reports_them_as_unsupported(self) -> None:
        cam = self.camera(onvif_missing=frozenset({"SetPreset", "RemovePreset"}))
        c = client(cam)
        with self.assertRaises(onvif.OnvifUnsupported):
            c.ptz_set_preset("profile_main", "Gate")
        with self.assertRaises(onvif.OnvifUnsupported):
            c.ptz_remove_preset("profile_main", "1")
        self.assertEqual(cam.ptz_log, [])

    def test_a_camera_fault_on_a_write_is_an_onvif_fault_and_changes_nothing(self) -> None:
        cam = self.camera(onvif_faulted=frozenset({"SetPreset", "RemovePreset"}))
        c = client(cam)
        with self.assertRaises(onvif.OnvifFault) as raised:
            c.ptz_set_preset("profile_main", "Gate")
        self.assertNotIsInstance(raised.exception, (onvif.OnvifAuthError, onvif.OnvifUnsupported))
        with self.assertRaises(onvif.OnvifFault):
            c.ptz_remove_preset("profile_main", "1")
        self.assertEqual(cam.presets, {"1": "Preset 1", "2": "Preset 2", "3": "Preset 3"})

    def test_a_refused_login_is_an_auth_error_without_the_secret(self) -> None:
        cam = self.camera()
        with self.assertRaises(onvif.OnvifAuthError) as raised:
            client(cam, password="wrong-password-123").ptz_set_preset("profile_main", "Gate")
        self.assertNotIn("wrong-password-123", str(raised.exception))
        with self.assertRaises(onvif.OnvifAuthError):
            client(cam, password="wrong-password-123").ptz_remove_preset("profile_main", "1")
        self.assertEqual(cam.ptz_log, [])


class Quirks(Base):
    def test_table_lookup_is_case_insensitive_and_defaults_safely(self) -> None:
        self.assertIs(onvif.quirks_for("Timed-Step-PTZ"), onvif.PTZ_PROFILES["timed-step-ptz"])
        self.assertIs(onvif.quirks_for("unknown"), onvif.DEFAULT_QUIRKS)
        self.assertIs(onvif.quirks_for(None), onvif.DEFAULT_QUIRKS)

    def test_ws_addressing_quirk_is_needed_and_applied(self) -> None:
        cam = self.camera(require_addressing=True)
        with self.assertRaises(onvif.OnvifFault):
            client(cam).ptz_continuous_move("profile_main", pan=0.5)
        client(cam, ptz_profile="timed-step-ptz").ptz_continuous_move("profile_main", pan=0.5)
        self.assertEqual(cam.ptz_log[-1][0], "ContinuousMove")

    def test_profile_with_zero_velocity_stop_never_calls_stop(self) -> None:
        cam = self.camera()
        client(cam, ptz_profile="timed-step-ptz").ptz_stop("profile_main")
        self.assertNotIn("Stop", cam.onvif_calls)
        self.assertEqual(cam.ptz_log[-1][0], "ContinuousMove")

    def test_min_interval_spaces_calls(self) -> None:
        cam = self.camera()
        waits: list[float] = []
        now = [100.0]
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, ptz_profile="timed-step-ptz",
                              sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)),
                              clock=lambda: now[0])
        c.get_profiles()
        c.get_profiles()
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], 0.4, places=2)

    def test_a_timed_step_move_right_after_a_stop_waits_until_the_camera_takes_moves_again(self) -> None:
        # The firmware accepts a move sent within about 0.6 s of a stop and then does not move.
        cam = self.camera()
        waits: list[float] = []
        now = [100.0]
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, ptz_profile="timed-step-ptz",
                              sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)),
                              clock=lambda: now[0])
        c.ptz_stop("profile_main")
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        self.assertAlmostEqual(sum(waits), 0.9, places=2)
        self.assertEqual(cam.ptz_log[-1][0], "ContinuousMove")
        waits.clear()
        now[0] += 5
        c.ptz_continuous_move("profile_main", pan=-0.25, seconds=0.8)
        self.assertEqual(waits, [], "a move long after the stop goes at once")

    def settled_wait(self, stop_kwargs: dict, profile: str = "timed-step-ptz") -> float:
        cam = self.camera()
        waits: list[float] = []
        now = [100.0]
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, ptz_profile=profile,
                              sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)),
                              clock=lambda: now[0])
        c.ptz_stop("profile_main", **stop_kwargs)
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        return sum(waits)

    def test_the_stop_that_ends_a_timed_move_settles_for_the_profiles_expiry_time(self) -> None:
        profile = onvif.PTZ_PROFILES["timed-step-ptz"]
        self.assertEqual(profile.expiry_settle_seconds, 0.8)
        self.assertAlmostEqual(self.settled_wait({"expired": True}), 0.8, places=2)

    def test_an_operators_stop_keeps_the_full_settle_time(self) -> None:
        self.assertAlmostEqual(self.settled_wait({}), 0.9, places=2)

    def test_a_profile_without_an_expiry_time_uses_its_stop_time_for_both(self) -> None:
        onvif.PTZ_PROFILES["test-only"] = onvif.Quirks(stop_settle_seconds=0.5, stop_via_zero_velocity=True)
        self.addCleanup(onvif.PTZ_PROFILES.pop, "test-only")
        self.assertAlmostEqual(self.settled_wait({"expired": True}, "test-only"), 0.5, places=2)
        self.assertAlmostEqual(self.settled_wait({}, "test-only"), 0.5, places=2)

    def test_take_timing_reports_this_commands_waits_and_then_resets(self) -> None:
        cam = self.camera()
        now = [100.0]
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, ptz_profile="timed-step-ptz",
                              sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
        c.ptz_stop("profile_main")
        now[0] += 0.3
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        timing = c.take_timing()
        self.assertAlmostEqual(timing["settle"], 0.6, places=2)
        self.assertEqual(timing["interval"], 0.0)
        self.assertEqual(c.take_timing(), {"settle": 0.0, "interval": 0.0, "soap": 0.0})

    def test_other_cameras_do_not_wait_after_a_stop(self) -> None:
        cam = self.camera()
        waits: list[float] = []
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, sleep=waits.append, clock=lambda: 100.0)
        c.ptz_stop("profile_main")
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        self.assertEqual(waits, [])

    def test_the_settle_time_counts_from_the_stop_so_only_the_rest_is_waited(self) -> None:
        cam = self.camera()
        waits: list[float] = []
        now = [100.0]
        c = onvif.OnvifClient(cam.onvif_address, USER, PASSWORD, ptz_profile="timed-step-ptz",
                              sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)),
                              clock=lambda: now[0])
        c.ptz_stop("profile_main")
        now[0] += 0.3   # 0.3 s of the 0.9 s settle time passed before the next move
        c.ptz_continuous_move("profile_main", pan=0.25, seconds=0.8)
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], 0.6, places=2)
        self.assertEqual(cam.ptz_log[-2][0:4], ("ContinuousMove", "profile_main", 0.0, 0.0), "the stop was a zero-velocity move")
        self.assertEqual(cam.ptz_log[-1][2], 0.25)

    def test_a_move_longer_than_the_profile_limit_is_cut_to_it(self) -> None:
        cam = self.camera()
        limit = onvif.PTZ_PROFILES["timed-step-ptz"].max_move_seconds
        client(cam, ptz_profile="timed-step-ptz").ptz_continuous_move("profile_main", pan=0.5, seconds=5.0)
        self.assertEqual(cam.ptz_log[-1][5], f"PT{limit:.1f}S")

    def test_a_camera_without_a_profile_is_not_cut_to_a_profile_limit(self) -> None:
        cam = self.camera()
        for name in (None, "standard", "unknown-profile"):
            client(cam, ptz_profile=name).ptz_continuous_move("profile_main", pan=0.5, seconds=5.0)
            self.assertEqual(cam.ptz_log[-1][5], "PT5.0S", f"profile {name!r} keeps the requested 5 s")
        client(cam).ptz_continuous_move("profile_main", pan=0.5, seconds=30.0)
        self.assertEqual(cam.ptz_log[-1][5], f"PT{onvif.MAX_MOVE_SECONDS:.1f}S", "only the module cap applies")


if __name__ == "__main__":
    unittest.main()
