"""Tests for the host descriptor loader."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from watchpost_deploy.descriptor import DescriptorError, load, parse

EXAMPLE = fakes.ROOT / "deploy" / "examples" / "storage-host.toml"


def descriptor_with(**edits: str) -> str:
    """The standard descriptor with one line replaced: key line prefix -> new line."""
    lines = []
    for line in fakes.DESCRIPTOR_TEXT.splitlines():
        for prefix, new in edits.items():
            if line.startswith(prefix):
                line = new
        lines.append(line)
    return "\n".join(lines)


def parse_text(text: str):
    import tomllib
    return parse(tomllib.loads(text))


class DescriptorTests(unittest.TestCase):
    def test_example_in_repository_loads(self) -> None:
        desc = load(EXAMPLE)
        self.assertEqual(desc.listen_address, "192.0.2.20")
        self.assertEqual(desc.service_user, "watchpost-storage")
        self.assertEqual(desc.all_credentials, ("camera-front-door", "storage-tls-key"))

    def test_defaults(self) -> None:
        desc = fakes.make_descriptor()
        self.assertTrue(desc.manage_packages)
        self.assertEqual(desc.port, 8790)
        self.assertEqual(desc.memory_max, "1G")
        self.assertEqual(desc.install_dir, "/opt/watchpost/storage/0.1.0")
        self.assertEqual(desc.config_path, "/etc/watchpost/storage.toml")

    def refused(self, text: str, key: str) -> str:
        with self.assertRaises(DescriptorError) as ctx:
            parse_text(text)
        self.assertIn(key, str(ctx.exception))
        return str(ctx.exception)

    def test_each_invalid_value_names_its_key(self) -> None:
        cases = [
            (descriptor_with(**{"schema": "schema = 2"}), "schema"),
            (descriptor_with(**{"roles": 'roles = ["vision"]'}), "roles"),
            (descriptor_with(**{"bind": 'bind = ["0.0.0.0"]'}), "host.bind"),
            (descriptor_with(**{"bind": 'bind = ["not-an-address"]'}), "host.bind"),
            (descriptor_with(**{"filesystem_uuid": 'filesystem_uuid = "ABC"'}), "host.filesystem_uuid"),
            (descriptor_with(**{"media_root": 'media_root = "/etc/media"'}), "host.media_root"),
            (descriptor_with(**{"media_root": 'media_root = "relative/path"'}), "host.media_root"),
            (descriptor_with(**{"media_root": 'media_root = "/srv/../etc"'}), "host.media_root"),
            (descriptor_with(**{"release_version": 'release_version = "../x"'}), "storage.release_version"),
            (descriptor_with(**{"read_group": 'read_group = "users"'}), "storage.read_group"),
            (descriptor_with(**{"credentials": 'credentials = ["Bad Name"]'}), "storage.credentials"),
            (fakes.DESCRIPTOR_TEXT + "\n[paths]\netc_dir = \"/etc\"\n", "paths.etc_dir"),
            (fakes.DESCRIPTOR_TEXT + "\n[storage2]\nx = 1\n", "storage2"),
            ("manage_packages = \"yes\"\n" + fakes.DESCRIPTOR_TEXT, "manage_packages"),
        ]
        for text, key in cases:
            with self.subTest(key=key):
                self.refused(text, key)

    def test_service_user_may_be_the_bare_watchpost_account(self) -> None:
        text = descriptor_with(**{"read_group": 'read_group = "watchpost-read"\nservice_user = "watchpost"'})
        self.assertEqual(parse_text(text).service_user, "watchpost")
        for name in ("root", "watchpostx", "watchpost-", "Watchpost"):
            with self.subTest(name=name):
                self.refused(descriptor_with(**{"read_group": f'read_group = "watchpost-read"\nservice_user = "{name}"'}),
                             "storage.service_user")

    def test_required_keys(self) -> None:
        text = "\n".join(ln for ln in fakes.DESCRIPTOR_TEXT.splitlines() if not ln.startswith("release_source"))
        self.refused(text, "storage.release_source")

    def test_backup_dir_default_and_bounds(self) -> None:
        self.assertEqual(parse_text(fakes.DESCRIPTOR_TEXT).backup_dir, "/var/lib/watchpost/deploy/backups")
        custom = fakes.DESCRIPTOR_TEXT + '\n[paths]\nbackup_dir = "/var/lib/watchpost/archives"\n'
        self.assertEqual(parse_text(custom).backup_dir, "/var/lib/watchpost/archives")
        with self.assertRaisesRegex(DescriptorError, "paths.backup_dir"):
            parse_text(fakes.DESCRIPTOR_TEXT + '\n[paths]\nbackup_dir = "/srv/backups"\n')

    def test_media_root_overlapping_install_paths_is_refused(self) -> None:
        text = descriptor_with(**{"media_root": 'media_root = "/var/lib/watchpost/media"'})
        self.refused(text, "host.media_root")

    def test_errors_never_echo_values(self) -> None:
        secret = "hunter2-secret-token"
        for edit in ({"release_version": f'release_version = "{secret} x"'},
                     {"read_group": f'read_group = "{secret}"'},
                     {"bind": f'bind = ["{secret}"]'},
                     {"filesystem_uuid": f'filesystem_uuid = "{secret}"'}):
            with self.subTest(edit=list(edit)):
                message = self.refused(descriptor_with(**edit), "")
                self.assertNotIn(secret, message)

    def test_toml_syntax_error_does_not_echo_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "host.toml"
            path.write_text('schema = 1\npassword = "hunter2-secret" "oops"\n')
            with self.assertRaises(DescriptorError) as ctx:
                load(path)
            self.assertNotIn("hunter2", str(ctx.exception))
            with self.assertRaises(DescriptorError):
                load(Path(tmp) / "missing.toml")

    def test_camera_validation(self) -> None:
        bad = fakes.DESCRIPTOR_TEXT.replace('address = "192.0.2.50"', 'address = "camera.local"')
        self.refused(bad, "cameras.front-door.address")
        bad = fakes.DESCRIPTOR_TEXT.replace('credential = "camera-front-door"', 'credential = "../x"')
        self.refused(bad, "cameras.front-door.credential")


if __name__ == "__main__":
    unittest.main()
