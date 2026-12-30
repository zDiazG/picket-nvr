"""The configuration loader accepts what the contracts accept, rejects what they reject,
merges drop-ins in name order and applies defaults."""

from __future__ import annotations

import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import schema_lite  # noqa: E402
from picket_vision import config  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "contracts"
SCHEMA = json.loads((FIXTURES / "schemas" / "configuration.schema.json").read_text())


def repository_contracts() -> Path | None:
    found = ROOT.parents[1] / "contracts"
    return found if (found / "fixtures" / "vision").is_dir() else None


class ContractFixtures(unittest.TestCase):
    def test_the_valid_examples_load(self) -> None:
        paths = sorted((FIXTURES / "configuration" / "valid").glob("*.toml"))
        self.assertGreaterEqual(len(paths), 4)
        for path in paths:
            with self.subTest(path.name):
                loaded = config.load(path, dropin_dir=path.parent / "no-dropins")
                self.assertEqual(len(loaded.instance_id), 36)

    def test_every_invalid_example_is_refused(self) -> None:
        paths = sorted((FIXTURES / "configuration" / "invalid").glob("*.toml"))
        self.assertGreaterEqual(len(paths), 20)
        for path in paths:
            with self.subTest(path.name), self.assertRaises(config.ConfigError):
                config.load(path, dropin_dir=path.parent / "no-dropins")

    def test_the_loader_agrees_with_the_schema_on_every_fixture(self) -> None:
        for kind in ("valid", "invalid"):
            for path in sorted((FIXTURES / "configuration" / kind).glob("*.toml")):
                data = tomllib.loads(path.read_text())
                try:
                    schema_lite.check(data, SCHEMA)
                    by_schema = True
                except schema_lite.Invalid:
                    by_schema = False
                try:
                    config.parse(data)
                    by_loader = True
                except config.ConfigError:
                    by_loader = False
                with self.subTest(f"{kind}/{path.name}"):
                    self.assertEqual(by_loader, kind == "valid")
                    if kind == "valid":
                        self.assertTrue(by_schema)

    def test_the_full_example_has_the_expected_values(self) -> None:
        loaded = config.load(FIXTURES / "configuration" / "valid" / "full-example.toml",
                             dropin_dir=FIXTURES / "none")
        self.assertEqual(loaded.node_id, "vision-main")
        self.assertEqual(loaded.restream_port, 8555)
        self.assertEqual(loaded.spool.max_bytes, 53687091200)
        self.assertEqual(loaded.spool.fallback_after_seconds, 120)
        self.assertEqual(loaded.cache.headroom_seconds, 3600)
        self.assertEqual([c.id for c in loaded.cameras], ["cam01"])
        camera = loaded.cameras[0]
        self.assertTrue(camera.fallback_only)
        self.assertEqual(camera.fallback_sessions, 1)
        self.assertEqual((camera.recording.mode, camera.recording.pre_capture_seconds,
                          camera.recording.post_capture_seconds), ("motion", 8, 5))
        self.assertEqual(loaded.recording.mode, "events")
        self.assertTrue(loaded.detection_enabled)
        self.assertEqual(loaded.ntfy["topic"], "picket-site")

    def test_defaults_apply_when_tables_are_absent(self) -> None:
        loaded = config.load(FIXTURES / "configuration" / "valid" / "minimal-no-cameras-yet.toml",
                             dropin_dir=FIXTURES / "none")
        self.assertEqual(loaded.restream_port, config.DEFAULT_RESTREAM_PORT)
        self.assertEqual(loaded.spool.fallback_after_seconds, config.DEFAULT_FALLBACK_AFTER_SECONDS)
        self.assertEqual(loaded.recording.mode, config.DEFAULT_MODE)
        self.assertEqual(loaded.cameras, ())
        self.assertIsNone(loaded.cache.path)
        self.assertFalse(loaded.detection_enabled)

    def test_fallback_defaults_are_safe_and_session_budget_can_disable_it(self) -> None:
        data = tomllib.loads((FIXTURES / "configuration" / "valid" / "full-example.toml").read_text())
        data["camera"][0].pop("fallback_only")
        data["camera"][0].pop("fallback_sessions")
        loaded = config.parse(data)
        self.assertFalse(loaded.cameras[0].fallback_only)
        self.assertEqual(loaded.cameras[0].profile, "main")
        self.assertEqual(loaded.cameras[0].fallback_sessions, 1)
        data["camera"][0].pop("profile")
        data["camera"][0]["fallback_only"] = True
        self.assertEqual(config.parse(data).cameras[0].profile, "sub")
        data["camera"][0]["fallback_sessions"] = 0
        self.assertEqual(config.parse(data).cameras[0].fallback_sessions, 0)

    def test_explicit_camera_profiles_override_the_fallback_default(self) -> None:
        data = tomllib.loads((FIXTURES / "configuration" / "valid" / "full-example.toml").read_text())
        data["camera"][0].pop("profile")
        self.assertEqual(config.parse(data).cameras[0].profile, "sub")
        data["camera"][0]["profile"] = "main"
        self.assertEqual(config.parse(data).cameras[0].profile, "main")
        data["camera"][0]["fallback_only"] = False
        data["camera"][0]["profile"] = "sub"
        self.assertEqual(config.parse(data).cameras[0].profile, "sub")

    def test_the_storage_node_id_is_optional_in_the_loader_and_checked_when_present(self) -> None:
        data = tomllib.loads((FIXTURES / "configuration" / "valid" / "minimal-no-cameras-yet.toml").read_text())
        self.assertIsNone(config.parse(data).storage.node_id)
        data["storage"]["node_id"] = "storage-01"
        self.assertEqual(config.parse(data).storage.node_id, "storage-01")
        for bad in ("Storage-01", "storage_01", "", "-x"):
            data["storage"]["node_id"] = bad
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                config.parse(data)

    @unittest.skipIf(repository_contracts() is None, "the contracts directory of the repository is absent")
    def test_the_copied_files_still_match_the_contracts(self) -> None:
        contracts = repository_contracts()
        pairs = [(contracts / "fixtures" / "vision" / "configuration", FIXTURES / "configuration"),
                 (contracts / "fixtures" / "vision" / "clip-metadata", FIXTURES / "clip-metadata")]
        for source, copy in pairs:
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    target = copy / path.relative_to(source)
                    self.assertTrue(target.exists(), f"{path.name} is missing from the copied fixtures")
                    self.assertEqual(target.read_text(), path.read_text(), f"{path.name} drifted from contracts")
        for name in ("configuration", "clip-metadata"):
            self.assertEqual((FIXTURES / "schemas" / f"{name}.schema.json").read_text(),
                             (contracts / "schemas" / "vision" / f"{name}.schema.json").read_text(),
                             f"{name} schema drifted from contracts")


