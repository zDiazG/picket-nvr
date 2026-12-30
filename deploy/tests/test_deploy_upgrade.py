"""upgrade and rollback against a fake component, with an injected failure at every step."""

from __future__ import annotations

import contextlib
import io
import json
import stat
import unittest
from pathlib import Path
from unittest import mock

import deploy_fakes as fakes
from picket_deploy import apply as apply_module
from picket_deploy import cli, component, records, status, upgrade
from picket_deploy.host import HostAccessError
from picket_deploy.apply import EXIT_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_REFUSED

ARCHIVE_PREFIX = "/var/lib/picket/deploy/backups/pre-upgrade-"


class Base(unittest.TestCase):
    layout_release: int | None = 2
    migrate = True

    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host, self.desc = self.sb.host, self.sb.desc
        fakes.add_credentials(self.host, self.desc)
        self.log: list[str] = []

    def component(self, **kwargs) -> fakes.FakeComponent:
        active = kwargs.pop("active", True)
        c = fakes.FakeComponent(self.host, self.desc, **kwargs)
        c.lifecycle_setup(self.layout_release, self.migrate, active=active)
        return c

    def go(self, c, **kwargs) -> int:
        return upgrade.upgrade(self.desc, self.host, c, self.sb.state, health_timeout=0, out=self.log.append, **kwargs)

    def current(self) -> str | None:
        return self.host.readlink("/opt/picket/storage/current")

    def data(self) -> str:
        return (self.host.real(self.desc.state_dir) / "data.txt").read_text()

    def format(self) -> str:
        return (self.host.real(self.desc.state_dir) / "FORMAT").read_text().strip()

    def active(self) -> str:
        return self.host.units["picket-storage.service"]["active"]

    def history(self) -> list[dict]:
        return [json.loads(line) for line in (self.sb.state / "history.jsonl").read_text().splitlines()]


class UpgradeSuccessTests(Base):
    def test_full_order_and_result(self) -> None:
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertEqual([k for k in c.log if k != "make-dir"],
                         ["systemctl:stop", "run-component:backup", "run-component:verify", "install-tree",
                          "run-component:migrate", "set-symlink", "systemctl:start"])
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")
        self.assertEqual((self.data(), self.format(), self.active()), ("data-v1+migrated", "2", "active"))
        record = records.load(self.sb.state)["storage"]
        self.assertEqual((record["current"], record["previous"], record["layout"]), ("0.1.0", "0.0.9", 2))
        self.assertTrue(record["pre_upgrade_backup"]["path"].startswith(ARCHIVE_PREFIX))
        self.assertEqual(record["last_backup"]["kind"], "pre-upgrade")
        last = self.history()[-1]
        self.assertEqual((last["command"], last["outcome"]), ("upgrade", "ok"))
        self.assertIn("layout 1 to 2", last["detail"])

    def test_backup_runs_with_the_old_release_and_migrate_with_the_new_one(self) -> None:
        seen = []
        c = self.component()
        original = c.run
        c.run = lambda step: (seen.append((c.key(step), step.args[1] if step.verb == "run-component" else None)), original(step))[1]
        self.go(c)
        self.assertEqual(dict(seen)["run-component:backup"], "/opt/picket/storage/0.0.9")
        self.assertEqual(dict(seen)["run-component:migrate"], "/opt/picket/storage/0.1.0")

    def test_same_layout_still_runs_migrate_when_present_and_idempotent_when_absent(self) -> None:
        self.migrate = False
        self.layout_release = 1
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertNotIn("run-component:migrate", c.log)
        self.assertEqual(self.data(), "data-v1")

    def test_a_stopped_unit_stays_stopped_and_nothing_is_started(self) -> None:
        c = self.component(active=False)
        self.host.units["picket-storage.service"]["active"] = "inactive"
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertNotIn("systemctl:start", c.log)
        self.assertNotIn("systemctl:stop", c.log)
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")

    def test_start_flag_starts_a_stopped_unit(self) -> None:
        c = self.component()
        self.host.units["picket-storage.service"]["active"] = "inactive"
        self.assertEqual(self.go(c, start=True), EXIT_OK)
        self.assertEqual(self.active(), "active")

    def test_already_at_the_version_is_a_noop(self) -> None:
        c = self.component()
        c.do_install_tree(f"{fakes.SOURCE}/src", "/opt/picket/storage/0.1.0")
        c.do_set_symlink("/opt/picket/storage/current", "/opt/picket/storage/0.1.0")
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertEqual(c.log, [])
        self.assertIn("nothing to do", self.log[-1])


FAILURES = (
    # key, expect the backup to be restored, expect the old release to be back running
    ("systemctl:stop", False),
    ("run-component:backup", False),
    ("run-component:verify", False),
    ("install-tree", False),
    ("run-component:migrate", True),
    ("set-symlink", True),
    ("systemctl:start", True),
)


