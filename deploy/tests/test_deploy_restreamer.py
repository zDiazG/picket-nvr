"""The pinned restreamer binary: manifest, verified download, helper install, unit flag."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from watchpost_deploy import apply as apply_module
from watchpost_deploy import extra_sources, plan, restreamer, unit

BIN = "/opt/watchpost/bin/restreamer"


class ManifestTests(unittest.TestCase):
    def test_manifest_entry_loads_for_amd64(self) -> None:
        entry = restreamer.load("x86_64")
        self.assertEqual(entry.platform, "linux/amd64")
        self.assertTrue(entry.url.startswith("https://") and entry.url.endswith(entry.asset))

    def test_unpinned_platform_is_an_error(self) -> None:
        with self.assertRaises(restreamer.RestreamerError) as ctx:
            restreamer.load("aarch64")
        self.assertIn("linux/arm64", str(ctx.exception))
        with self.assertRaises(restreamer.RestreamerError):
            restreamer.load("sparc")

    def test_helper_table_matches_manifest(self) -> None:
        module = fakes.load_helper_module()
        self.assertIn(restreamer.load("x86_64").sha256, module.RESTREAMER_SHA256)


class UnitTests(unittest.TestCase):
    def test_unit_passes_the_binary_and_checks_it(self) -> None:
        text = unit.render_unit(fakes.make_descriptor())
        self.assertIn(f"--restreamer-binary {BIN}", text)
        condition = [ln for ln in text.splitlines() if ln.startswith("ExecCondition=")][0]
        self.assertIn(f"os.access('{BIN}',os.X_OK)", condition)


class ApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.log: list[str] = []

    def apply(self, **kw) -> int:
        return apply_module.run(self.sb.desc, self.sb.host, self.sb.runner(), self.sb.state, out=self.log.append, **kw)

    def installed(self) -> Path:
        return self.sb.host.real(BIN)

    def test_apply_installs_the_verified_binary_once(self) -> None:
        self.assertEqual(self.apply(), 0, self.log)
        path = self.installed()
        self.assertEqual(path.read_bytes(), fakes.FAKE_RESTREAMER)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755)
        self.assertEqual(sum(1 for s in self.sb.steps_run if s == "install-restreamer"), 1)
        self.assertEqual(self.apply(), 0)
        self.assertEqual(sum(1 for s in self.sb.steps_run if s == "install-restreamer"), 1)

    def test_replaces_a_binary_with_the_wrong_digest(self) -> None:
        self.assertEqual(self.apply(), 0)
        self.installed().write_bytes(b"tampered")
        self.assertEqual(self.apply(), 0, self.log)
        self.assertEqual(self.installed().read_bytes(), fakes.FAKE_RESTREAMER)

    def test_download_that_fails_verification_installs_nothing(self) -> None:
        def bad(url, dest):
            Path(dest).write_bytes(b"not the pinned bytes")
        self.assertEqual(self.apply(fetch=bad), 1)
        self.assertFalse(os.path.lexists(self.installed()))
        self.assertFalse((self.sb.state / "downloads" / "restreamer-test").exists())
        self.assertTrue(any("checksum" in line for line in self.log))

    def test_plan_without_a_pinned_entry_is_refused(self) -> None:
        error = restreamer.RestreamerError("manifest pins no restreamer checksum for linux/arm64")
        self.assertEqual(self.apply(restreamer=error), 2)
        self.assertTrue(any("blocked" in line and "arm64" in line for line in self.log))
        self.assertFalse(os.path.lexists(self.sb.host.real("/opt/watchpost/storage")))

    def test_read_only_plan_names_the_restreamer_and_downloads_nothing(self) -> None:
        text = plan.render(self.sb.desc, plan.build(self.sb.desc, self.sb.host, None))
        self.assertIn(f"restreamer 0.0.0-test (linux/amd64) at {BIN}", text)
        self.assertFalse(self.sb.state.exists())


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "root"
        (self.root / "opt/watchpost/bin").mkdir(parents=True)
        (self.root / "opt/watchpost/other").mkdir()
        (base / "stage").mkdir()
        self.module = fakes.load_helper_module()
        self.helper = self.module.Helper(root=self.root, trusted_uids={os.getuid()}, chown=lambda *a: None,
                                         restreamers={fakes.FAKE_RESTREAMER_SHA})
        self.src = base / "stage" / "bin"
        self.src.write_bytes(fakes.FAKE_RESTREAMER)

    def run_verb(self, dest=BIN, src=None, sha=fakes.FAKE_RESTREAMER_SHA):
        return self.helper.dispatch(["install-restreamer", dest, str(src or self.src), sha])

    def refused(self, **kw) -> None:
        with self.assertRaises(self.module.Refused):
            self.run_verb(**kw)

    def test_installs_the_pinned_bytes(self) -> None:
        self.run_verb()
        self.assertEqual((self.root / BIN.lstrip("/")).read_bytes(), fakes.FAKE_RESTREAMER)

    def test_refuses_a_checksum_outside_its_table(self) -> None:
        other = "0" * 64
        self.src.write_bytes(b"other")
        self.refused(sha=other)

    def test_refuses_content_that_does_not_match_the_listed_checksum(self) -> None:
        self.src.write_bytes(b"swapped after the plan")
        self.refused()
        self.assertFalse((self.root / BIN.lstrip("/")).exists())

    def test_refuses_other_destinations(self) -> None:
        self.refused(dest="/opt/watchpost/other/restreamer")
        self.refused(dest="/opt/watchpost/bin/other")
        self.refused(dest="/usr/bin/restreamer")
        self.refused(dest="/etc/watchpost/bin/restreamer")


if __name__ == "__main__":
    unittest.main()
