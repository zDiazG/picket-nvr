import hashlib
import io
import json
import os
import socket
import stat
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import synthetic  # noqa: E402
from harness.fake_camera import FakeCamera, Faults  # noqa: E402
from picket_storage import cameras, config  # noqa: E402

BASE = ROOT / "tests" / "fixtures" / "contracts" / "no-cameras-yet.toml"
USER, PASSWORD = "admin", "p@ss:w0rd'secret"
CRED = f"{USER}:{PASSWORD}\n"


def ffprobe_json(video_packets=75, audio=True) -> bytes:
    streams = [{"index": 0, "codec_type": "video", "codec_name": "h264", "width": 640, "height": 360,
                "avg_frame_rate": "15/1", "r_frame_rate": "15/1"}]
    packets = [{"stream_index": 0, "size": "4000", "pts_time": f"{i / 15:.3f}"} for i in range(video_packets)]
    if audio:
        streams.append({"index": 1, "codec_type": "audio", "codec_name": "aac"})
        packets += [{"stream_index": 1, "size": "100", "pts_time": f"{i / 10:.3f}"} for i in range(50)]
    return json.dumps({"streams": streams, "packets": packets}).encode()


class Env(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.main = self.dir / "storage.toml"
        self.main.write_text(BASE.read_text())
        self.dropin = self.dir / "storage.d"
        self.dropin.mkdir()
        self.creds = self.dir / "credentials"
        self.creds.mkdir(mode=0o700)
        self.state = self.dir / "state"
        self.state.mkdir()
        self.calls: list[tuple[list[str], bytes | None]] = []

    def run_cli(self, *argv, stdin: str = "", runner=None, expect: int | None = 0, common: bool = True):
        out, err = io.StringIO(), io.StringIO()
        args = list(argv)
        if common:
            args += ["--config", str(self.main), "--credentials-dir", str(self.creds),
                     "--state-dir", str(self.state)]
        code = cameras.main(args, stdin=io.StringIO(stdin), stdout=out, stderr=err,
                            runner=runner or self.runner)
        if expect is not None:
            self.assertEqual(code, expect, err.getvalue() + out.getvalue())
        self.assertNotIn(PASSWORD, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def runner(self, args, stdin, timeout):
        self.calls.append((args, stdin))
        return 0, ffprobe_json(), b""

    def fake(self, **faults) -> FakeCamera:
        cam = FakeCamera(Faults(**faults), username=USER, password=PASSWORD)
        self.addCleanup(cam.close)
        return cam

    def add(self, cam: FakeCamera, camera_id="cam01", profile="secondary", vendor="generic") -> None:
        self.run_cli("add", "--id", camera_id, "--name", "Test", "--vendor", vendor,
                     "--onvif", cam.onvif_address, "--profile", profile, "--credential-stdin", stdin=CRED)

    def dropin_file(self) -> Path:
        return self.dropin / cameras.DROPIN_NAME


class Probe(Env):
    def test_probe_lists_profiles_and_ptz_with_stripped_addresses(self) -> None:
        cam = self.fake()
        _, out, _ = self.run_cli("probe", "--onvif", cam.onvif_address, "--ptz-profile", "standard",
                                 "--credential-stdin", "--json", stdin=CRED, common=False)
        result = json.loads(out)
        main, sub = result["profiles"]
        self.assertEqual((main["codec"], main["width"], main["height"], main["bitrate_kbps"], main["fps"]),
                         ("H264", 1920, 1080, 2048, 15.0))
        self.assertEqual(main["stream_uri"], f"rtsp://127.0.0.1:{cam.port}/stream1")
        self.assertEqual(sub["audio"], None)
        self.assertTrue(result["ptz"]["supported"])
        self.assertNotIn("@", out)
        # ONVIF only: no RTSP session was opened.
        self.assertEqual(cam.connections, 0)

    def test_probe_text_output_and_configured_camera(self) -> None:
        cam = self.fake()
        self.add(cam)
        _, out, _ = self.run_cli("probe", "--camera", "cam01")
        self.assertIn("profile profile_main (Main): H264 1920x1080 15.0 fps 2048 kbit/s", out)
        self.assertIn("ptz: supported", out)

    def test_missing_operations_are_reported_and_do_not_crash(self) -> None:
        cam = self.fake(onvif_missing=frozenset({"GetCapabilities", "GetServices", "GetStreamUri"}), onvif_ptz=False)
        _, out, _ = self.run_cli("probe", "--onvif", cam.onvif_address, "--credential-stdin", "--json",
                                 stdin=CRED, common=False)
        result = json.loads(out)
        self.assertEqual(result["unsupported"], ["GetCapabilities", "GetServices", "GetStreamUri"])
        self.assertIsNone(result["profiles"][0]["stream_uri"])
        self.assertTrue(result["ptz"]["supported"] is True)  # profiles still carry a PTZ configuration

    def test_extended_reads_encoder_and_ptz_configurations(self) -> None:
        cam = self.fake()
        self.run_cli("probe", "--onvif", cam.onvif_address, "--credential-stdin", "--extended", stdin=CRED,
                     common=False)
        self.assertIn("GetVideoEncoderConfigurations", cam.onvif_calls)
        self.assertIn("GetConfigurations", cam.onvif_calls)

    def test_default_probe_makes_only_discovery_and_media_reads(self) -> None:
        cam = self.fake()
        self.run_cli("probe", "--onvif", cam.onvif_address, "--credential-stdin", stdin=CRED, common=False)
        self.assertLessEqual(set(cam.onvif_calls), {"GetCapabilities", "GetProfiles", "GetStreamUri"})
        self.assertEqual(cam.ptz_log, [])

    def test_failures_exit_one_without_the_secret(self) -> None:
        for faults in ({"mode": "auth_failure"}, {"mode": "offline"}):
            with self.subTest(faults=faults):
                cam = self.fake(**faults)
                code, out, err = self.run_cli("probe", "--onvif", cam.onvif_address, "--credential-stdin",
                                              "--timeout", "1", stdin=CRED, common=False, expect=1)
                self.assertTrue(err.startswith("error:"))

    def test_bad_input_is_a_usage_error(self) -> None:
        self.run_cli("probe", "--onvif", "not-an-address", "--credential-stdin", stdin=CRED, common=False, expect=2)
        self.run_cli("probe", "--onvif", "127.0.0.1:5000", "--credential-stdin", stdin="no-colon\n",
                     common=False, expect=2)
        self.run_cli("probe", "--onvif", "127.0.0.1:5000", common=False, expect=2)


class Test(Env):
    def listening_port(self) -> tuple[int, socket.socket]:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        self.addCleanup(sock.close)
        return sock.getsockname()[1], sock

    def closed_port(self) -> int:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_default_uses_the_restreamer_and_adds_no_camera_session(self) -> None:
        cam = self.fake()
        self.add(cam, profile="secondary")
        port, _ = self.listening_port()
        _, out, _ = self.run_cli("test", "--camera", "cam01", "--restream-port", str(port), "--json")
        result = json.loads(out)
        self.assertEqual(result["mode"], "restreamer")
        self.assertEqual(result["video"]["codec"], "h264")
        self.assertGreater(result["video"]["bitrate_kbps"], 0)
        self.assertEqual(result["audio"]["codec"], "aac")
        args, stdin = self.calls[0]
        self.assertIn(f"rtsp://127.0.0.1:{port}/cam01_sub", args)
        self.assertIsNone(stdin)
        self.assertEqual((cam.connections, cam.onvif_calls), (0, []))

    def test_reported_bit_rate_is_measured_from_packets(self) -> None:
        summary = cameras.summarize(ffprobe_json(), 5)
        # 75 packets of 4000 bytes over 74/15 s
        self.assertAlmostEqual(summary["video"]["bitrate_kbps"], 75 * 4000 * 8 / (74 / 15) / 1000, delta=2)
        self.assertEqual(summary["video"]["fps"], 15.0)
        self.assertIsNone(cameras.summarize(ffprobe_json(audio=False), 5)["audio"])

    def test_without_a_restreamer_it_refuses_unless_direct(self) -> None:
        cam = self.fake()
        self.add(cam)
        code, _, err = self.run_cli("test", "--camera", "cam01", "--restream-port", str(self.closed_port()),
                                    expect=3)
        self.assertIn("--direct", err)
        self.assertEqual((self.calls, cam.connections, cam.onvif_calls), ([], 0, []))

    def test_ad_hoc_cameras_need_direct(self) -> None:
        cam = self.fake()
        self.run_cli("test", "--onvif", cam.onvif_address, "--credential-stdin", stdin=CRED, expect=3)
        self.assertEqual(cam.onvif_calls, [])

    def test_direct_keeps_the_credential_out_of_arguments(self) -> None:
        cam = self.fake()
        self.add(cam, profile="secondary")
        self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port", str(self.closed_port()))
        args, stdin = self.calls[0]
        self.assertNotIn(PASSWORD, " ".join(args))
        self.assertNotIn(USER + ":", " ".join(args))
        self.assertNotIn("@", " ".join(args))
        script = stdin.decode()
        self.assertIn("%27", script)  # the quote in the password is percent-encoded
        self.assertIn(f"@127.0.0.1:{cam.port}/stream2", script)  # secondary profile = smallest
        self.assertEqual(cam.ptz_log, [])

    def test_direct_choose_profile_by_token_and_primary_default(self) -> None:
        cam = self.fake()
        self.add(cam, profile="primary")
        self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port", str(self.closed_port()))
        self.assertIn("/stream1", self.calls[0][1].decode())
        self.run_cli("test", "--camera", "cam01", "--direct", "--profile", "nope",
                     "--restream-port", str(self.closed_port()), expect=1)

    def test_refuses_at_the_session_limit_without_opening_a_session(self) -> None:
        cam = self.fake()
        self.add(cam)
        for entry in ({"at_limit": True}, {"limit": 2, "held": 2}, {"limit": 1}):
            with self.subTest(entry=entry):
                (self.state / cameras.BUDGET_FILE).write_text(json.dumps({"cam01": entry}))
                before = (cam.connections, len(cam.onvif_calls))
                _, _, err = self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port",
                                         str(self.listening_port()[0]), expect=3)
                self.assertIn("session limit", err)
                self.assertEqual((cam.connections, len(cam.onvif_calls)), before)
        self.assertEqual(self.calls, [])

    def test_budget_allows_a_direct_test_when_there_is_room(self) -> None:
        cam = self.fake()
        self.add(cam)
        (self.state / cameras.BUDGET_FILE).write_text(json.dumps({"cam01": {"limit": 3, "held": 2}}))
        self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port", str(self.closed_port()))
        self.assertEqual(len(self.calls), 1)

    def test_a_refused_session_is_recorded_and_the_next_test_refuses(self) -> None:
        cam = self.fake()
        self.add(cam)

        def refusing(args, stdin, timeout):
            self.calls.append((args, stdin))
            return 1, b"", b"method PLAY failed: 453 Not Enough Bandwidth"

        self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port", str(self.closed_port()),
                     runner=refusing, expect=3)
        self.assertTrue(json.loads((self.state / cameras.BUDGET_FILE).read_text())["cam01"]["at_limit"])
        self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port", str(self.closed_port()),
                     runner=refusing, expect=3)
        self.assertEqual(len(self.calls), 1)

    def test_ffprobe_errors_are_redacted(self) -> None:
        cam = self.fake()
        self.add(cam)

        def failing(args, stdin, timeout):
            return 1, b"", f"rtsp://{USER}:{PASSWORD}@127.0.0.1/x: Connection refused".encode()

        _, _, err = self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port",
                                 str(self.closed_port()), runner=failing, expect=1)
        self.assertIn("could not be read", err)

    def test_one_probe_or_test_per_camera(self) -> None:
        cam = self.fake()
        self.add(cam)
        import fcntl
        fd = os.open(self.state / "camera-cam01.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _, _, err = self.run_cli("test", "--camera", "cam01", "--direct", "--restream-port",
                                 str(self.closed_port()), expect=3)
        self.assertIn("running", err)
        self.run_cli("probe", "--camera", "cam01", expect=3)

    def test_the_loopback_url_matches_the_service(self) -> None:
        from picket_storage import service
        for profile in ("primary", "secondary"):
            camera = config.Camera("cam01", "n", "v", "127.0.0.1:1", profile, "camera-cam01")
            self.assertEqual(cameras.restream_url(8554, camera), service.restream_url(8554, camera))

    def test_real_ffprobe_measures_a_stream(self) -> None:
        synthetic.require_ffmpeg(self)
        clip = synthetic.make_fragmented_mp4(self.dir / "clip.mp4", seconds=3, fps=10, size="320x240")
        code, out, err = cameras.run_process(cameras.ffprobe_args(2, str(clip)), None, 60)
        self.assertEqual(code, 0, err)
        summary = cameras.summarize(out, 2)
        self.assertEqual((summary["video"]["codec"], summary["video"]["width"]), ("h264", 320))
        self.assertGreater(summary["video"]["bitrate_kbps"], 0)