class UpgradeFailureTests(Base):
    def check_recovered(self, c, restored: bool, outcome: str = "rolled-back") -> None:
        self.assertEqual(self.current(), "/opt/picket/storage/0.0.9")
        self.assertEqual((self.data(), self.format(), self.active()), ("data-v1", "1", "active"))
        self.assertEqual(bool(c.restored), restored)
        self.assertEqual(self.history()[-1]["outcome"], outcome)
        self.assertNotIn("storage", records.load(self.sb.state))

    def test_injected_failure_at_each_step_restores_and_switches_back(self) -> None:
        for key, restored in FAILURES:
            with self.subTest(step=key):
                self.tearDown_sandbox()
                c = self.component(fail={key: (1,)})
                self.assertEqual(self.go(c), EXIT_FAILED, key)
                self.check_recovered(c, restored)
                self.assertIn("rolled back to 0.0.9", self.log[-1])

    def test_unhealthy_new_version_rolls_back(self) -> None:
        c = self.component(silent_start=(1,))
        self.assertEqual(self.go(c), EXIT_FAILED)
        self.check_recovered(c, True)
        self.assertIn("health check failed", "\n".join(self.log))
        self.assertEqual(c.counts["systemctl:start"], 2)

    def test_failure_before_migration_does_not_restore(self) -> None:
        c = self.component(fail={"install-tree": (1,)})
        self.go(c)
        self.assertNotIn("run-component:restore", c.log)
        self.assertEqual(c.log.count("systemctl:start"), 1)

    def test_old_version_unhealthy_after_recovery_is_reported(self) -> None:
        c = self.component(fail={"run-component:migrate": (1,)}, silent_start=(1,))
        self.assertEqual(self.go(c), EXIT_FAILED)
        self.assertEqual(self.history()[-1]["outcome"], "rollback-unhealthy")
        self.assertIn("not healthy", self.log[-1])

    def test_failed_restore_stops_and_reports_uncertain_state(self) -> None:
        c = self.component(fail={"run-component:migrate": (1,), "run-component:restore": (1,)})
        self.assertEqual(self.go(c), EXIT_FAILED)
        self.assertEqual(self.history()[-1]["outcome"], "recovery-failed")
        self.assertEqual(self.active(), "inactive")
        self.assertIn("recovery failed", self.log[-1])
        self.assertIn("pre-upgrade-", self.log[-1])
        self.assertEqual(c.log.count("systemctl:start"), 0)

    def tearDown_sandbox(self) -> None:
        if getattr(self, "_used", False):
            self.sb.close()
            self.setUp()
        self._used = True


