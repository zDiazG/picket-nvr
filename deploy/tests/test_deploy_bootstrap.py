"""Bootstrap: package maps, privilege modes, manage_packages, extra sources and resume. Fakes only."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

import deploy_fakes as fakes
from picket_deploy import apply as apply_module
from picket_deploy import bootstrap, cli, component, extra_sources, packages, plan, upgrade
from picket_deploy.apply import EXIT_FAILED, EXIT_OK, EXIT_REFUSED
from picket_deploy.descriptor import parse
from picket_deploy.runner import HelperRunner, RunnerError

DUMMY_BYTES = b"not a real package"
DUMMY_SHA = hashlib.sha256(DUMMY_BYTES).hexdigest()
DUMMY = extra_sources.ExtraSource(
    key="dummy-runtime", dependency="gpu-inference", hardware=("8086:0001",),
    distributions=("debian-13",), package="dummy-runtime", version="1.0", url="https://example.invalid/dummy-runtime.deb",
    sha256=DUMMY_SHA, filename="dummy-runtime_1.0_amd64.deb")


def good_fetch(url: str, dest: Path) -> None:
    dest.write_bytes(DUMMY_BYTES)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host, self.desc = self.sb.host, self.sb.desc
        self.host.commands = set()          # fresh host: nothing installed
        self.log: list[str] = []
        self.sb.helper.extra_packages = {"dummy-runtime": frozenset({DUMMY_SHA})}

    def runner(self, euid=0, non_interactive=False, sudo_allowed=True, fail_verb=None):
        """A HelperRunner whose subprocess is the sandbox helper. Records the commands it was given."""
        self.commands: list[list[str]] = []

        def execute(command, capture_output=True, text=True):
            self.commands.append(list(command))
            if command[0] == "sudo":
                if not sudo_allowed and "-n" in command:
                    return subprocess.CompletedProcess(command, 1, "", "sudo: a password is required")
                command = command[command.index("-n") + 1:] if "-n" in command else command[1:]
            if command[1] == fail_verb:
                return subprocess.CompletedProcess(command, 1, "", "failed: injected")
            self.sb.steps_run.append(command[1])
            try:
                out = self.sb.helper.dispatch(command[1:])
            except self.sb.helper_module.Refused as exc:
                return subprocess.CompletedProcess(command, 2, "", f"refused: {exc}")
            return subprocess.CompletedProcess(command, 0, out, "")

        return HelperRunner("/usr/local/bin/picket-root-helper", self.sb.state / "staging",
                            non_interactive=non_interactive, euid=euid, runner=execute)

    def boot(self, runner=None, desc=None, **kwargs) -> int:
        return bootstrap.run(desc or self.desc, self.host, runner or self.runner(), self.sb.state,
                             out=self.log.append, entries=kwargs.pop("entries", ()), **kwargs)

    def vision_desc(self):
        return dataclasses.replace(self.desc, roles=("storage", "vision"))

    def history(self) -> list[str]:
        path = self.sb.state / "history.jsonl"
        return path.read_text().splitlines() if path.exists() else []


class PackageMapTests(unittest.TestCase):
    def test_every_distribution_maps_every_dependency(self) -> None:
        for dist in packages.DISTRIBUTIONS:
            mapped = packages.package_map(dist)
            self.assertEqual(set(mapped), {d.key for d in packages.DEPENDENCIES}, dist)
        self.assertEqual(packages.package_map("debian-12")["python3"], "python3")
        self.assertEqual(packages.package_map("ubuntu-24.04")["gpu-inference"], "intel-opencl-icd")
        self.assertEqual(packages.package_map("arch")["python3"], "python")
        self.assertEqual(packages.package_map("arch")["vaapi-driver"], "intel-media-driver")

    def test_the_helper_allows_every_mapped_package(self) -> None:
        module = fakes.load_helper_module()
        for dist in packages.DISTRIBUTIONS:
            allowed = module.PACKAGES[packages.FAMILY_OF[dist]]
            self.assertLessEqual(set(packages.package_map(dist).values()), allowed, dist)

    def test_distribution_keys(self) -> None:
        self.assertEqual(packages.distribution({"ID": "debian", "VERSION_ID": "12"}), "debian-12")
        self.assertEqual(packages.distribution({"ID": "ubuntu", "VERSION_ID": "24.04"}), "ubuntu-24.04")
        self.assertEqual(packages.distribution({"ID": "arch"}), "arch")
        self.assertIsNone(packages.distribution({"ID": "ubuntu", "VERSION_ID": "22.04"}))

    def test_classes_per_role(self) -> None:
        by_key = {d.key: d for d in packages.DEPENDENCIES}
        self.assertEqual(packages.classify(by_key["ffmpeg"], ("storage",)), "essential")
        self.assertIsNone(packages.classify(by_key["gpu-inference"], ("storage",)))
        self.assertEqual(packages.classify(by_key["gpu-inference"], ("vision",)), "optional")
        self.assertEqual(packages.classify(by_key["openssl"], ("hub",)), "essential")

    def test_extra_source_entries_match_the_helper_table(self) -> None:
        module = fakes.load_helper_module()
        for entry in extra_sources.ENTRIES:
            entry.check()
            self.assertIn(entry.sha256, module.EXTRA_PACKAGES.get(entry.package, frozenset()), entry.key)


class DescriptorTests(unittest.TestCase):
    def test_extra_sources_flag(self) -> None:
        self.assertTrue(fakes.make_descriptor().extra_sources)
        text = fakes.DESCRIPTOR_TEXT.replace('roles = ["storage"]\n', 'roles = ["storage"]\nextra_sources = false\n')
        self.assertFalse(fakes.make_descriptor(text).extra_sources)
        from picket_deploy.descriptor import DescriptorError
        with self.assertRaises(DescriptorError):
            fakes.make_descriptor(text.replace("extra_sources = false", 'extra_sources = "no"'))


class ContainerMatrixTests(unittest.TestCase):
    folder = fakes.ROOT / "tests" / "containers"

    def test_every_distribution_has_a_dockerfile_and_the_descriptor_loads(self) -> None:
        for dist in packages.DISTRIBUTIONS:
            self.assertTrue((self.folder / f"Dockerfile.{dist}").is_file(), dist)
        from picket_deploy.descriptor import load
        self.assertEqual(load(self.folder / "host.toml").roles, ("storage",))
        self.assertTrue(os.access(self.folder / "run-matrix.sh", os.X_OK))


class AssessTests(Base):
    def test_unsupported_release_is_refused(self) -> None:
        self.host.release = {"ID": "ubuntu", "VERSION_ID": "22.04"}
        self.assertEqual(self.boot(), EXIT_REFUSED)
        self.assertIn("not in the distribution matrix", "\n".join(self.log))
        self.assertEqual(self.sb.steps_run, [])

    def test_nothing_to_install(self) -> None:
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.assertEqual(self.boot(), EXIT_OK)
        self.assertIn("nothing to install", self.log[-1])
        self.assertEqual(self.sb.steps_run, [])

    def test_installs_essential_packages_as_root_without_sudo(self) -> None:
        self.assertEqual(self.boot(), EXIT_OK)
        self.assertEqual(self.sb.installed[0][-3:], ["ffmpeg", "openssl", "python3"])
        self.assertTrue(all(c[0] != "sudo" for c in self.commands))
        self.assertEqual(len(self.history()), 1)
        self.assertIn('"command": "bootstrap"', self.history()[0])

    def test_arch_uses_its_own_names(self) -> None:
        self.host.release = {"ID": "arch"}
        (self.host.root / "etc/os-release").write_text("ID=arch\n")
        self.assertEqual(self.boot(), EXIT_OK)
        self.assertEqual(self.sb.installed[0][:3], ["pacman", "-S", "--needed"])
        self.assertIn("python", self.sb.installed[0])

    def test_vision_role_lists_optional_dependencies(self) -> None:
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.assertEqual(self.boot(desc=self.vision_desc()), EXIT_OK)
        text = "\n".join(self.log)
        self.assertIn("optional, package intel-media-va-driver (software decode, fewer cameras)", text)
        self.assertEqual(self.sb.installed[0][-2:], ["intel-media-va-driver", "intel-opencl-icd"])


class PrivilegeTests(Base):
    def test_attended_lists_steps_before_running_through_sudo(self) -> None:
        self.assertEqual(self.boot(self.runner(euid=1000)), EXIT_OK)
        listed = next(i for i, m in enumerate(self.log) if "privileged steps" in m)
        ran = next(i for i, m in enumerate(self.log) if m.startswith("bootstrap: install packages"))
        self.assertLess(listed, ran)
        self.assertEqual(self.commands[0][:2], ["sudo", "/usr/local/bin/picket-root-helper"])

    def test_non_interactive_uses_sudo_n_after_checking_access(self) -> None:
        self.assertEqual(self.boot(self.runner(euid=1000, non_interactive=True), non_interactive=True), EXIT_OK)
        self.assertEqual(self.commands[0][:3], ["sudo", "-n", "/usr/local/bin/picket-root-helper"])
        self.assertEqual(self.commands[0][3], "ping")

    def test_non_interactive_without_the_rule_fails_at_once(self) -> None:
        code = self.boot(self.runner(euid=1000, non_interactive=True, sudo_allowed=False), non_interactive=True)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.sb.steps_run, [])
        self.assertRegex("\n".join(self.log), r"NOPASSWD: /usr/lib/picket/root-helper")
        self.assertFalse((self.sb.state / "history.jsonl").exists())

    def print_sudoers(self, helper=None, owner_check=lambda path: None):
        """Runs cli.print_sudoers with an explicit owner check, since the test host is not root-owned."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.print_sudoers(helper, owner_check=owner_check)
        return code, out.getvalue(), err.getvalue()

    def test_the_printed_rule_names_the_installed_helper_constant(self) -> None:
        code, out, _err = self.print_sudoers()
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\S+ ALL=\(root\) NOPASSWD: /usr/lib/picket/root-helper$")
        self.assertEqual(cli.INSTALLED_HELPER, "/usr/lib/picket/root-helper")

    def test_the_constant_given_explicitly_is_accepted(self) -> None:
        code, out, _err = self.print_sudoers(helper=cli.INSTALLED_HELPER)
        self.assertEqual(code, 0)
        self.assertTrue(out.endswith(f": {cli.INSTALLED_HELPER}\n"))

    def test_a_helper_path_outside_the_constant_is_refused(self) -> None:
        for other in ("/usr/local/bin/picket-root-helper", "/home/deploy/picket/deploy/picket-root-helper",
                      "/usr/lib/picket/../picket/root-helper-copy"):
            with self.subTest(helper=other):
                code, out, err = self.print_sudoers(helper=other)
                self.assertEqual(code, EXIT_REFUSED)
                self.assertEqual(out, "")
                self.assertIn("refusing", err)

    def test_a_candidate_writable_by_others_is_refused(self) -> None:
        def writable(path):
            return f"{path} is writable by group or others"
        code, out, err = self.print_sudoers(owner_check=writable)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertEqual(out, "")
        self.assertIn("writable by group or others", err)

    def test_the_default_owner_check_reads_owner_and_mode_of_each_level(self) -> None:
        root_file = types.SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)
        user_writable = types.SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o666)
        deploy_owned = types.SimpleNamespace(st_uid=1000, st_mode=stat.S_IFREG | 0o644)
        with mock.patch.object(Path, "stat", return_value=root_file):
            self.assertIsNone(cli.trusted_helper_problem(Path(cli.INSTALLED_HELPER)))
        with mock.patch.object(Path, "stat", return_value=user_writable):
            self.assertIn("writable by group or others", cli.trusted_helper_problem(Path(cli.INSTALLED_HELPER)))
        with mock.patch.object(Path, "stat", return_value=deploy_owned):
            self.assertIn("not owned by root", cli.trusted_helper_problem(Path(cli.INSTALLED_HELPER)))

    def test_a_missing_installed_helper_is_refused_by_the_default_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            problem = cli.trusted_helper_problem(Path(tmp) / "missing" / "root-helper")
        self.assertIn("cannot be checked", problem)

    def test_print_root_commands_changes_nothing(self) -> None:
        path = self.sb.state.parent / "host.toml"
        path.write_text(fakes.DESCRIPTOR_TEXT)
        before = self.host.snapshot()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["bootstrap", "--print-root-commands", "-d", str(path), "--state-dir", str(self.sb.state)],
                            host=self.host)
        self.assertEqual(code, 0)
        self.assertTrue(out.getvalue().startswith("#!/usr/bin/env bash"))
        self.assertIn("picket-root-helper install-packages ffmpeg openssl python3", out.getvalue())
        self.assertEqual(before, self.host.snapshot())
        self.assertFalse(self.sb.state.exists())
        self.assertEqual(self.sb.calls, [])


class ManagePackagesTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.desc = dataclasses.replace(self.desc, manage_packages=False)

    def test_default_answer_is_no(self) -> None:
        asked = []
        code = self.boot(ask=lambda q: asked.append(q) or False)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertIn("ffmpeg (essential)", asked[0])
        self.assertEqual(self.sb.steps_run, [])

    def test_yes_installs(self) -> None:
        self.assertEqual(self.boot(ask=lambda q: True), EXIT_OK)
        self.assertEqual(self.sb.steps_run, ["install-packages"])

    def test_unattended_never_asks_and_needs_the_flag(self) -> None:
        def no_ask(q):
            raise AssertionError("must not ask")
        self.assertEqual(self.boot(non_interactive=True, ask=no_ask), EXIT_REFUSED)
        self.assertIn("--install-missing", self.log[-1])
        self.assertEqual(self.sb.steps_run, [])
        self.assertEqual(self.boot(non_interactive=True, install_missing=True, ask=no_ask), EXIT_OK)
        self.assertEqual(self.sb.steps_run, ["install-packages"])

    def test_only_optional_missing_is_not_a_failure(self) -> None:
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        desc = dataclasses.replace(self.vision_desc(), manage_packages=False)
        self.assertEqual(self.boot(desc=desc, non_interactive=True), EXIT_OK)
        self.assertEqual(self.sb.steps_run, [])
        self.assertIn("(optional)", self.log[-1])


class ExtraSourceTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.host.installed_packages = {"intel-media-va-driver"}
        self.host.pci = {"8086:0001"}
        self.desc = self.vision_desc()

    def test_verified_file_reaches_the_helper_and_installs(self) -> None:
        self.assertEqual(self.boot(entries=(DUMMY,), fetch=good_fetch), EXIT_OK)
        self.assertEqual(self.sb.steps_run, ["install-package-file"])
        argv = self.sb.installed[0]
        self.assertEqual(argv[:4], ["apt-get", "install", "-y", "--no-install-recommends"])
        self.assertTrue(argv[-1].endswith("dummy-runtime_1.0_amd64.deb"))

    def test_checksum_mismatch_stops_before_any_privileged_step(self) -> None:
        def bad_fetch(url, dest):
            dest.write_bytes(b"tampered")
        self.assertEqual(self.boot(entries=(DUMMY,), fetch=bad_fetch), EXIT_FAILED)
        self.assertEqual(self.sb.steps_run, [])
        self.assertFalse((self.sb.state / "downloads" / DUMMY.filename).exists())
        self.assertIn("checksum mismatch", "\n".join(self.log))

    def test_entry_is_ignored_without_matching_hardware_or_when_disabled(self) -> None:
        self.host.pci = {"8086:ffff"}
        self.boot(entries=(DUMMY,), fetch=good_fetch)
        self.assertEqual(self.sb.steps_run, ["install-packages"])
        self.assertIn("intel-opencl-icd", self.sb.installed[0])
        self.host.pci = {"8086:0001"}
        self.sb.steps_run.clear()
        self.sb.installed.clear()
        off = dataclasses.replace(self.desc, extra_sources=False)
        self.boot(desc=off, entries=(DUMMY,), fetch=good_fetch)
        self.assertEqual(self.sb.steps_run, ["install-packages"])

    def test_helper_refuses_unlisted_name_checksum_link_and_wrong_suffix(self) -> None:
        helper = self.sb.helper
        refused = self.sb.helper_module.Refused
        good = self.sb.state.parent / "dummy.deb"
        good.write_bytes(DUMMY_BYTES)
        with self.assertRaises(refused):
            helper.dispatch(["install-package-file", str(good), "other-name", DUMMY_SHA])
        with self.assertRaises(refused):
            helper.dispatch(["install-package-file", str(good), "dummy-runtime", "0" * 64])
        link = self.sb.state.parent / "link.deb"
        link.symlink_to(good)
        with self.assertRaises(refused):
            helper.dispatch(["install-package-file", str(link), "dummy-runtime", DUMMY_SHA])
        wrong = self.sb.state.parent / "dummy.rpm"
        wrong.write_bytes(DUMMY_BYTES)
        with self.assertRaises(refused):
            helper.dispatch(["install-package-file", str(wrong), "dummy-runtime", DUMMY_SHA])
        good.write_bytes(b"changed after the checksum was pinned")
        with self.assertRaises(refused):
            helper.dispatch(["install-package-file", str(good), "dummy-runtime", DUMMY_SHA])
        self.assertEqual(self.sb.installed, [])

    def test_fetch_verified_rejects_http_and_reuses_a_good_download(self) -> None:
        with self.assertRaises(extra_sources.ExtraSourceError):
            dataclasses.replace(DUMMY, url="http://example.invalid/x.deb").check()
        calls = []
        directory = self.sb.state.parent / "dl"
        extra_sources.fetch_verified(DUMMY, directory, lambda u, d: (calls.append(u), good_fetch(u, d)))
        extra_sources.fetch_verified(DUMMY, directory, lambda u, d: (calls.append(u), good_fetch(u, d)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(oct((directory / DUMMY.filename).stat().st_mode & 0o777), "0o600")


class ResumeTests(Base):
    def test_failed_run_resumes_without_repeating_finished_steps(self) -> None:
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.host.pci = {"8086:0001"}
        self.desc = self.vision_desc()
        # The fake package manager does not record optional packages, so the plan is the same twice.
        code = self.boot(self.runner(fail_verb="install-package-file"), entries=(DUMMY,), fetch=good_fetch)
        self.assertEqual(code, EXIT_FAILED)
        self.assertIn("resume", self.log[-1])
        plan_file = self.sb.state / bootstrap.PLAN_FILE
        self.assertTrue(plan_file.exists())
        self.assertEqual(oct(plan_file.stat().st_mode & 0o777), "0o600")
        self.log.clear()
        self.assertEqual(self.boot(entries=(DUMMY,), fetch=good_fetch), EXIT_OK)
        self.assertTrue(any("resuming, 1 of 2" in m for m in self.log))
        self.assertEqual(self.sb.steps_run.count("install-packages"), 1)
        self.assertEqual(self.sb.steps_run.count("install-package-file"), 1)
        self.assertFalse(plan_file.exists())

    def test_a_changed_plan_does_not_reuse_old_progress(self) -> None:
        self.sb.state.mkdir(parents=True)
        bootstrap.save_plan(self.sb.state, ["old step"], ["old step"])
        self.assertEqual(bootstrap.load_plan(self.sb.state, ["new step"]), set())


REPO = fakes.ROOT.parent
ROLE_TEXT = {"vision": fakes.VISION_TEXT, "hub": fakes.HUB_TEXT}


class RoleMixin:
    """Install, upgrade and rollback of one non-storage role on the fake host. Nothing touches a real system.

    Mixed into a TestCase per role, so the shared tests run once for each role."""

    role = "vision"

    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host = self.sb.host
        self.desc = parse(tomllib.loads(ROLE_TEXT[self.role]))
        self.sb.desc = self.desc
        fakes.add_credentials(self.host, self.desc)
        self.host.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.host.sleep = lambda seconds: None  # health polls do not wait in tests
        source = self.sb.root / self.desc.release_source.lstrip("/") / "src" / f"picket_{self.role}"
        source.mkdir(parents=True)
        (source / "__init__.py").write_text(f"ROLE = {self.role!r}\n")
        self.log: list[str] = []

    def apply(self, **kwargs) -> int:
        return apply_module.run(self.desc, self.host, self.sb.runner(), self.sb.state, out=self.log.append, **kwargs)

    def config(self) -> Path:
        return self.host.real(self.desc.config_path)

    def installed_previous(self, prev: str = "0.0.9", *, state: bool, active: bool) -> None:
        """A previous release is the current one. Optionally with state written, and the unit active."""
        root = self.host.root
        old = root / self.desc.install_root.lstrip("/") / prev
        (old / f"picket_{self.role}").mkdir(parents=True)
        (old / f"picket_{self.role}" / "__init__.py").write_text("OLD = 1\n")
        (old / ".tree-sha256").write_text("old\n")
        (root / self.desc.current_link.lstrip("/")).symlink_to(f"{self.desc.install_root}/{prev}")
        (root / "etc/systemd/system").mkdir(parents=True, exist_ok=True)
        (root / "etc/systemd/system" / self.desc.unit_name).write_text("[Service]\n")
        (root / self.desc.etc_dir.lstrip("/")).mkdir(parents=True, exist_ok=True)
        self.config().write_text("schema = 1\n")
        if state:
            self.host.real(self.desc.state_dir).mkdir(parents=True)
            (self.host.real(self.desc.state_dir) / "data.txt").write_text("data-v1")
        self.host.units[self.desc.unit_name] = {"active": "active" if active else "inactive", "enabled": "enabled"}

    def new_release(self) -> None:
        source = self.sb.root / self.desc.release_source.lstrip("/") / "src" / f"picket_{self.role}"
        (source / "NEW.txt").write_text("new\n")

    def test_fresh_apply_converges_with_role_paths(self) -> None:
        self.assertEqual(self.apply(), EXIT_OK, self.log)
        self.assertEqual(self.host.readlink(self.desc.current_link), self.desc.install_dir)
        self.assertTrue(self.host.exists(f"/etc/systemd/system/{self.desc.unit_name}"))
        self.assertTrue(self.host.exists(f"/etc/tmpfiles.d/picket-{self.role}.conf"))
        self.assertIn(f"picket-{self.role}", self.host.users)
        self.assertTrue(self.config().exists())
        self.assertIsNone(self.desc.media_root)
        self.assertEqual(self.host.units[self.desc.unit_name]["enabled"], "enabled")
        self.assertFalse(self.host.exists("/opt/picket/storage"))

    def test_second_apply_has_nothing_to_change(self) -> None:
        self.assertEqual(self.apply(), EXIT_OK)
        instance = plan.choose_instance_id(self.desc, self.host)
        self.assertEqual(plan.pending(plan.build(self.desc, self.host, instance)), [])

    def test_operator_configuration_is_never_overwritten(self) -> None:
        self.assertEqual(self.apply(), EXIT_OK)
        self.config().write_text("operator = true\n")
        self.assertEqual(self.apply(), EXIT_OK)
        self.assertEqual(self.config().read_text(), "operator = true\n")

    def test_plan_for_the_role_names_its_own_files(self) -> None:
        text = plan.render(self.desc, plan.build(self.desc, self.host, "00000000-0000-4000-8000-000000000009"))
        self.assertIn(f"/etc/picket/{self.role}.toml", text)
        self.assertIn(f"picket-{self.role}.service", text)
        self.assertNotIn("media root", text)
        self.assertNotIn("storage.toml", text)

    def test_upgrade_with_state_backs_up_first_and_rollback_restores_it(self) -> None:
        self.installed_previous(state=True, active=True)
        self.new_release()
        runner = fakes.FakeComponent(self.host, self.desc)
        code = upgrade.upgrade(self.desc, self.host, runner, self.sb.state, start=True, health_timeout=0,
                               out=self.log.append, now=lambda: 1700000000.0)
        self.assertEqual(code, EXIT_OK, self.log)
        work = [k for k in runner.log if k != "make-dir"]
        self.assertEqual(work[:3], ["systemctl:stop", "run-component:backup", "run-component:verify"])
        self.assertNotIn("run-component:migrate", runner.log)
        self.assertEqual(self.host.readlink(self.desc.current_link), self.desc.install_dir)
        entry = records_entry(self.sb.state, self.role)
        self.assertEqual(entry["pre_upgrade_backup"]["from"], "0.0.9")

        # The new version writes; rollback brings the pre-upgrade data and the old release back.
        runner.data_file().write_text("data-v2")
        code = upgrade.rollback(self.desc, self.host, runner, self.sb.state, yes=True, health_timeout=0,
                                out=self.log.append)
        self.assertEqual(code, EXIT_OK, self.log)
        self.assertEqual(runner.data_file().read_text(), "data-v1")
        self.assertTrue(self.host.readlink(self.desc.current_link).endswith("/0.0.9"))

    def test_restore_argv_never_contains_the_live_media_root(self) -> None:
        # The helper gives storage a scratch media root in its stage; the live root must never be passed.
        for replace in (False, True):
            step = component.restore_step(self.desc, "/opt/picket/x/1", "/var/lib/picket/b.tar", replace)
            self.assertEqual(step.args[0], "restore")
            self.assertNotIn(self.desc.media_root, step.args)
            self.assertNotIn(None, step.args)
            self.assertEqual(len(step.args), 8 if replace else 7, step.args)
            self.assertEqual(step.args[5:7], (self.desc.credentials_dir, self.desc.service_user))

    def test_upgrade_before_first_start_switches_the_release(self) -> None:
        self.installed_previous(state=False, active=False)
        self.new_release()
        runner = fakes.FakeComponent(self.host, self.desc)
        code = upgrade.upgrade(self.desc, self.host, runner, self.sb.state, out=self.log.append,
                               now=lambda: 1700000000.0)
        self.assertEqual(code, EXIT_OK, self.log)
        self.assertEqual(self.host.readlink(self.desc.current_link), self.desc.install_dir)
        self.assertEqual(records_entry(self.sb.state, self.role)["current"], "0.1.0")
        self.assertNotIn("backup", " ".join(runner.log))

    def test_rollback_is_refused_because_no_backup_was_taken(self) -> None:
        self.installed_previous(state=False, active=False)
        self.new_release()
        upgrade.upgrade(self.desc, self.host, fakes.FakeComponent(self.host, self.desc), self.sb.state,
                        out=self.log.append)
        code = upgrade.rollback(self.desc, self.host, fakes.FakeComponent(self.host, self.desc), self.sb.state,
                                yes=True, out=self.log.append)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertIn("no pre-upgrade backup is recorded", " ".join(self.log))
        self.assertEqual(self.host.readlink(self.desc.current_link), self.desc.install_dir)

    def test_backup_command_runs_for_the_role(self) -> None:
        self.installed_previous(state=True, active=False)
        runner = fakes.FakeComponent(self.host, self.desc)
        from picket_deploy import backups
        code = backups.backup(self.desc, self.host, runner, self.sb.state, out=self.log.append,
                              now=lambda: 1700000000.0)
        self.assertEqual(code, EXIT_OK, self.log)
        self.assertEqual([k for k in runner.log if k != "make-dir"], ["run-component:backup", "run-component:verify"])
        last = records_entry(self.sb.state, self.role)["last_backup"]
        self.assertTrue(last["path"].startswith(self.desc.backup_dir))


class VisionRoleTests(RoleMixin, unittest.TestCase):
    role = "vision"

    def test_restreamer_is_installed_and_the_plan_has_no_storage_items(self) -> None:
        self.assertEqual(self.apply(), EXIT_OK, self.log)
        self.assertTrue(self.host.exists("/opt/picket/bin/restreamer"))
        self.assertFalse(self.host.exists("/srv/picket-media/.picket-media.toml"))

    def test_config_skeleton_is_accepted_by_the_vision_loader(self) -> None:
        vision_src = REPO / "services/vision/src"
        if not (vision_src / "picket_vision").is_dir():
            self.skipTest("vision sources not present")
        self.assertEqual(self.apply(), EXIT_OK, self.log)
        sys.path.insert(0, str(vision_src))
        self.addCleanup(sys.path.remove, str(vision_src))
        from picket_vision import config as vision_config
        loaded = vision_config.load(self.config())
        self.assertEqual(loaded.node_id, "vision-01")
        self.assertEqual(loaded.listen.port, 8795)

class HubRoleTests(RoleMixin, unittest.TestCase):
    role = "hub"

    def test_hub_has_no_restreamer_and_no_drop_in_directory(self) -> None:
        text = plan.render(self.desc, plan.build(self.desc, self.host, "00000000-0000-4000-8000-000000000009"))
        self.assertNotIn("restreamer", text)
        self.assertNotIn("drop-in", text)
        self.assertEqual(self.apply(), EXIT_OK, self.log)
        self.assertFalse(self.host.exists("/opt/picket/bin/restreamer"))

    def test_config_skeleton_is_accepted_by_the_hub_loader(self) -> None:
        hub_src = REPO / "apps/hub/src"
        if not (hub_src / "picket_hub").is_dir():
            self.skipTest("hub sources not present")
        self.assertEqual(self.apply(), EXIT_OK, self.log)
        sys.path.insert(0, str(hub_src))
        self.addCleanup(sys.path.remove, str(hub_src))
        from picket_hub import config as hub_config
        loaded = hub_config.load(self.config())
        self.assertEqual(loaded.listen_port, 8443)
        self.assertEqual(str(loaded.data_dir), self.desc.state_dir)

    def test_upgrade_health_is_active_on_two_polls(self) -> None:
        self.installed_previous(state=False, active=False)
        self.new_release()
        self.host.units[self.desc.unit_name]["active"] = "active"
        self.assertEqual(component.health(self.host, self.desc, 0, timeout=5, interval=1, now=lambda: 0.0),
                         (True, "unit active on two checks"))
        self.host.units[self.desc.unit_name]["active"] = "inactive"
        ok, detail = component.health(self.host, self.desc, 0, timeout=0, interval=0, now=lambda: 0.0)
        self.assertFalse(ok)

def records_entry(state_dir: Path, role: str) -> dict:
    from picket_deploy import records
    return records.load(state_dir).get(role, {})


if __name__ == "__main__":
    unittest.main()


class HelperRunnerStagingTests(unittest.TestCase):
    """Staged inputs live only for their step, so a failed run cannot block the next one."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.staging = Path(tmp.name) / "staging"
        self.seen: list[str] = []

    def runner(self, code: int) -> HelperRunner:
        def execute(argv, **_kw):
            self.seen.append(Path(argv[-1]).read_text())
            return subprocess.CompletedProcess(argv, code, stdout="ok", stderr="refused: no")
        return HelperRunner("picket-root-helper", self.staging, euid=0, runner=execute)

    def step(self):
        from picket_deploy.runner import Stage, Step
        return Step("write unit", "write-unit", (Stage("unit", "[Service]\n"),))

    def test_a_root_run_under_sudo_gives_its_own_files_to_the_calling_user(self) -> None:
        """The helper under sudo trusts only files of SUDO_UID; the release source is one, and files
        the tool stages or downloads as root must be too."""
        from picket_deploy.runner import Stage, Step
        download = self.staging.parent / "downloads/tool"
        download.parent.mkdir(parents=True)
        download.write_text("x")
        step = Step("s", "verb", (Stage("unit", "u"), str(download), "/home/nvradmin/src"))
        for euid, expected in ((0, {"001-unit", "tool"}), (1000, set())):
            with mock.patch.dict(os.environ, {"SUDO_UID": "1000"}), \
                    mock.patch("picket_deploy.runner.os.chown") as chown:
                HelperRunner("picket-root-helper", self.staging, euid=euid,
                             runner=lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, stdout="", stderr="")).run(step)
            self.assertEqual({Path(c.args[0]).name for c in chown.call_args_list}, expected)

    def test_a_leftover_from_an_earlier_run_does_not_collide(self) -> None:
        self.staging.mkdir(parents=True)
        (self.staging / "001-unit").write_text("stale")
        self.assertEqual(self.runner(0).run(self.step()), "ok")
        self.assertEqual(self.seen, ["[Service]\n"])
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_staged_files_are_removed_after_a_failed_step(self) -> None:
        with self.assertRaises(RunnerError):
            self.runner(2).run(self.step())
        self.assertEqual(list(self.staging.iterdir()), [])