class Add(Env):
    def test_add_writes_a_generated_drop_in_and_a_private_credential(self) -> None:
        cam = self.fake()
        self.add(cam)
        text = self.dropin_file().read_text()
        self.assertTrue(text.startswith("# Generated by"))
        self.assertNotIn(PASSWORD, text)
        self.assertEqual(stat.S_IMODE(self.dropin_file().stat().st_mode), 0o640)
        credential = self.creds / "camera-cam01"
        self.assertEqual(stat.S_IMODE(credential.stat().st_mode), 0o600)
        self.assertEqual(credential.read_text(), CRED)
        loaded = config.load(self.main, self.dropin)
        self.assertEqual([c.id for c in loaded.cameras], ["cam01"])

    def test_merge_by_id_keeps_other_cameras_and_updates_in_place(self) -> None:
        cam = self.fake()
        self.add(cam, "cam01")
        self.add(cam, "cam02")
        self.run_cli("add", "--id", "cam01", "--name", "Renamed", "--vendor", "generic", "--onvif",
                     cam.onvif_address, "--profile", "primary")  # credential exists: none needed
        loaded = config.load(self.main, self.dropin)
        self.assertEqual([(c.id, c.name, c.profile) for c in loaded.cameras],
                         [("cam01", "Renamed", "main"), ("cam02", "Test", "sub")])
        self.assertTrue((self.dropin / (cameras.DROPIN_NAME + ".prev")).exists())

    def test_unchanged_add_does_not_rewrite(self) -> None:
        cam = self.fake()
        self.add(cam)
        before = self.dropin_file().stat().st_mtime_ns
        _, out, _ = self.run_cli("add", "--id", "cam01", "--name", "Test", "--vendor", "generic", "--onvif",
                                 cam.onvif_address, "--profile", "secondary")
        self.assertIn("unchanged", out)
        self.assertEqual(self.dropin_file().stat().st_mtime_ns, before)

    def test_a_camera_from_the_main_file_is_kept(self) -> None:
        self.main.write_text((ROOT / "tests/fixtures/contracts/full-example.toml").read_text())
        self.add(self.fake(), "cam02")
        self.assertEqual([c.id for c in config.load(self.main, self.dropin).cameras], ["cam01", "cam02"])

    def test_invalid_input_writes_nothing(self) -> None:
        for field, value in (("--onvif", "bad address"), ("--id", "Bad_ID"), ("--name", "")):
            with self.subTest(field=field):
                argv = {"--id": "cam01", "--name": "n", "--vendor": "v", "--onvif": "127.0.0.1:5000",
                        "--profile": "secondary"}
                argv[field] = value
                flat = [x for kv in argv.items() for x in kv]
                self.run_cli("add", *flat, "--credential-stdin", stdin=CRED, expect=1)
                self.assertFalse(self.dropin_file().exists())
                self.assertEqual(list(self.creds.iterdir()), [])

    def test_missing_credential_is_a_usage_error(self) -> None:
        self.run_cli("add", "--id", "cam01", "--name", "n", "--vendor", "v", "--onvif", "127.0.0.1:5000",
                     "--profile", "primary", expect=2)
        self.run_cli("add", "--id", "cam01", "--name", "n", "--vendor", "v", "--onvif", "127.0.0.1:5000",
                     "--profile", "primary", "--credential-stdin", stdin="nocolon", expect=2)
        self.assertFalse(self.dropin_file().exists())

    def test_credential_from_a_file(self) -> None:
        source = self.dir / "source"
        source.write_text("u2:pw2")
        self.run_cli("add", "--id", "cam01", "--name", "n", "--vendor", "v", "--onvif", "127.0.0.1:5000",
                     "--profile", "primary", "--credential-file", str(source), "--credential", "my-cred")
        self.assertEqual((self.creds / "my-cred").read_text(), "u2:pw2\n")
        self.assertIn('credential = "my-cred"', self.dropin_file().read_text())

    def test_a_pinned_later_drop_in_is_reported(self) -> None:
        (self.dropin / "99-pin.toml").write_text(
            '[[camera]]\nid = "cam01"\nname = "Pinned"\nvendor = "v"\nonvif = "127.0.0.1:5000"\n'
            'profile = "primary"\ncredential = "camera-cam01"\n')
        _, out, _ = self.run_cli("add", "--id", "cam01", "--name", "Test", "--vendor", "v", "--onvif",
                                 "127.0.0.1:5000", "--profile", "secondary", "--credential-stdin", stdin=CRED)
        self.assertIn("warning", out)

    def test_unreadable_or_foreign_drop_in_is_never_clobbered(self) -> None:
        for content in ("not = [valid", "[retention]\nx = 1\n"):
            with self.subTest(content=content):
                self.dropin_file().write_text(content)
                self.run_cli("add", "--id", "cam01", "--name", "n", "--vendor", "v", "--onvif",
                             "127.0.0.1:5000", "--profile", "primary", "--credential-stdin", stdin=CRED, expect=1)
                self.assertEqual(self.dropin_file().read_text(), content)

    def test_a_failed_write_leaves_the_old_file_and_no_temporary(self) -> None:
        self.add(self.fake(), "cam01")
        before = self.dropin_file().read_bytes()
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                cameras.add_camera(self.main, self.dropin, {
                    "id": "cam02", "name": "n", "vendor": "v", "onvif": "127.0.0.1:5000",
                    "profile": "primary", "credential": "camera-cam02"})
        self.assertEqual(self.dropin_file().read_bytes(), before)
        self.assertEqual([p.name for p in self.dropin.iterdir() if p.name.endswith(".tmp")], [])

    def test_writes_are_fsynced_file_then_directory(self) -> None:
        calls = []
        real = os.fsync
        with mock.patch("os.fsync", side_effect=lambda fd: (calls.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real(fd))[1]):
            cameras.atomic_write(self.dir / "x", b"data", 0o640)
        self.assertEqual(calls, [False, True])
        self.assertEqual(stat.S_IMODE((self.dir / "x").stat().st_mode), 0o640)

    def test_toml_writer_round_trips_awkward_strings(self) -> None:
        name = 'Front "door" \\ back\ttab é中 \U0001F600 \x7f end'
        entry = {"id": "cam01", "name": name, "vendor": "v", "onvif": "127.0.0.1:5000",
                 "profile": "primary", "credential": "camera-cam01"}
        self.assertEqual(tomllib.loads(cameras.render_dropin([entry]))["camera"], [entry])