class RecordedSwitchTests(Base):
    """The record names the backup before the link moves; recovery covers any exception; a rerun
    refuses an unfinished upgrade and a link that disagrees with the record."""

    def test_the_backup_and_the_upgrade_are_recorded_before_the_link_moves(self) -> None:
        c = self.component()
        seen = {}
        original = c.do_set_symlink

        def spy(link, target):
            seen["record"] = records.load(self.sb.state)["storage"]
            return original(link, target)

        c.do_set_symlink = spy
        self.assertEqual(self.go(c), EXIT_OK)
        record = seen["record"]
        self.assertTrue(record["pre_upgrade_backup"]["path"].startswith(ARCHIVE_PREFIX))
        self.assertEqual((record["upgrading"]["from"], record["upgrading"]["to"]), ("0.0.9", "0.1.0"))
        self.assertEqual(record["previous"], "0.0.9")
        self.assertIsNone(records.load(self.sb.state)["storage"]["upgrading"], "cleared once the upgrade is done")

    def test_a_non_runner_error_at_the_switch_moves_back_to_the_previous_release(self) -> None:
        c = self.component()
        original = c.do_set_symlink

        failures = []

        def moved_then_failed(link, target):
            if not failures:   # only the switch fails; the switch back must work
                failures.append(link)
                original(link, target)
                raise OSError("link moved, then the step reported a failure")
            return original(link, target)

        c.do_set_symlink = moved_then_failed
        self.assertEqual(self.go(c), EXIT_FAILED)
        self.assertTrue(c.restored)
        self.assertIn("Traceback", "\n".join(self.log), "an error that is not a runner failure prints its traceback")
        self.assertIn("rolled back to 0.0.9", self.log[-1])
        self.assertEqual(self.current(), "/opt/picket/storage/0.0.9")
        self.assertEqual((self.data(), self.format(), self.active()), ("data-v1", "1", "active"))
        self.assertEqual(self.history()[-1]["outcome"], "rolled-back")
        self.assertNotIn("storage", records.load(self.sb.state))

    def test_a_non_runner_error_in_the_health_step_moves_back_to_the_previous_release(self) -> None:
        c = self.component()
        real_health = upgrade.component.health
        calls = []

        def crashing_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("status probe crashed")
            return real_health(*args, **kwargs)

        with mock.patch.object(upgrade.component, "health", crashing_once):
            self.assertEqual(self.go(c), EXIT_FAILED)
        self.assertEqual(self.current(), "/opt/picket/storage/0.0.9")
        self.assertEqual((self.data(), self.format(), self.active()), ("data-v1", "1", "active"))
        self.assertEqual(self.history()[-1]["outcome"], "rolled-back")
        self.assertNotIn("storage", records.load(self.sb.state))

    def test_a_rerun_after_the_link_moved_refuses_and_rollback_recovers(self) -> None:
        c = self.component()
        original = c.do_set_symlink

        def die_after_the_switch(link, target):
            original(link, target)
            raise KeyboardInterrupt  # the process dies: no recovery runs

        c.do_set_symlink = die_after_the_switch
        with self.assertRaises(KeyboardInterrupt):
            self.go(c)
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")
        self.assertEqual(records.load(self.sb.state)["storage"]["upgrading"]["to"], "0.1.0")

        rerun = fakes.FakeComponent(self.host, self.desc)   # the fixture is already in place
        self.assertEqual(self.go(rerun), EXIT_REFUSED)
        self.assertEqual(rerun.log, [])
        text = "\n".join(self.log)
        self.assertIn("did not finish", text)
        self.assertNotIn("nothing to do", text)
        self.assertIn("rollback --yes restores the backup taken before the upgrade and returns to 0.0.9", text)

        back = fakes.FakeComponent(self.host, self.desc)
        self.assertEqual(upgrade.rollback(self.desc, self.host, back, self.sb.state, yes=True, health_timeout=0,
                                          out=self.log.append), EXIT_OK)
        self.assertEqual((self.current(), self.data(), self.format()), ("/opt/picket/storage/0.0.9", "data-v1", "1"))

    def test_a_link_and_record_that_disagree_are_refused_not_nothing_to_do(self) -> None:
        self.assertEqual(self.go(self.component()), EXIT_OK)
        records.update_component(self.sb.state, "storage", current="0.0.9")
        rerun = fakes.FakeComponent(self.host, self.desc)
        self.assertEqual(self.go(rerun), EXIT_REFUSED)
        self.assertNotIn("nothing to do", "\n".join(self.log))
        self.assertEqual(rerun.log, [])

        self.log.clear()
        records.update_component(self.sb.state, "storage", current="0.1.0")
        self.host.real("/opt/picket/storage/current").unlink()
        self.host.real("/opt/picket/storage/current").symlink_to("/opt/picket/storage/0.0.9")
        self.assertEqual(self.go(fakes.FakeComponent(self.host, self.desc)), EXIT_REFUSED)
        self.assertIn("the record says 0.1.0", "\n".join(self.log))

    def test_a_death_after_the_unit_stops_is_cleared_by_a_rerun_that_starts_the_unit(self) -> None:
        c = self.component()
        original = c.do_systemctl

        def die_after_the_stop(action, unit=""):
            original(action, unit)
            if action == "stop":
                raise KeyboardInterrupt  # no backup yet: the process dies with the unit stopped

        c.do_systemctl = die_after_the_stop
        with self.assertRaises(KeyboardInterrupt):
            self.go(c)
        self.assertEqual(self.active(), "inactive")
        self.assertEqual(self.current(), "/opt/picket/storage/0.0.9")
        entry = records.load(self.sb.state)["storage"]
        self.assertTrue(entry["upgrading"]["was_active"], "the marker says the unit was running")
        self.assertIsNone(entry["pre_upgrade_backup"])

        rerun = fakes.FakeComponent(self.host, self.desc)
        self.assertEqual(self.go(rerun), EXIT_REFUSED)
        self.assertEqual(rerun.log[:1], ["systemctl:start"], "the rerun starts the unit and changes nothing else")
        self.assertIn("no migration ran; the new release directory may exist", "\n".join(self.log))
        self.assertNotIn("install-tree", rerun.log)
        self.assertEqual(self.active(), "active")
        self.assertEqual((self.current(), self.data(), self.format()), ("/opt/picket/storage/0.0.9", "data-v1", "1"))
        self.assertIsNone(records.load(self.sb.state)["storage"]["upgrading"])
        self.assertEqual(self.history()[-1]["outcome"], "resumed")

        self.assertEqual(self.go(fakes.FakeComponent(self.host, self.desc)), EXIT_OK, "a new run upgrades")
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")

    def test_a_death_during_the_migration_is_rolled_back_from_the_record(self) -> None:
        c = self.component()
        original = c.do_run_component

        def die_after_the_migration(action, *args):
            result = original(action, *args)
            if action == "migrate":
                raise KeyboardInterrupt  # the data has been migrated; the link has not moved
            return result

        c.do_run_component = die_after_the_migration
        with self.assertRaises(KeyboardInterrupt):
            self.go(c)
        self.assertEqual((self.current(), self.format()), ("/opt/picket/storage/0.0.9", "2"))
        entry = records.load(self.sb.state)["storage"]
        self.assertIsNotNone(entry["pre_upgrade_backup"])
        self.assertTrue(entry["upgrading"]["was_active"])

        rerun = fakes.FakeComponent(self.host, self.desc)
        self.assertEqual(self.go(rerun), EXIT_REFUSED)
        self.assertEqual(rerun.log, [], "a rerun never restores or starts on its own once a backup exists")
        self.assertIn("rollback --yes restores the backup", "\n".join(self.log))

        back = fakes.FakeComponent(self.host, self.desc)
        self.assertEqual(upgrade.rollback(self.desc, self.host, back, self.sb.state, yes=True, health_timeout=0,
                                          out=self.log.append), EXIT_OK)
        self.assertEqual((self.current(), self.data(), self.format(), self.active()),
                         ("/opt/picket/storage/0.0.9", "data-v1", "1", "active"))
        self.assertIsNone(records.load(self.sb.state)["storage"]["upgrading"])


class ExistingReleaseTests(Base):
    """A release directory that already exists is reused only while it matches its own record."""

    def test_a_directory_that_matches_its_record_is_reused(self) -> None:
        c = self.component()
        c.do_install_tree(f"{fakes.SOURCE}/src", "/opt/picket/storage/0.1.0")
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")

    def test_a_directory_that_differs_from_its_record_is_refused_before_the_unit_stops(self) -> None:
        c = self.component()
        c.do_install_tree(f"{fakes.SOURCE}/src", "/opt/picket/storage/0.1.0")
        (self.host.real("/opt/picket/storage/0.1.0/picket_storage/__init__.py")).write_text("TAMPERED = 1\n")
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertNotIn("systemctl:stop", c.log)
        self.assertIn("differs from its .tree-sha256 record", "\n".join(self.log))
        self.assertEqual((self.current(), self.active()), ("/opt/picket/storage/0.0.9", "active"))
        self.assertIsNone(records.load(self.sb.state).get("storage", {}).get("upgrading"))

    def test_a_directory_without_a_record_is_refused_before_the_unit_stops(self) -> None:
        c = self.component()
        self.host.real("/opt/picket/storage/0.1.0/picket_storage").mkdir(parents=True)
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertNotIn("systemctl:stop", c.log)
        self.assertIn("exists without its .tree-sha256 record", "\n".join(self.log))
        self.assertEqual(self.active(), "active")