class SpoolAndCache(unittest.TestCase):
    def data(self, spool: str, cache: str | None) -> dict:
        data = tomllib.loads((FIXTURES / "configuration" / "valid" / "minimal-no-cameras-yet.toml").read_text())
        data["spool"]["path"] = spool
        if cache is not None:
            data["cache"] = {"path": cache}
        return data

    def test_overlapping_directories_are_refused_both_ways(self) -> None:
        for spool, cache in (("/var/lib/wp/cache/spool", "/var/lib/wp/cache"),
                             ("/var/lib/wp/spool", "/var/lib/wp/spool/cache"),
                             ("/var/lib/wp/same", "/var/lib/wp/same")):
            with self.subTest(spool, cache=cache), self.assertRaisesRegex(config.ConfigError, "spool.path"):
                config.parse(self.data(spool, cache))

    def test_siblings_are_accepted_even_with_a_shared_name_prefix(self) -> None:
        config.parse(self.data("/var/lib/wp/spool", "/var/lib/wp/spool-cache"))
        config.parse(self.data("/var/lib/wp/spool", None))

    def test_a_symlink_into_the_cache_is_caught(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "cache").mkdir()
            (base / "link").symlink_to(base / "cache")
            with self.assertRaises(config.ConfigError):
                config.parse(self.data(str(base / "link" / "spool"), str(base / "cache")))