class Remove(Env):
    def setUp(self) -> None:
        super().setUp()
        self.media = self.dir / "media" / "continuous" / "cam01"
        self.media.mkdir(parents=True)
        (self.media / "segment.mp4").write_bytes(b"footage")
        (self.media / "segment.json").write_text("{}")

    def tree_hash(self) -> str:
        digest = hashlib.sha256()
        for path in sorted((self.dir / "media").rglob("*")):
            digest.update(str(path).encode() + (path.read_bytes() if path.is_file() else b""))
        return digest.hexdigest()

    def test_remove_keeps_media_and_the_credential_by_default(self) -> None:
        cam = self.fake()
        self.add(cam, "cam01")
        self.add(cam, "cam02")
        before = self.tree_hash()
        self.run_cli("remove", "--id", "cam01")
        self.assertEqual([c.id for c in config.load(self.main, self.dropin).cameras], ["cam02"])
        self.assertTrue((self.creds / "camera-cam01").exists())
        self.assertEqual(self.tree_hash(), before)

    def test_purge_removes_only_the_credential(self) -> None:
        self.add(self.fake(), "cam01")
        before = self.tree_hash()
        self.run_cli("remove", "--id", "cam01", "--purge-credential")
        self.assertFalse((self.creds / "camera-cam01").exists())
        self.assertEqual(self.tree_hash(), before)
        self.assertEqual(config.load(self.main, self.dropin).cameras, ())

    def test_a_shared_credential_is_kept(self) -> None:
        cam = self.fake()
        self.add(cam, "cam01")
        self.run_cli("add", "--id", "cam02", "--name", "n", "--vendor", "v", "--onvif", cam.onvif_address,
                     "--profile", "primary", "--credential", "camera-cam01")
        _, out, _ = self.run_cli("remove", "--id", "cam01", "--purge-credential")
        self.assertTrue((self.creds / "camera-cam01").exists())
        self.assertIn("kept", out)

    def test_unknown_and_foreign_cameras_are_refused(self) -> None:
        self.run_cli("remove", "--id", "nope", expect=1)
        self.main.write_text((ROOT / "tests/fixtures/contracts/full-example.toml").read_text())
        _, _, err = self.run_cli("remove", "--id", "cam01", expect=1)
        self.assertIn("outside", err)
        self.assertEqual([c.id for c in config.load(self.main, self.dropin).cameras], ["cam01"])


if __name__ == "__main__":
    unittest.main()
