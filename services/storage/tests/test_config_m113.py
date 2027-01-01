"""M1.13: the configuration loader accepts what the contracts accept, rejects what they
reject, merges drop-ins in name order, and refuses a media root on the wrong filesystem."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import config  # noqa: E402
from picket_storage.root import RootRefused  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "contracts"
# The contracts are the monorepo's contracts/ directory. A checkout that keeps them as a
# sibling named picket-contracts is accepted too.
CONTRACTS = next(
    (c for c in (ROOT.parent.parent / "contracts", ROOT.parent.parent.parent / "picket-contracts")
     if (c / "fixtures" / "storage" / "configuration").is_dir()),
    ROOT.parent.parent / "contracts",
)
SIBLING = CONTRACTS / "fixtures" / "storage" / "configuration"
FS_UUID = "0a1b2c3d-0000-4000-8000-000000000001"


class ContractFixtures(unittest.TestCase):
    def test_the_valid_examples_load(self) -> None:
        for path in sorted(FIXTURES.glob("*.toml")):
            with self.subTest(path.name):
                loaded = config.load(path, dropin_dir=path.parent / "no-dropins")
                self.assertEqual(len(loaded.instance_id), 36)

    def test_the_full_example_has_the_expected_values(self) -> None:
        loaded = config.load(FIXTURES / "full-example.toml")
        self.assertEqual(loaded.media_root, Path("/srv/picket/media"))
        self.assertEqual(loaded.segment_seconds, 300)
        self.assertEqual([c.id for c in loaded.cameras], ["cam01"])
        self.assertEqual(loaded.cameras[0].profile, "sub")   # "secondary" in the file is an alias
        self.assertEqual(loaded.ntfy["topic"], "picket-site")

    def test_restream_port_and_quarantine_limit(self) -> None:
        both = config.load(FIXTURES / "restream-and-quarantine.toml")
        self.assertEqual((both.restream_port, both.quarantine_max_bytes), (8555, 5368709120))
        default = config.load(FIXTURES / "restream-default-port.toml")
        self.assertEqual(default.restream_port, 8554)
        self.assertIsNone(config.load(FIXTURES / "full-example.toml").quarantine_max_bytes)

    def test_live_relay_limit(self) -> None:
        self.assertEqual(config.load(FIXTURES / "full-example.toml").live_relays, 12)
        self.assertEqual(config.load(FIXTURES / "restream-live-relays.toml").live_relays, 2)
        self.assertEqual(config.load(FIXTURES / "restream-live-relays-off.toml").live_relays, 0)

    def test_every_invalid_example_is_refused(self) -> None:
        paths = sorted((FIXTURES / "invalid").glob("*.toml"))
        self.assertGreaterEqual(len(paths), 16)
        for path in paths:
            with self.subTest(path.name), self.assertRaises(config.ConfigError):
                config.load(path, dropin_dir=path.parent / "no-dropins")

    @unittest.skipUnless(SIBLING.is_dir(), "no contracts checkout: contracts/ in the monorepo or picket-contracts beside it")
    def test_the_copied_fixtures_still_match_the_contracts(self) -> None:
        for kind in ("valid", "invalid"):
            for path in sorted((SIBLING / kind).glob("*.toml")):
                copy = FIXTURES / path.name if kind == "valid" else FIXTURES / "invalid" / path.name
                self.assertTrue(copy.exists(), f"{path.name} is missing from the copied fixtures")
                self.assertEqual(copy.read_text(), path.read_text(), f"{path.name} drifted from contracts")


class DropIns(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.main = self.dir / "storage.toml"
        self.main.write_text((FIXTURES / "full-example.toml").read_text())
        (self.dir / "storage.d").mkdir()

    def drop(self, name: str, text: str) -> None:
        (self.dir / "storage.d" / name).write_text(text)

    def test_later_files_override_earlier_keys_in_name_order(self) -> None:
        self.drop("20-b.toml", "[media]\nsegment_seconds = 120\n")
        self.drop("10-a.toml", "[media]\nsegment_seconds = 60\nreserve_bytes = 5\n")
        loaded = config.load(self.main)
        self.assertEqual(loaded.segment_seconds, 120)
        self.assertEqual(loaded.reserve_bytes, 5)
        self.assertEqual(loaded.media_root, Path("/srv/picket/media"), "untouched keys survive")

    def test_cameras_merge_by_id(self) -> None:
        self.drop("90-ui.toml",
                  '[[camera]]\nid = "cam01"\nname = "Renamed"\nvendor = "acme"\nonvif = "192.0.2.21:5000"\n'
                  'profile = "primary"\ncredential = "camera-cam01"\n\n'
                  '[[camera]]\nid = "cam02"\nname = "Garage"\nvendor = "acme"\nonvif = "192.0.2.22:80"\n'
                  'profile = "secondary"\ncredential = "camera-cam02"\n')
        loaded = config.load(self.main)
        self.assertEqual([(c.id, c.name, c.profile) for c in loaded.cameras],
                         [("cam01", "Renamed", "main"), ("cam02", "Garage", "sub")])

    def test_a_camera_takes_a_known_ptz_profile_only(self) -> None:
        entry = ('[[camera]]\nid = "cam01"\nname = "Gate"\nvendor = "acme"\nonvif = "192.0.2.21:5000"\n'
                 'profile = "main"\ncredential = "camera-cam01"\n')
        self.drop("90-ui.toml", entry + 'ptz_profile = "timed-step-ptz"\n')
        self.assertEqual(config.load(self.main).cameras[0].ptz_profile, "timed-step-ptz")
        self.drop("90-ui.toml", entry)
        self.assertIsNone(config.load(self.main).cameras[0].ptz_profile)
        self.drop("90-ui.toml", entry + 'ptz_profile = "acme"\n')
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.main)
        self.assertIn("ptz_profile must be one of", str(caught.exception))

    def test_a_broken_drop_in_stops_the_node(self) -> None:
        self.drop("50-bad.toml", "[media\n")
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.main)
        self.assertIn("50-bad.toml", str(caught.exception))

    def test_an_unknown_key_is_refused(self) -> None:
        self.drop("50-extra.toml", '[media]\nstorage_password = "x"\n')
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.main)
        self.assertNotIn('"x"', str(caught.exception))

    def test_two_cameras_with_one_id_in_one_file_are_refused(self) -> None:
        text = self.main.read_text() + '\n[[camera]]\nid = "cam01"\nname = "Again"\nvendor = "v"\n' \
            'onvif = "192.0.2.9:80"\nprofile = "secondary"\ncredential = "c"\n'
        self.main.write_text(text)
        with self.assertRaises(config.ConfigError):
            config.load(self.main)


class Filesystem(unittest.TestCase):
    def loaded(self):
        return config.load(FIXTURES / "full-example.toml")

    def test_the_configured_filesystem_is_accepted(self) -> None:
        config.check_filesystem(self.loaded(), uuid_of=lambda _path: FS_UUID)

    def test_another_filesystem_is_refused(self) -> None:
        with self.assertRaises(RootRefused):
            config.check_filesystem(self.loaded(), uuid_of=lambda _path: "11111111-1111-4111-8111-111111111111")

    def test_an_unidentifiable_filesystem_is_refused_not_assumed(self) -> None:
        with self.assertRaises(RootRefused):
            config.check_filesystem(self.loaded(), uuid_of=lambda _path: None)


if __name__ == "__main__":
    unittest.main()
