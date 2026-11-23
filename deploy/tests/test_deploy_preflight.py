"""Preflight with a scripted Host: every error case, and the all-clear case."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import deploy_fakes as fakes
from watchpost_deploy import plan, preflight
from watchpost_deploy.host import Host, HostAccessError


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host, self.desc = self.sb.host, self.sb.desc

    def run_checks(self, **kwargs):
        return {c.name: c for c in preflight.run(self.desc, self.host, **kwargs)}

    def assertLevel(self, name: str, level: str, **kwargs) -> None:
        checks = self.run_checks(**kwargs)
        self.assertIn(name, checks)
        self.assertEqual(checks[name].level, level, checks[name].message)
        self.assertTrue(checks[name].message)

    def test_clean_host_has_no_errors(self) -> None:
        checks = preflight.run(self.desc, self.host)
        self.assertFalse(preflight.has_errors(checks), preflight.render(checks))
        self.assertEqual(self.run_checks()["media marker"].level, "ok")

    def test_old_python(self) -> None:
        self.host.python = (3, 10, 12)
        self.assertLevel("python", "error")

    def test_old_systemd(self) -> None:
        self.host.systemd = 250
        self.assertLevel("systemd", "error")
        self.host.systemd = None
        self.assertLevel("systemd", "error")

    def test_distribution_levels(self) -> None:
        self.assertLevel("distribution", "ok")
        self.host.release = {"ID": "ubuntu", "VERSION_ID": "22.04"}
        self.assertLevel("distribution", "warn")
        self.host.release = {"ID": "arch"}
        self.assertLevel("distribution", "ok")
        self.host.release = {"ID": "alpine", "VERSION_ID": "3.20"}
        self.assertLevel("distribution", "warn")

    def test_missing_command_depends_on_package_policy(self) -> None:
        self.host.commands.discard("ffmpeg")
        self.assertLevel("command ffmpeg", "error")
        self.assertLevel("command ffmpeg", "warn", install_missing=True)
        self.assertIn("ffmpeg", self.run_checks()["command ffmpeg"].message)

    def test_wrong_filesystem_uuid(self) -> None:
        self.host.mount_uuid = "ffffffff-0000-4000-8000-000000000002"
        self.assertLevel("media filesystem", "error")
        self.host.mount_uuid = ""
        self.assertLevel("media filesystem", "error")

    def test_media_root_missing(self) -> None:
        (self.host.real(self.desc.media_root)).rmdir()
        self.assertLevel("media root", "error")

    def test_free_space_against_reserve(self) -> None:
        self.host.free = self.desc.reserve_bytes - 1
        self.assertLevel("free space", "error")
        self.host.free = self.desc.reserve_bytes + 1
        self.assertLevel("free space", "warn")

    def test_port_states(self) -> None:
        key = ("192.0.2.20", 8790)
        self.host.binds[key] = "in-use"
        self.assertLevel("port 192.0.2.20:8790", "error")
        self.host.units["watchpost-storage.service"] = {"active": "active", "enabled": "enabled"}
        self.assertLevel("port 192.0.2.20:8790", "ok")
        self.host.binds[key] = "unavailable"
        self.assertLevel("port 192.0.2.20:8790", "error")

    def test_foreign_data_without_marker_is_refused(self) -> None:
        (self.host.real(self.desc.media_root) / "photos").mkdir()
        self.assertLevel("media marker", "error")
        self.assertIn("foreign", self.run_checks()["media marker"].message)

    def test_lost_and_found_does_not_count_as_data(self) -> None:
        (self.host.real(self.desc.media_root) / "lost+found").mkdir()
        self.assertLevel("media marker", "ok")

    def write_marker(self, text: str) -> None:
        (self.host.real(self.desc.media_root) / ".watchpost-media.toml").write_text(text)

    def test_marker_cases(self) -> None:
        good = f'version = 1\ncomponent = "storage"\ninstance_id = "{fakes.INSTANCE}"\ncreation_release = "0.1.0"\n'
        self.write_marker(good)
        self.assertLevel("media marker", "ok")
        self.write_marker(good.replace("version = 1", "version = 2"))
        self.assertLevel("media marker", "error")
        self.write_marker(good.replace("version = 1", "version = 0"))
        self.assertLevel("media marker", "error")
        self.write_marker(good.replace('"storage"', '"hub"'))
        self.assertLevel("media marker", "error")
        self.write_marker("not toml [[[")
        self.assertLevel("media marker", "error")

    def test_marker_of_another_instance(self) -> None:
        self.desc = fakes.make_descriptor(
            fakes.DESCRIPTOR_TEXT.replace('release_version = "0.1.0"',
                                          f'release_version = "0.1.0"\ninstance_id = "{fakes.INSTANCE}"'))
        self.write_marker('version = 1\ncomponent = "storage"\n'
                          'instance_id = "11111111-1111-4111-8111-111111111111"\ncreation_release = "0"\n')
        self.assertLevel("media marker", "error")

    def test_release_source_and_installed_content(self) -> None:
        self.assertLevel("release source", "ok")
        base = self.host.real(self.desc.release_source) / "src" / "watchpost_storage"
        for child in base.iterdir():
            child.unlink()
        base.rmdir()
        self.assertLevel("release source", "error")

    def test_installed_version_with_other_content(self) -> None:
        installed = self.host.real(self.desc.install_dir)
        installed.mkdir(parents=True)
        (installed / ".tree-sha256").write_text("0" * 64 + "\n")
        self.assertLevel("release source", "error")

    def test_clock(self) -> None:
        self.host.clock = False
        self.assertLevel("clock", "warn")
        self.host.clock = None
        self.assertLevel("clock", "warn")

    def test_existing_user_is_reused(self) -> None:
        self.host.users.add("watchpost-storage")
        self.assertIn("reused", self.run_checks()["service user"].message)

    def test_render_has_one_line_per_check(self) -> None:
        checks = preflight.run(self.desc, self.host)
        self.assertEqual(len(preflight.render(checks).splitlines()), len(checks))

    def deny_reads(self, *denied: Path):
        """Makes reads of the given paths fail the way a mode 0750 directory does for another user."""
        real_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            if path in denied:
                raise PermissionError(13, "Permission denied", str(path))
            return real_read_text(path, *args, **kwargs)

        return mock.patch.object(Path, "read_text", read_text)

    def test_unreadable_marker_is_an_error_and_never_initialized(self) -> None:
        marker = self.host.real(self.desc.marker_path)
        with self.deny_reads(marker):
            checks = self.run_checks()
            items = plan.build(self.desc, self.host, None)
        self.assertEqual(checks["media marker"].level, "error")
        self.assertIn("not readable by this user", checks["media marker"].message)
        self.assertNotIn("absent", checks["media marker"].message)
        self.assertTrue(preflight.has_errors(list(checks.values())))
        self.assertFalse(any(i.description.startswith("initialize media marker") for i in items))
        self.assertTrue(any(i.state == "blocked" and "media marker" in i.description for i in items))

    def test_unlistable_media_root_is_not_treated_as_empty(self) -> None:
        real_listdir = os.listdir
        root = self.host.real(self.desc.media_root)

        def listdir(path):
            if Path(path) == root:
                raise PermissionError(13, "Permission denied", str(path))
            return real_listdir(path)

        with mock.patch("watchpost_deploy.host.os.listdir", listdir):
            checks = self.run_checks()
            items = plan.build(self.desc, self.host, None)
        self.assertEqual(checks["media marker"].level, "error")
        self.assertFalse(any(i.description.startswith("initialize media marker") for i in items))
        self.assertTrue(any(i.state == "blocked" and "media marker" in i.description for i in items))

    def test_host_read_text_raises_access_error_instead_of_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = Host(Path(tmp))
            target = Path(tmp) / "marker.toml"
            target.write_text("version = 1\n")
            with self.deny_reads(target):
                with self.assertRaises(HostAccessError):
                    host.read_text("/marker.toml")
            self.assertIsNone(host.read_text("/missing.toml"))


if __name__ == "__main__":
    unittest.main()
