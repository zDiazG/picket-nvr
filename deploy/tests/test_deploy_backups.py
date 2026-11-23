"""backup and restore wrappers and the status additions, with a fake component."""

from __future__ import annotations

import json
import unittest

import deploy_fakes as fakes
from watchpost_deploy import backups, records, status
from watchpost_deploy.apply import EXIT_FAILED, EXIT_OK, EXIT_REFUSED

ARCHIVE = "/var/lib/watchpost/deploy/backups/manual-x.tar"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host, self.desc = self.sb.host, self.sb.desc
        self.c = fakes.FakeComponent(self.host, self.desc)
        self.c.lifecycle_setup(active=False)
        self.log: list[str] = []

    def backup(self, **kw):
        return backups.backup(self.desc, self.host, self.c, self.sb.state, out=self.log.append, **kw)

    def restore(self, archive=ARCHIVE, **kw):
        return backups.restore(self.desc, self.host, self.c, self.sb.state, archive, out=self.log.append, **kw)


class BackupTests(Base):
    def test_backup_uses_the_current_release_and_prints_the_report(self) -> None:
        self.assertEqual(self.backup(), EXIT_OK)
        self.assertEqual(self.c.log, ["run-component:backup", "run-component:verify"])
        self.assertIn("files 2, id b1, verified yes", self.log[-1])
        last = records.load(self.sb.state)["storage"]["last_backup"]
        self.assertEqual(last["kind"], "manual")
        self.assertTrue(last["path"].startswith("/var/lib/watchpost/deploy/backups/manual-"))
        self.assertTrue(self.host.real(last["path"]).is_file())
        self.assertEqual(json.loads((self.sb.state / "history.jsonl").read_text())["outcome"], "ok")

    def test_refuses_while_the_service_runs_unless_online(self) -> None:
        self.host.units["watchpost-storage.service"]["active"] = "active"
        self.assertEqual(self.backup(), EXIT_REFUSED)
        self.assertEqual(self.c.log, [])
        self.assertIn("--online", self.log[-1])
        self.assertEqual(self.backup(online=True), EXIT_OK)

    def test_refuses_without_release_or_state(self) -> None:
        (self.host.root / "opt/watchpost/storage/current").unlink()
        self.assertEqual(self.backup(), EXIT_REFUSED)

    def test_component_failure_is_reported(self) -> None:
        self.c.fail = {"run-component:backup": (1,)}
        self.assertEqual(self.backup(), EXIT_FAILED)
        self.assertNotIn("storage", records.load(self.sb.state))
        self.assertEqual(json.loads((self.sb.state / "history.jsonl").read_text())["outcome"], "failed")


class RestoreTests(Base):
    def make_archive(self) -> str:
        self.backup()
        return records.load(self.sb.state)["storage"]["last_backup"]["path"]

    def test_restore_verifies_then_restores_and_does_not_start(self) -> None:
        path = self.make_archive()
        (self.host.real(self.desc.state_dir) / "data.txt").write_text("damaged")
        self.c.log.clear()
        self.assertEqual(self.restore(path, replace=True), EXIT_OK)
        self.assertEqual(self.c.log, ["run-component:verify", "run-component:restore"])
        self.assertEqual((self.host.real(self.desc.state_dir) / "data.txt").read_text(), "data-v1")
        self.assertNotIn("systemctl:start", self.c.log)
        self.assertIn("not started", self.log[-1])

    def test_refuses_while_running_and_for_foreign_paths(self) -> None:
        path = self.make_archive()
        self.host.units["watchpost-storage.service"]["active"] = "active"
        self.assertEqual(self.restore(path), EXIT_REFUSED)
        self.host.units["watchpost-storage.service"]["active"] = "inactive"
        self.assertEqual(self.restore("/tmp/x.tar"), EXIT_REFUSED)

    def test_warnings_give_exit_three_and_are_printed(self) -> None:
        path = self.make_archive()
        self.c.restore_warnings = ["credentials missing: camera-front-door"]
        self.assertEqual(self.restore(path), backups.EXIT_WARNINGS)
        self.assertIn("warning: credentials missing", "\n".join(self.log))

    def test_failed_restore(self) -> None:
        path = self.make_archive()
        self.c.fail = {"run-component:restore": (1,)}
        self.assertEqual(self.restore(path), EXIT_FAILED)


class StatusTests(Base):
    def test_status_shows_layouts_and_last_backup(self) -> None:
        text = "\n".join(status.collect(self.desc, self.host, self.sb.state))
        self.assertIn("last backup: none recorded", text)
        self.assertIn("layout: state 1, media unknown, release", text)
        self.backup()
        text = "\n".join(status.collect(self.desc, self.host, self.sb.state))
        self.assertIn("last backup: manual", text)
        self.assertIn("tls certificate: not installed", text)


if __name__ == "__main__":
    unittest.main()