class CrossFieldRules(unittest.TestCase):
    def base(self) -> dict:
        return tomllib.loads((FIXTURES / "configuration" / "valid" / "full-example.toml").read_text())

    def refused(self, data: dict, fragment: str) -> None:
        with self.assertRaises(config.ConfigError) as caught:
            config.parse(data)
        self.assertIn(fragment, str(caught.exception))

    def test_alert_zone_must_exist_on_the_same_camera(self) -> None:
        data = self.base()
        data["camera"][0]["detection"]["alert_zones"] = ["garden"]
        self.refused(data, "unknown zone")

    def test_min_fps_not_above_target(self) -> None:
        data = self.base()
        data["camera"][0]["detection"].update(min_fps=6.0, target_fps=5.0)
        self.refused(data, "min_fps")

    def test_filter_ranges_are_ordered(self) -> None:
        data = self.base()
        data["camera"][0]["filter"][0].update(min_aspect=5.0, max_aspect=1.0)
        self.refused(data, "min_aspect")
        data = self.base()
        data["camera"][0]["filter"][0].update(min_area=0.7, max_area=0.2)
        self.refused(data, "min_area")

    def test_duplicate_ids_are_refused(self) -> None:
        data = self.base()
        data["camera"].append(dict(data["camera"][0], restreamer_source="other"))
        self.refused(data, "duplicate id")
        data = self.base()
        data["camera"][0]["zone"].append(dict(data["camera"][0]["zone"][0]))
        self.refused(data, "duplicate zone")

    def test_two_cameras_cannot_share_a_source(self) -> None:
        data = self.base()
        data["camera"].append(dict(data["camera"][0], id="cam02"))
        self.refused(data, "restreamer_source")

    def test_enabled_detection_needs_a_model_path(self) -> None:
        data = self.base()
        del data["detection"]["model"]["path"]
        self.refused(data, "model has no path")

    def test_an_unknown_key_is_refused_without_echoing_its_value(self) -> None:
        data = self.base()
        data["camera"][0]["password"] = "hunter2-value"
        with self.assertRaises(config.ConfigError) as caught:
            config.parse(data)
        self.assertNotIn("hunter2-value", str(caught.exception))


class DropIns(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.main = self.dir / "vision.toml"
        self.main.write_text((FIXTURES / "configuration" / "valid" / "full-example.toml").read_text())
        (self.dir / "vision.d").mkdir()

    def drop(self, name: str, content: str) -> None:
        (self.dir / "vision.d" / name).write_text(content)

    def test_later_files_override_earlier_keys_in_name_order(self) -> None:
        self.drop("20-b.toml", "[spool]\nmax_age_seconds = 7200\n")
        self.drop("10-a.toml", "[spool]\nmax_age_seconds = 3600\nmax_bytes = 5\n")
        loaded = config.load(self.main)
        self.assertEqual(loaded.spool.max_age_seconds, 7200)
        self.assertEqual(loaded.spool.max_bytes, 5)
        self.assertEqual(loaded.spool.path, Path("/var/lib/picket/vision/spool"), "untouched keys survive")

    def test_cameras_merge_by_id(self) -> None:
        self.drop("90-ui.toml",
                  '[[camera]]\nid = "cam01"\nname = "Renamed"\nonvif = "192.0.2.21:5000"\nprofile = "main"\n'
                  'restreamer_source = "cam01-main"\ncredential = "camera-cam01"\n\n'
                  '[[camera]]\nid = "cam02"\nname = "Garage"\nonvif = "192.0.2.22:80"\nprofile = "main"\n'
                  'restreamer_source = "cam02-main"\ncredential = "camera-cam02"\n')
        loaded = config.load(self.main)
        self.assertEqual([(c.id, c.name) for c in loaded.cameras], [("cam01", "Renamed"), ("cam02", "Garage")])

    def test_a_broken_drop_in_stops_the_node(self) -> None:
        self.drop("50-bad.toml", "[spool\n")
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.main)
        self.assertIn("50-bad.toml", str(caught.exception))

    def test_a_missing_main_file_is_a_configuration_error(self) -> None:
        with self.assertRaises(config.ConfigError):
            config.load(self.dir / "absent.toml")


if __name__ == "__main__":
    unittest.main()
