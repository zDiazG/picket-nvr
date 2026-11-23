"""Bootstrap: package maps, privilege modes, manage_packages, extra sources and resume. Fakes only."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import os
import re
import subprocess
import unittest
from pathlib import Path

import deploy_fakes as fakes
from watchpost_deploy import bootstrap, cli, extra_sources, packages
from watchpost_deploy.apply import EXIT_FAILED, EXIT_OK, EXIT_REFUSED
from watchpost_deploy.runner import HelperRunner, RunnerError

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

        return HelperRunner("/usr/local/bin/watchpost-root-helper", self.sb.state / "staging",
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
        from watchpost_deploy.descriptor import DescriptorError
        with self.assertRaises(DescriptorError):
            fakes.make_descriptor(text.replace("extra_sources = false", 'extra_sources = "no"'))


class ContainerMatrixTests(unittest.TestCase):
    folder = fakes.ROOT / "tests" / "containers"

    def test_every_distribution_has_a_dockerfile_and_the_descriptor_loads(self) -> None:
        for dist in packages.DISTRIBUTIONS:
            self.assertTrue((self.folder / f"Dockerfile.{dist}").is_file(), dist)
        from watchpost_deploy.descriptor import load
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
        self.assertEqual(self.commands[0][:2], ["sudo", "/usr/local/bin/watchpost-root-helper"])

    def test_non_interactive_uses_sudo_n_after_checking_access(self) -> None:
        self.assertEqual(self.boot(self.runner(euid=1000, non_interactive=True), non_interactive=True), EXIT_OK)
        self.assertEqual(self.commands[0][:3], ["sudo", "-n", "/usr/local/bin/watchpost-root-helper"])
        self.assertEqual(self.commands[0][3], "ping")

    def test_non_interactive_without_the_rule_fails_at_once(self) -> None:
        code = self.boot(self.runner(euid=1000, non_interactive=True, sudo_allowed=False), non_interactive=True)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.sb.steps_run, [])
        self.assertRegex("\n".join(self.log), r"NOPASSWD: /usr/local/bin/watchpost-root-helper")
        self.assertFalse((self.sb.state / "history.jsonl").exists())

    def test_print_sudoers_is_one_rule_for_the_helper_only(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["bootstrap", "--print-sudoers", "--helper", "/usr/local/bin/watchpost-root-helper"],
                            host=self.host)
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\S+ ALL=\(root\) NOPASSWD: /usr/local/bin/watchpost-root-helper$")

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
        self.assertIn("watchpost-root-helper install-packages ffmpeg openssl python3", out.getvalue())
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


if __name__ == "__main__":
    unittest.main()