class UpgradeRefusalTests(Base):
    def test_missing_credential_refuses_before_the_unit_stops(self) -> None:
        component = self.component()
        self.host.missing_credentials.add(f"{self.desc.credentials_dir}/storage-tls-key")
        self.assertEqual(self.go(component), EXIT_REFUSED)
        self.assertIn("/etc/picket/credentials/storage-tls-key", "\n".join(self.log))
        self.assertNotIn("systemctl:stop", component.log)
        self.assertEqual(self.active(), "active")

    def refused(self, c) -> None:
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertEqual([k for k in c.log], [])
        self.assertEqual(self.current(), "/opt/picket/storage/0.0.9")

    def test_data_newer_than_the_release(self) -> None:
        c = self.component()
        (self.host.real(self.desc.state_dir) / "FORMAT").write_text("3\n")
        self.refused(c)
        self.assertIn("Downgrades are not supported", "\n".join(self.log))

    def test_media_marker_newer_than_the_release(self) -> None:
        c = self.component()
        self.host.real(self.desc.marker_path).write_text('version = 5\ncomponent = "storage"\n')
        self.refused(c)

    def test_migration_needed_but_not_shipped(self) -> None:
        self.migrate = False
        self.refuse_with("ships no migration")

    def refuse_with(self, text: str) -> None:
        c = self.component()
        self.refused(c)
        self.assertIn(text, "\n".join(self.log))

    def test_missing_release_layout_is_assumed_one_with_a_note(self) -> None:
        self.layout_release = None
        self.migrate = False
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertIn("declares no layout version", "\n".join(self.log))

    def test_missing_format_file_is_assumed_one_with_a_note(self) -> None:
        c = self.component()
        (self.host.real(self.desc.state_dir) / "FORMAT").unlink()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertIn("no FORMAT file", "\n".join(self.log))

    def test_nothing_installed(self) -> None:
        c = self.component()
        (self.host.root / "opt/picket/storage/current").unlink()
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertIn("run apply first", self.log[-1])

    def test_same_version_with_other_content(self) -> None:
        c = self.component()
        c.do_install_tree(f"{fakes.SOURCE}/src", "/opt/picket/storage/0.1.0")
        (self.host.root / fakes.SOURCE.lstrip("/") / "src/picket_storage/service.py").write_text("changed\n")
        self.refused(c)
        self.assertIn("bump storage.release_version", "\n".join(self.log))

    def test_lock_held(self) -> None:
        import fcntl
        c = self.component()
        self.sb.state.mkdir(parents=True)
        with open(self.sb.state / "lock", "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertEqual(self.go(c), EXIT_LOCKED)
        self.assertEqual(c.log, [])


class HubVenvUpgradeTests(unittest.TestCase):
    """python = "venv" for the hub: each release gets its own venv before the switch. A failed build
    leaves the previous release running, and rollback refuses a previous release without a venv."""

    LOCK = "fastapi==0.163.0 \\\n    --hash=sha256:" + "a" * 64 + "\n"

    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host = self.sb.host
        self.desc = fakes.make_descriptor(fakes.HUB_TEXT + 'python = "venv"\n')
        fakes.add_credentials(self.host, self.desc)
        root = self.host.root
        source = root / "work/picket-hub"
        (source / "src/picket_hub").mkdir(parents=True)
        (source / "src/picket_hub/__init__.py").write_text("NEW = 1\n")
        (source / "requirements.lock").write_text(self.LOCK)
        (root / "opt/picket/hub/0.0.9/picket_hub").mkdir(parents=True)
        (root / "opt/picket/hub/0.0.9/picket_hub/__init__.py").write_text("OLD = 1\n")
        (root / "opt/picket/hub/current").symlink_to("/opt/picket/hub/0.0.9")
        (root / "etc/systemd/system").mkdir(parents=True, exist_ok=True)
        (root / "etc/systemd/system/picket-hub.service").write_text("[Service]\n")
        self.host.units["picket-hub.service"] = {"active": "active", "enabled": "enabled"}
        self.host.sleep = lambda seconds: None
        self.log: list[str] = []

    def component(self, **kwargs) -> fakes.FakeComponent:
        # The fake's start writes status.json to a storage state directory; hub has none here.
        return fakes.FakeComponent(self.host, self.desc, silent_start=(1, 2, 3), **kwargs)

    def go(self, c) -> int:
        return upgrade.upgrade(self.desc, self.host, c, self.sb.state, health_timeout=0, out=self.log.append)

    def current(self) -> str | None:
        return self.host.readlink("/opt/picket/hub/current")

    def test_the_venv_is_built_for_the_new_release_before_the_switch(self) -> None:
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertEqual(c.log, ["systemctl:stop", "install-tree", "install-file", "make-venv", "set-symlink",
                                 "systemctl:start"])
        self.assertEqual(self.current(), "/opt/picket/hub/0.1.0")
        self.assertTrue((self.host.real("/opt/picket/hub/0.1.0/venv/pyvenv.cfg")).exists())
        self.assertTrue((self.host.real("/opt/picket/hub/0.0.9/picket_hub")).is_dir())
        self.assertFalse((self.host.real("/opt/picket/hub/0.0.9/venv")).exists())
        self.assertEqual(self.host.units["picket-hub.service"]["active"], "active")

    def test_a_failed_venv_build_leaves_the_previous_release_running(self) -> None:
        c = self.component(fail={"make-venv": (1,)})
        self.assertEqual(self.go(c), EXIT_FAILED)
        self.assertEqual(c.log, ["systemctl:stop", "install-tree", "install-file", "make-venv", "systemctl:stop",
                                 "systemctl:start"])
        self.assertEqual(self.current(), "/opt/picket/hub/0.0.9")
        self.assertEqual(self.host.units["picket-hub.service"]["active"], "active")
        self.assertEqual(self.history()[-1]["outcome"], "rolled-back")

    def test_a_missing_lock_is_refused_before_the_unit_stops(self) -> None:
        (self.host.root / "work/picket-hub/requirements.lock").unlink()
        c = self.component()
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertEqual(c.log, [])
        self.assertIn("no requirements.lock", " ".join(self.log))
        self.assertEqual(self.current(), "/opt/picket/hub/0.0.9")

    def test_rollback_refuses_a_previous_release_without_a_venv(self) -> None:
        self.assertEqual(self.go(self.component()), EXIT_OK)
        records.update_component(self.sb.state, "hub", previous="0.0.9", pre_upgrade_backup={
            "path": "/var/lib/picket/deploy/backups/x.tar", "from": "0.0.9", "to": "0.1.0", "time": "t"})
        (self.host.root / "opt/picket/hub/0.0.9/venv").mkdir(exist_ok=True)
        c = self.component()
        self.assertEqual(upgrade.rollback(self.desc, self.host, c, self.sb.state, yes=True, health_timeout=0,
                                          out=self.log.append), EXIT_REFUSED)
        self.assertIn("has no venv", " ".join(self.log))
        self.assertEqual(c.log, [])

    def history(self) -> list[dict]:
        return [json.loads(line) for line in (self.sb.state / "history.jsonl").read_text().splitlines()]


class RollbackTests(Base):
    def upgraded(self):
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        (self.host.real(self.desc.state_dir) / "data.txt").write_text("written-after-upgrade")
        c.log.clear()
        return c

    def back(self, c, **kwargs) -> int:
        return upgrade.rollback(self.desc, self.host, c, self.sb.state, health_timeout=0, out=self.log.append, **kwargs)

    def test_requires_confirmation_because_it_discards_data(self) -> None:
        c = self.upgraded()
        self.assertEqual(self.back(c), EXIT_REFUSED)
        self.assertIn("--yes", self.log[-1])
        self.assertEqual(c.log, [])

    def test_restores_the_pre_upgrade_backup_and_switches_back(self) -> None:
        c = self.upgraded()
        self.assertEqual(self.back(c, yes=True), EXIT_OK)
        self.assertEqual(c.log, ["systemctl:stop", "run-component:restore", "set-symlink", "systemctl:start"])
        self.assertEqual((self.current(), self.data(), self.format(), self.active()),
                         ("/opt/picket/storage/0.0.9", "data-v1", "1", "active"))
        record = records.load(self.sb.state)["storage"]
        self.assertEqual((record["current"], record["rolled_back_from"]), ("0.0.9", "0.1.0"))
        self.assertIsNone(record["pre_upgrade_backup"])
        self.assertEqual(self.history()[-1]["command"], "rollback")
        self.assertEqual(self.back(c, yes=True), EXIT_REFUSED)  # nothing left to roll back to

    def test_refuses_without_a_recorded_backup(self) -> None:
        c = self.component()
        self.assertEqual(self.back(c, yes=True), EXIT_REFUSED)
        self.assertIn("no pre-upgrade backup", self.log[-1])

    def test_refuses_when_the_version_moved(self) -> None:
        c = self.upgraded()
        c.do_set_symlink("/opt/picket/storage/current", "/opt/picket/storage/0.0.9")
        self.assertEqual(self.back(c, yes=True), EXIT_REFUSED)
        self.assertIn("belongs to the upgrade to 0.1.0", self.log[-1])

    def test_refuses_when_the_previous_release_is_gone(self) -> None:
        c = self.upgraded()
        import shutil
        shutil.rmtree(self.host.real("/opt/picket/storage/0.0.9"))
        self.assertEqual(self.back(c, yes=True), EXIT_REFUSED)
        self.assertIn("no longer installed", self.log[-1])

    def test_failed_restore_reports_and_keeps_the_record(self) -> None:
        c = self.upgraded()
        c.fail = {"run-component:restore": (1,)}
        self.assertEqual(self.back(c, yes=True), EXIT_FAILED)
        self.assertEqual(self.history()[-1]["outcome"], "failed")
        self.assertIsNotNone(records.load(self.sb.state)["storage"]["pre_upgrade_backup"])
        self.assertEqual(self.current(), "/opt/picket/storage/0.1.0")


class RestoreTargetTests(unittest.TestCase):
    def test_the_restore_step_never_names_the_live_media_root(self) -> None:
        desc = fakes.make_descriptor()
        step = component.restore_step(desc, "/opt/picket/storage/0.0.9", "/var/lib/picket/deploy/backups/a.tar",
                                      replace=True)
        self.assertNotIn(desc.media_root, step.args)
        self.assertEqual(step.args[-1], "--replace")


class CliTests(Base):
    def call(self, *argv: str):
        path = self.sb.state.parent / "host.toml"
        path.write_text(fakes.DESCRIPTOR_TEXT)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([*argv, "-d", str(path), "--state-dir", str(self.sb.state)], host=self.host)
        return code, err.getvalue()

    def test_print_root_commands_is_refused_for_upgrade(self) -> None:
        code, err = self.call("upgrade", "--print-root-commands")
        self.assertEqual(code, apply_module.EXIT_REFUSED)
        self.assertIn("not available", err)

    def test_non_interactive_without_the_sudo_rule_fails_before_any_work(self) -> None:
        self.host.uid = 1000
        code, err = self.call("upgrade", "--non-interactive", "--helper", "/nonexistent/picket-root-helper")
        self.assertEqual(code, apply_module.EXIT_REFUSED)
        self.assertIn("NOPASSWD", err)


class HelperComponentTests(unittest.TestCase):
    """The run-component verb. The component is caller-controlled code, so it must only ever start
    through the privilege drop, inside a private stage, and root must treat what it leaves behind
    as untrusted. The command itself is faked; the fake refuses any command without the drop."""

    USER = "picket-storage"

    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        root = self.sb.root
        for path in ("opt/picket/storage/0.1.0/picket_storage", "etc/picket", "etc/picket/storage.d",
                     "var/lib/picket/storage", "var/lib/picket/deploy/backups", "etc/picket/credentials"):
            (root / path).mkdir(parents=True, exist_ok=True)
        (root / "opt/picket/storage/0.1.0/picket_storage/backup.py").write_text("raise SystemExit('planted')\n")
        (root / "etc/picket/storage.toml").write_text("schema = 1\n")
        (root / "etc/picket/storage.d/10.toml").write_text("a = 1\n")
        (root / "etc/picket/credentials/cam-1").write_text("TOP-SECRET")
        (root / "etc/picket/root-helper.toml").write_text('media_roots = ["/srv/picket-media"]\n')
        (root / "var/lib/picket/deploy/backups/a.tar").write_text("archive-bytes")
        (root / "var/lib/picket/storage/db.sqlite3").write_text("x")
        self.runs: list[list[str]] = []
        self.stages: list[Path] = []
        self.code = 0
        self.effect = lambda rest: None
        self.sb.helper._capture = self.capture
        self.refused = self.sb.helper_module.Refused
        self.rel = "/opt/picket/storage/0.1.0"
        self.archive = "/var/lib/picket/deploy/backups/a.tar"

    def capture(self, argv):
        if argv[:1] != ["setpriv"] or "--" not in argv:
            raise AssertionError(f"component started without the privilege drop: {argv[:4]}")
        self.runs.append(argv)
        rest = argv[argv.index("--") + 1:]
        self.stages.append(Path(dict(a.split("=", 1) for a in rest if a.startswith("TMPDIR="))["TMPDIR"]))
        self.effect(rest)
        return self.code, "report", "boom\nlast line"

    def run_c(self, *args):
        return self.sb.helper.dispatch(["run-component", *args])

    def backup_args(self, output="/var/lib/picket/deploy/backups/new.tar", user=USER):
        return ("backup", self.rel, "/etc/picket/storage.toml", "/etc/picket/storage.d",
                "/var/lib/picket/storage", output, "/etc/picket/credentials", user)

    def restore_args(self, *extra):
        # No media root argument: storage restores into a scratch root the helper makes in its stage.
        return ("restore", self.rel, self.archive, "/var/lib/picket/storage", "/etc/picket",
                "/etc/picket/credentials", self.USER, *extra)

    @staticmethod
    def value(rest, flag):
        return rest[rest.index(flag) + 1]

    def assert_dropped(self, argv, user=USER) -> None:
        self.assertEqual(argv[:8], ["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups", "--no-new-privs",
                                    "--inh-caps=-all", "--bounding-set=-all", "--"])
        self.assertEqual(argv[8:10], ["env", "-i"])

    def test_every_action_runs_through_the_privilege_drop(self) -> None:
        def write_archive(rest):
            if "create" in rest:
                Path(self.value(rest, "--output")).write_text("made")
        self.effect = write_archive
        calls = [self.backup_args(), ("verify", self.rel, self.archive, self.USER),
                 ("migrate", self.rel, "/etc/picket/storage.toml", "/var/lib/picket/storage", self.USER),
                 self.restore_args("--replace")]
        for args in calls:
            with self.subTest(args[0]):
                self.runs.clear()
                self.run_c(*args)
                self.assert_dropped(self.runs[0])

    def test_planted_component_code_never_starts_as_root(self) -> None:
        # The release tree holds a planted picket_storage/backup.py. Whatever it does, the only
        # command line that can reach it is the dropped one: the fake raises for anything else.
        self.run_c("verify", self.rel, self.archive, self.USER)
        self.assertIn("picket_storage.backup", self.runs[0])
        self.assert_dropped(self.runs[0])
        for user in ("root", "mallory", "picket-"):
            with self.subTest(user), self.assertRaises(self.refused):
                self.run_c("verify", self.rel, self.archive, user)
        self.assertEqual(len(self.runs), 1)

    def test_migrate_refuses_root(self) -> None:
        with self.assertRaises(self.refused):
            self.run_c("migrate", self.rel, "/etc/picket/storage.toml", "/var/lib/picket/storage", "root")

    def test_backup_stages_inputs_and_copies_the_archive_out_as_root(self) -> None:
        seen = {}

        def effect(rest):
            out = Path(self.value(rest, "--output"))
            out.write_text("archive-made-by-component")
            cfg, creds = Path(self.value(rest, "--config")), Path(self.value(rest, "--credentials-dir"))
            seen.update(config=cfg.read_text(), dropin=sorted(p.name for p in Path(self.value(rest, "--dropin-dir")).iterdir()),
                        creds={p.name: p.read_text() for p in creds.iterdir()}, state=self.value(rest, "--state-dir"),
                        argv=" ".join(rest))
            seen["stage"] = out.parent.parent
        self.effect = effect
        out = self.run_c(*self.backup_args())
        final = self.sb.root / "var/lib/picket/deploy/backups/new.tar"
        self.assertEqual(final.read_text(), "archive-made-by-component")
        self.assertEqual(stat.S_IMODE(final.stat().st_mode), 0o600)
        self.assertEqual(out, "report")
        self.assertEqual(seen["config"], "schema = 1\n")
        self.assertEqual(seen["dropin"], ["10.toml"])
        self.assertEqual(seen["creds"], {"cam-1": ""})  # names only, never the secret
        self.assertNotIn("TOP-SECRET", seen["argv"])
        self.assertNotIn("/etc/picket/credentials", seen["argv"])
        self.assertFalse(seen["stage"].exists(), "the stage is removed")

    def test_backup_refuses_an_output_link_planted_in_the_stage(self) -> None:
        secret = self.sb.root / "etc/picket/credentials/cam-1"

        def effect(rest):
            out = Path(self.value(rest, "--output"))
            out.symlink_to(secret)
        self.effect = effect
        with self.assertRaises(self.sb.helper_module.Failed):
            self.run_c(*self.backup_args())
        self.assertFalse((self.sb.root / "var/lib/picket/deploy/backups/new.tar").exists())

    def test_verify_runs_on_a_copy_in_the_stage(self) -> None:
        def effect(rest):
            self.assertEqual(Path(rest[-1]).read_text(), "archive-bytes")
            self.assertNotEqual(rest[-1], str(self.sb.root / self.archive.lstrip("/")))
        self.effect = effect
        self.run_c("verify", self.rel, self.archive, self.USER)

    def test_restore_installs_what_the_stage_holds_with_root_owned_config(self) -> None:
        self.code = 3

        def effect(rest):
            state, config = Path(self.value(rest, "--state-dir")), Path(self.value(rest, "--config-dir"))
            state.mkdir()
            (state / "db.sqlite3").write_text("restored-db")
            (config / "storage.toml").write_text("restored = 1\n")
            (config / "storage.d").mkdir()
            (config / "storage.d" / "10.toml").write_text("b = 2\n")
            self.assertEqual(sorted(p.name for p in Path(self.value(rest, "--credentials-dir")).iterdir()), ["cam-1"])
        self.effect = effect
        self.assertEqual(self.run_c(*self.restore_args("--replace")), "report")
        root = self.sb.root
        self.assertEqual((root / "var/lib/picket/storage/db.sqlite3").read_text(), "restored-db")
        self.assertEqual((root / "etc/picket/storage.toml").read_text(), "restored = 1\n")
        self.assertEqual((root / "etc/picket/storage.d/10.toml").read_text(), "b = 2\n")
        self.assertEqual(stat.S_IMODE((root / "etc/picket/storage.toml").stat().st_mode), 0o640)
        self.assertEqual(self.sb.host.owners.get("/var/lib/picket/storage/db.sqlite3"), (self.USER, self.USER))
        self.assertTrue(list((root / "var/lib/picket").glob("storage.replaced-*")), "old state moved aside")
        self.assertTrue(list((root / "etc/picket").glob("storage.toml.replaced-*")))
        self.assertFalse(self.stages[0].exists())

    def test_storage_restore_runs_against_an_empty_scratch_media_root(self) -> None:
        seen = {}

        def effect(rest):
            scratch = Path(self.value(rest, "--media-root"))
            seen["path"] = str(scratch)
            seen["empty"] = scratch.is_dir() and not any(scratch.iterdir())
        self.effect = effect
        self.code = 3   # the storage restore reports the missing media as a warning and exits 3
        self.assertEqual(self.run_c(*self.restore_args("--replace")), "report")
        self.assertTrue(seen["empty"], "the scratch media root exists and is empty")
        self.assertNotIn("/srv/picket-media", seen["path"])
        self.code = 2
        with self.assertRaises(self.sb.helper_module.Failed):
            self.run_c(*self.restore_args("--replace"))

    def test_restore_without_replace_refuses_before_running_anything(self) -> None:
        with self.assertRaises(self.sb.helper_module.Failed):
            self.run_c(*self.restore_args())
        self.assertEqual(self.runs, [])

    def test_restore_never_follows_a_link_the_component_left_in_the_stage(self) -> None:
        secret = self.sb.root / "etc/picket/credentials/cam-1"

        def effect(rest):
            config = Path(self.value(rest, "--config-dir"))
            (config / "storage.toml").symlink_to(secret)
            (config / "storage.d").symlink_to(secret.parent)
        self.effect = effect
        self.run_c(*self.restore_args("--replace"))
        installed = self.sb.root / "etc/picket/storage.toml"
        self.assertEqual(installed.read_text(), "schema = 1\n", "the existing file is untouched")
        self.assertFalse(list((self.sb.root / "etc/picket").glob("*.replaced-*")))

    def test_failure_reports_the_last_line_only_and_cleans_the_stage(self) -> None:
        self.code = 2
        with self.assertRaises(self.sb.helper_module.Failed) as ctx:
            self.run_c("verify", self.rel, self.archive, self.USER)
        self.assertIn("last line", str(ctx.exception))
        self.assertNotIn("boom", str(ctx.exception))
        self.assertFalse(self.stages[0].exists())

    def test_refusals(self) -> None:
        archive = self.archive
        cases = [
            ("unknown action", ("shell", self.rel)),
            ("release outside", ("verify", "/tmp/evil", archive, self.USER)),
            ("release is not a directory", ("verify", "/opt/picket/storage/9.9.9", archive, self.USER)),
            ("archive outside layout", ("verify", self.rel, "/etc/passwd", self.USER)),
            ("archive missing", ("verify", self.rel, "/var/lib/picket/deploy/backups/none.tar", self.USER)),
            ("traversal", ("verify", self.rel, "/var/lib/picket/../../etc/passwd", self.USER)),
            ("existing output", self.backup_args(output=archive)),
            ("backup as root", self.backup_args(user="root")),
            ("old form with a media root", ("restore", self.rel, archive, "/var/lib/picket/storage", "/etc/picket",
                                            "/srv/other", "/etc/picket/credentials", self.USER)),
            ("config dir outside", ("restore", self.rel, archive, "/var/lib/picket/storage", "/var/lib/picket",
                                    "/etc/picket/credentials", self.USER)),
            ("bad user", ("restore", self.rel, archive, "/var/lib/picket/storage", "/etc/picket",
                          "/etc/picket/credentials", "mallory")),
            ("bad flag", self.restore_args("--force")),
            ("wrong arity", ("verify", self.rel, archive)),
        ]
        for name, args in cases:
            with self.subTest(name), self.assertRaises(self.refused):
                self.run_c(*args)
        # A media root named by the caller is an extra argument, and restore accepts only --replace there.
        with self.assertRaisesRegex(self.refused, "unknown option"):
            self.run_c("restore", self.rel, archive, "/var/lib/picket/storage", "/etc/picket",
                       "/etc/picket/credentials", self.USER, "/srv/picket-media")
        self.assertEqual(self.runs, [])


if __name__ == "__main__":
    unittest.main()


class UnreadableFormatTests(Base):
    """The layout marker belongs to the service user. When the operator cannot read it, the upgrade
    reads it through the root helper (read-format) and applies the same checks."""

    def setUp(self) -> None:
        super().setUp()
        marker = self.host.real(self.desc.state_dir) / "FORMAT"
        real_read = self.host.read_text

        def read_text(path):
            if self.host.real(path) == marker:
                raise HostAccessError(f"{path} is not readable by this user")
            return real_read(path)

        self.host.read_text = read_text

    def test_layout_comes_from_the_root_helper_and_the_upgrade_goes_on(self) -> None:
        c = self.component()
        self.assertEqual(self.go(c), EXIT_OK)
        self.assertIn("read-state-file", c.log)
        self.assertEqual(self.current(), self.desc.install_dir)

    def test_a_newer_layout_read_through_the_helper_is_still_refused(self) -> None:
        c = self.component()
        (self.host.real(self.desc.state_dir) / "FORMAT").write_text("3\n")
        self.assertEqual(self.go(c), EXIT_REFUSED)
        self.assertIn("the data is layout 3", "\n".join(self.log))
        self.assertFalse(any(key.startswith(("systemctl", "install-tree")) for key in c.log))


class HealthReadTests(Base):
    """status.json is owned by the service user too. An unreadable health file is a failed check that
    rolls the upgrade back, and the root helper's answer counts as the file."""

    def setUp(self) -> None:
        super().setUp()
        self.component()
        status = self.host.real(self.desc.state_dir) / "status.json"
        status.write_text('{"ok": true}')
        real_read, real_mtime = self.host.read_text, self.host.mtime

        def read_text(path):
            if self.host.real(path) == status:
                raise HostAccessError(f"{path} is not readable by this user")
            return real_read(path)

        def mtime(path):
            return None if self.host.real(path) == status else real_mtime(path)

        self.host.read_text, self.host.mtime = read_text, mtime
        self.path = f"{self.desc.state_dir}/status.json"

    def test_unreadable_health_file_without_the_helper_is_a_failed_check(self) -> None:
        ok, detail = component.health(self.host, self.desc, 0, timeout=0, interval=0, now=lambda: 0.0)
        self.assertFalse(ok)
        self.assertIn("not readable by this user", detail)

    def test_the_helper_answer_is_used_for_the_health_file(self) -> None:
        def reader(path):
            self.assertEqual(path, self.path)
            return {"mtime": 10.0, "text": '{"ok": true}'}
        ok, detail = component.health(self.host, self.desc, 0, timeout=0, interval=0, now=lambda: 0.0, reader=reader)
        self.assertTrue(ok, detail)

    def test_status_reports_the_unreadable_health_file_instead_of_failing(self) -> None:
        lines = status.collect(self.desc, self.host, self.sb.state)
        text = "\n".join(lines)
        self.assertIn("status.json: not readable by this user", text)
        self.assertIn("layout:", text)
