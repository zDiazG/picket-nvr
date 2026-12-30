"""Tests for the host descriptor loader."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from picket_deploy.descriptor import DescriptorError, load, parse

EXAMPLE = fakes.ROOT / "examples" / "storage-host.toml"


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
        self.assertEqual(desc.service_user, "picket-storage")
        self.assertEqual(desc.all_credentials, ("camera-front-door", "storage-tls-key"))

    def test_defaults(self) -> None:
        desc = fakes.make_descriptor()
        self.assertTrue(desc.manage_packages)
        self.assertEqual(desc.port, 8790)
        self.assertEqual(desc.memory_max, "1G")
        self.assertEqual(desc.install_dir, "/opt/picket/storage/0.1.0")
        self.assertEqual(desc.config_path, "/etc/picket/storage.toml")
        self.assertFalse(desc.settings["runtime_watchdog"])

    def test_runtime_watchdog_is_storage_only_and_boolean(self) -> None:
        enabled = parse_text(fakes.DESCRIPTOR_TEXT.replace("[storage]\n", "[storage]\nruntime_watchdog = true\n"))
        self.assertTrue(enabled.settings["runtime_watchdog"])
        self.refused(fakes.DESCRIPTOR_TEXT.replace("[storage]\n", "[storage]\nruntime_watchdog = \"yes\"\n"),
                     "storage.runtime_watchdog")

    def refused(self, text: str, key: str) -> str:
        with self.assertRaises(DescriptorError) as ctx:
            parse_text(text)
        self.assertIn(key, str(ctx.exception))
        return str(ctx.exception)

    def test_each_invalid_value_names_its_key(self) -> None:
        cases = [
            (descriptor_with(**{"schema": "schema = 2"}), "schema"),
            (descriptor_with(**{"roles": 'roles = ["printer"]'}), "roles"),
            (descriptor_with(**{"roles": 'roles = ["storage", "storage"]'}), "roles"),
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

    def test_service_user_may_be_the_bare_picket_account(self) -> None:
        text = descriptor_with(**{"read_group": 'read_group = "picket-read"\nservice_user = "picket"'})
        self.assertEqual(parse_text(text).service_user, "picket")
        for name in ("root", "picketx", "picket-", "Picket"):
            with self.subTest(name=name):
                self.refused(descriptor_with(**{"read_group": f'read_group = "picket-read"\nservice_user = "{name}"'}),
                             "storage.service_user")

    def test_required_keys(self) -> None:
        text = "\n".join(ln for ln in fakes.DESCRIPTOR_TEXT.splitlines() if not ln.startswith("release_source"))
        self.refused(text, "storage.release_source")

    def test_backup_dir_default_and_bounds(self) -> None:
        self.assertEqual(parse_text(fakes.DESCRIPTOR_TEXT).backup_dir, "/var/lib/picket/deploy/backups")
        custom = fakes.DESCRIPTOR_TEXT + '\n[paths]\nbackup_dir = "/var/lib/picket/archives"\n'
        self.assertEqual(parse_text(custom).backup_dir, "/var/lib/picket/archives")
        with self.assertRaisesRegex(DescriptorError, "paths.backup_dir"):
            parse_text(fakes.DESCRIPTOR_TEXT + '\n[paths]\nbackup_dir = "/srv/backups"\n')

    def test_media_root_overlapping_install_paths_is_refused(self) -> None:
        text = descriptor_with(**{"media_root": 'media_root = "/var/lib/picket/media"'})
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

    def test_camera_ptz_profile_is_optional_and_named(self) -> None:
        self.assertIsNone(parse_text(fakes.DESCRIPTOR_TEXT).cameras[0].ptz_profile)
        named = fakes.DESCRIPTOR_TEXT.replace('vendor = "acme"', 'vendor = "acme"\nptz_profile = "timed-step-ptz"')
        self.assertEqual(parse_text(named).cameras[0].ptz_profile, "timed-step-ptz")
        bad = fakes.DESCRIPTOR_TEXT.replace('vendor = "acme"', 'vendor = "acme"\nptz_profile = "other"')
        self.refused(bad, "cameras.front-door.ptz_profile")

    def test_camera_validation(self) -> None:
        bad = fakes.DESCRIPTOR_TEXT.replace('address = "192.0.2.50"', 'address = "camera.local"')
        self.refused(bad, "cameras.front-door.address")
        bad = fakes.DESCRIPTOR_TEXT.replace('credential = "camera-front-door"', 'credential = "../x"')
        self.refused(bad, "cameras.front-door.credential")

VISION_TABLE = {
    "release_source": '"/work/picket-vision"', "release_version": '"0.1.0"',
    "listen_address": '"192.0.2.30"', "port": "8795", "node_id": '"vision-01"',
    "storage_url": '"https://192.0.2.20:8790"', "storage_instance_id": '"3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"',
}
HUB_TABLE = {
    "release_source": '"/work/picket-hub"', "release_version": '"0.1.0"',
    "listen_address": '"192.0.2.40"', "port": "8443", "public_origin": '"https://hub.example.net"',
    "storage_url": '"https://192.0.2.20:8790"', "storage_node_id": '"storage-01"',
}
TABLES = {"vision": VISION_TABLE, "hub": HUB_TABLE}


def role_text(role: str, omit: tuple[str, ...] = (), **edits: str) -> str:
    """A one-role descriptor for `role` with the standard table, minus `omit` keys, with `edits` replaced."""
    table = {k: v for k, v in TABLES[role].items() if k not in omit}
    table.update(edits)
    body = "\n".join(f"{k} = {v}" for k, v in table.items())
    return f'schema = 1\nroles = ["{role}"]\n\n[{role}]\n{body}\n'


class RoleTests(unittest.TestCase):
    def refused(self, text: str, key: str) -> None:
        with self.assertRaises(DescriptorError) as ctx:
            parse_text(text)
        self.assertIn(key, str(ctx.exception))

    def test_accepted_roles_get_their_own_paths(self) -> None:
        vision = parse_text(role_text("vision"))
        self.assertEqual((vision.role, vision.service_user, vision.port), ("vision", "picket-vision", 8795))
        self.assertEqual(vision.install_dir, "/opt/picket/vision/0.1.0")
        self.assertEqual(vision.current_link, "/opt/picket/vision/current")
        self.assertEqual(vision.config_path, "/etc/picket/vision.toml")
        self.assertEqual(vision.unit_name, "picket-vision.service")
        self.assertEqual(vision.state_dir, "/var/lib/picket/vision")
        self.assertEqual(vision.bind, ("192.0.2.30",))
        self.assertIsNone(vision.media_root)
        self.assertEqual(vision.all_credentials, ("vision-tls-key",))
        self.assertEqual(vision.settings["spool_max_age_seconds"], 86400)
        hub = parse_text(role_text("hub"))
        self.assertEqual((hub.role, hub.service_user, hub.state_dir), ("hub", "picket-hub", "/var/lib/picket/hub"))
        self.assertEqual(hub.settings["public_origin"], "https://hub.example.net")
        self.assertEqual(hub.all_credentials, ("hub-tls-key",))

    def test_storage_fields_unchanged(self) -> None:
        desc = parse_text(fakes.DESCRIPTOR_TEXT)
        self.assertEqual((desc.role, desc.unit_name, desc.install_dir), ("storage", "picket-storage.service", "/opt/picket/storage/0.1.0"))
        self.assertEqual((desc.current_link, desc.config_path, desc.dropin_dir), ("/opt/picket/storage/current", "/etc/picket/storage.toml", "/etc/picket/storage.d"))
        self.assertEqual(desc.media_root, fakes.MEDIA)

    def test_several_roles_need_a_choice(self) -> None:
        import tomllib
        text = descriptor_with(**{"roles": 'roles = ["storage", "vision"]'}) + "\n[vision]\n" + "\n".join(
            f"{k} = {v}" for k, v in VISION_TABLE.items()) + "\n"
        with self.assertRaisesRegex(DescriptorError, "choose one with --role"):
            parse(tomllib.loads(text))
        self.assertEqual(parse(tomllib.loads(text), "vision").role, "vision")
        self.assertIsNone(parse(tomllib.loads(text), "vision").media_root)
        self.assertEqual(parse(tomllib.loads(text), "storage").media_root, fakes.MEDIA)
        with self.assertRaisesRegex(DescriptorError, "not listed in roles"):
            parse(tomllib.loads(text), "hub")

    def test_role_table_must_be_listed(self) -> None:
        text = fakes.DESCRIPTOR_TEXT + "\n[hub]\n" + "\n".join(f"{k} = {v}" for k, v in HUB_TABLE.items()) + "\n"
        self.refused(text, "hub table is present")

    def test_host_and_cameras_are_storage_only(self) -> None:
        text = role_text("vision") + f'\n[host]\nbind = ["192.0.2.20"]\nmedia_root = "{fakes.MEDIA}"\nfilesystem_uuid = "{fakes.FS_UUID}"\n'
        self.refused(text, "host table applies to the storage role only")
        self.refused(role_text("hub") + "\n[cameras.front-door]\naddress = \"192.0.2.50\"\nvendor = \"acme\"\ncredential = \"camera-front-door\"\n",
                     "cameras table applies to the storage role only")

    def test_each_required_role_key_is_refused_when_missing(self) -> None:
        for role, table in TABLES.items():
            for key in table:
                with self.subTest(role=role, key=key):
                    if key == "service_user":
                        continue
                    self.refused(role_text(role, omit=(key,)), f"{role}.{key} is required")

    def test_optional_keys_may_be_omitted(self) -> None:
        for role in ("vision", "hub"):
            with self.subTest(role=role):
                self.assertEqual(parse_text(role_text(role)).memory_max, "1G")

    def test_role_values_are_validated(self) -> None:
        cases = [
            (role_text("vision", node_id='"Bad Node"'), "vision.node_id"),
            (role_text("vision", storage_url='"http://192.0.2.20:8790"'), "vision.storage_url"),
            (role_text("vision", storage_instance_id='"ABC"'), "vision.storage_instance_id"),
            (role_text("vision", listen_address='"0.0.0.0"'), "vision.listen_address"),
            (role_text("vision", port="80"), "vision.port"),
            (role_text("vision", release_source='"relative/path"'), "vision.release_source"),
            (role_text("vision", service_user='"root"'), "vision.service_user"),
            (role_text("vision", read_group='"picket-read"'), "vision has unknown key read_group"),
            (role_text("hub", public_origin='"https://hub.example.net/app"'), "hub.public_origin"),
            (role_text("hub", storage_url='"http://192.0.2.20:8790"'), "hub.storage_url"),
            (role_text("hub", storage_node_id='"Bad Node"'), "hub.storage_node_id"),
            (role_text("hub", vision_url='"http://vision.local:18690"', vision_node_id='"vision-hub"'), "hub.vision_url"),
            (role_text("hub", vision_url='"https://vision.local:18690"'), "must be set together"),
            (role_text("hub", credentials='["Bad Name"]'), "hub.credentials"),
        ]
        for text, key in cases:
            with self.subTest(key=key):
                self.refused(text, key)

    def test_hub_lists_its_identity_credential(self) -> None:
        desc = parse_text(role_text("hub", credentials='["hub-identity-hmac"]'))
        self.assertEqual(desc.all_credentials, ("hub-tls-key", "hub-identity-hmac"))

    def test_unit_kind_defaults_to_system(self) -> None:
        self.assertEqual(parse_text(role_text("hub")).unit_kind, "system")
        self.refused(role_text("hub", unit_kind='"user"'), "hub.unit_kind")

    def test_python_defaults_to_system_for_hub_and_vision(self) -> None:
        for role in ("vision", "hub"):
            with self.subTest(role=role):
                desc = parse_text(role_text(role))
                self.assertEqual(desc.python, "system")
                self.assertFalse(desc.uses_venv)

    def test_python_venv_is_accepted_for_hub_and_vision(self) -> None:
        for role in ("vision", "hub"):
            with self.subTest(role=role):
                desc = parse_text(role_text(role, python='"venv"'))
                self.assertEqual(desc.python, "venv")
                self.assertTrue(desc.uses_venv)

    def test_python_values_are_checked_without_echoing_them(self) -> None:
        for role in ("vision", "hub"):
            with self.subTest(role=role):
                with self.assertRaises(DescriptorError) as ctx:
                    parse_text(role_text(role, python='"/usr/bin/python3.13-secret"'))
                self.assertIn(f"{role}.python must be one of: system, venv", str(ctx.exception))
                self.assertNotIn("secret", str(ctx.exception))
        self.refused(role_text("hub", python="true"), "hub.python")

    def test_python_is_refused_for_storage(self) -> None:
        text = fakes.DESCRIPTOR_TEXT.replace('read_group = "picket-read"', 'read_group = "picket-read"\npython = "venv"')
        self.refused(text, "storage has unknown key python")
        self.assertEqual(parse_text(fakes.DESCRIPTOR_TEXT).python, "system")

    def test_vision_spool_limits_may_be_set(self) -> None:
        desc = parse_text(role_text("vision", spool_max_bytes="1073741824", spool_max_age_seconds="3600"))
        self.assertEqual((desc.settings["spool_max_bytes"], desc.settings["spool_max_age_seconds"]), (1073741824, 3600))
        self.refused(role_text("vision", spool_max_bytes="0"), "vision.spool_max_bytes")


if __name__ == "__main__":
    unittest.main()
