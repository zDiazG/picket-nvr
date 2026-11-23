"""Optional per-camera main_path and sub_path: parsed, validated, used by the restreamer and
carried through the generated drop-in."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import cameras, config, restreamer  # noqa: E402

BASE = (ROOT / "tests/fixtures/contracts/no-cameras-yet.toml").read_text()
CAMERA = ('\n[[camera]]\nid = "{id}"\nname = "Cam"\nvendor = "generic"\nonvif = "192.0.2.5:80"\n'
          'profile = "{profile}"\ncredential = "camera-{id}"\n{extra}')


def parse(extra: str = "", profile: str = "secondary") -> config.Camera:
    text = BASE + CAMERA.format(id="cam01", profile=profile, extra=extra)
    return config.parse(config.tomllib.loads(text)).cameras[0]


class StreamPaths(unittest.TestCase):
    def test_defaults_keep_the_current_behaviour(self) -> None:
        for profile, path in (("primary", "/onvif1"), ("secondary", "/onvif2")):
            camera = parse(profile=profile)
            self.assertEqual((camera.main_path, camera.sub_path), (None, None))
            self.assertEqual(restreamer.camera_stream_path(camera), path)

    def test_configured_paths_follow_the_profile(self) -> None:
        extra = 'main_path = "/Streaming/Channels/101"\nsub_path = "/cam/realmonitor?channel=1&subtype=1"\n'
        self.assertEqual(restreamer.camera_stream_path(parse(extra, "primary")), "/Streaming/Channels/101")
        sub = parse(extra, "secondary")
        self.assertEqual(restreamer.camera_stream_path(sub), "/cam/realmonitor?channel=1&subtype=1")
        url = restreamer.camera_url(sub, "user", "pw")
        self.assertEqual(url, "rtsp://user:pw@192.0.2.5:554/cam/realmonitor?channel=1&subtype=1")

    def test_one_path_set_leaves_the_other_default(self) -> None:
        camera = parse('sub_path = "/live/1"\n', "primary")
        self.assertEqual(restreamer.camera_stream_path(camera), "/onvif1")

    def test_bad_paths_are_refused(self) -> None:
        for bad in ('"onvif2"', '"/a/../b"', '"/a b"', '"/a#b"', '"//x@y"', '""', "5", '"/x\\u0000"', '"/a\\nb"'):
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                parse(f"sub_path = {bad}\n")
        with self.assertRaises(config.ConfigError):
            parse('other_path = "/x"\n')


class DropinKeepsPaths(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.main = self.dir / "storage.toml"
        self.main.write_text(BASE)
        self.dropin = self.dir / "storage.d"
        self.dropin.mkdir()
        (self.dropin / cameras.DROPIN_NAME).write_text(
            cameras.GENERATED_HEADER + '\n[[camera]]\nid = "cam01"\nname = "A"\nvendor = "generic"\n'
            'onvif = "192.0.2.5:80"\nprofile = "secondary"\ncredential = "camera-cam01"\nsub_path = "/live/1"\n')

    def entry(self, cid: str, name: str = "B") -> dict:
        return {"id": cid, "name": name, "vendor": "generic", "onvif": "192.0.2.6:80", "profile": "secondary",
                "credential": f"camera-{cid}"}

    def test_adding_another_camera_keeps_the_paths_of_the_first(self) -> None:
        cameras.add_camera(self.main, self.dropin, self.entry("cam02"))
        loaded = config.load(self.main, self.dropin).cameras
        self.assertEqual([(c.id, c.sub_path) for c in loaded], [("cam01", "/live/1"), ("cam02", None)])

    def test_updating_a_camera_keeps_its_hand_set_paths_and_an_identical_add_is_unchanged(self) -> None:
        same = {"id": "cam01", "name": "A", "vendor": "generic", "onvif": "192.0.2.5:80", "profile": "secondary",
                "credential": "camera-cam01"}
        self.assertEqual(cameras.add_camera(self.main, self.dropin, same)["action"], "unchanged")
        renamed = dict(same, name="Renamed")
        self.assertEqual(cameras.add_camera(self.main, self.dropin, renamed)["action"], "updated")
        camera = config.load(self.main, self.dropin).cameras[0]
        self.assertEqual((camera.name, camera.sub_path), ("Renamed", "/live/1"))


if __name__ == "__main__":
    unittest.main()
