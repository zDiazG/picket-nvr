"""Rendered systemd units for the vision and hub roles, and the root helper's acceptance of them."""

from __future__ import annotations

import dataclasses
import tempfile
import tomllib
import unittest
from pathlib import Path

import deploy_fakes as fakes
from picket_deploy import unit
from picket_deploy import plan
from picket_deploy.descriptor import parse

VISION = """
schema = 1
roles = ["vision"]

[vision]
credentials = ["camera-cred"]
release_source = "/work/picket-vision"
release_version = "0.1.0"
listen_address = "192.0.2.30"
port = 8795
node_id = "vision-01"
storage_url = "https://192.0.2.20:8790"
storage_instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
"""

HUB = """
schema = 1
roles = ["hub"]

[hub]
release_source = "/work/picket-hub"
release_version = "0.1.0"
listen_address = "192.0.2.40"
port = 8443
public_origin = "https://hub.example.net"
storage_url = "https://192.0.2.20:8790"
storage_node_id = "storage-01"
"""

SECRET = "SUPER-SECRET-VALUE-7f3a"


def render(text: str) -> str:
    return unit.render_unit(parse(tomllib.loads(text)))


def directive_lines(text: str, key: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(key + "=")]


class VisionUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = render(VISION)

    def test_exec_start_runs_the_vision_service_with_its_paths(self) -> None:
        self.assertIn("ExecStart=/usr/bin/python3 -m picket_vision.service --config /etc/picket/vision.toml "
                      "--state-dir /var/lib/picket/vision --restreamer-binary /opt/picket/bin/restreamer "
                      "--segment-seconds 60",
                      self.text.splitlines())

    def test_runs_as_its_own_account_and_reaches_the_release_by_pythonpath(self) -> None:
        self.assertIn("User=picket-vision", self.text.splitlines())
        self.assertIn("Group=picket-vision", self.text.splitlines())
        self.assertIn("Environment=PYTHONPATH=/opt/picket/vision/current PYTHONDONTWRITEBYTECODE=1",
                      self.text.splitlines())
        self.assertNotIn("WorkingDirectory=", self.text)

    def test_state_and_cache_directories_follow_the_role(self) -> None:
        self.assertIn("StateDirectory=picket/vision", self.text.splitlines())
        self.assertIn("StateDirectoryMode=0750", self.text.splitlines())
        self.assertIn("CacheDirectory=picket/vision", self.text.splitlines())

    def test_credentials_are_loaded_by_path_for_tls_and_listed_names(self) -> None:
        self.assertEqual(directive_lines(self.text, "LoadCredential"), [
            "LoadCredential=vision-tls-key:/etc/picket/credentials/vision-tls-key",
            "LoadCredential=camera-cred:/etc/picket/credentials/camera-cred",
        ])

    def test_precheck_and_hardening_match_the_storage_unit(self) -> None:
        self.assertIn("ExecCondition=/usr/bin/python3 -c \"", self.text)
        for line in ("NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes",
                     "UMask=0027", "MemoryMax=1G", "Restart=on-failure", "WantedBy=multi-user.target"):
            self.assertIn(line, self.text.splitlines())
        self.assertNotIn("RequiresMountsFor=", self.text)

    def test_unit_names_no_secret_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "credentials").mkdir()
            Path(tmp, "credentials", "vision-tls-key").write_text(SECRET + "\n")
            desc = dataclasses.replace(parse(tomllib.loads(VISION)), etc_dir=tmp)
            text = unit.render_unit(desc)
        self.assertNotIn(SECRET, text)
        self.assertIn(f"LoadCredential=vision-tls-key:{tmp}/credentials/vision-tls-key", text.splitlines())


class HubUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = render(HUB)

    def test_exec_start_runs_the_hub_with_its_config(self) -> None:
        self.assertIn("ExecStart=/usr/bin/python3 -m picket_hub --config /etc/picket/hub.toml",
                      self.text.splitlines())

    def test_runs_as_its_own_account_with_its_state_directory(self) -> None:
        self.assertIn("User=picket-hub", self.text.splitlines())
        self.assertIn("StateDirectory=picket/hub", self.text.splitlines())
        self.assertIn("PYTHONPATH=/opt/picket/hub/current", self.text)
        self.assertNotIn("WorkingDirectory=", self.text)

    def test_tls_and_listed_credentials_are_loaded_by_path(self) -> None:
        text = render(HUB.replace("[hub]\n", '[hub]\ncredentials = ["hub-identity-hmac"]\n'))
        self.assertEqual(directive_lines(text, "LoadCredential"), [
            "LoadCredential=hub-tls-key:/etc/picket/credentials/hub-tls-key",
            "LoadCredential=hub-identity-hmac:/etc/picket/credentials/hub-identity-hmac",
        ])

    def test_hub_config_uses_the_installed_certificate_and_systemd_key(self) -> None:
        desc = parse(tomllib.loads(HUB))
        config = unit.render_role_config(desc, "ignored")
        self.assertIn('client_cert = "/etc/picket/tls/hub.crt"', config)
        self.assertIn('client_key = "/run/credentials/picket-hub.service/hub-tls-key"', config)

    def test_hub_identity_key_is_loaded_in_addition_to_shared_hmac(self) -> None:
        desc = parse(tomllib.loads(HUB.replace(
            "storage_node_id = \"storage-01\"",
            'storage_node_id = "storage-01"\ncredentials = ["hub-identity-hmac"]')))
        self.assertEqual(desc.all_credentials, ("hub-tls-key", "hub-identity-hmac"))
        self.assertEqual(directive_lines(unit.render_unit(desc), "LoadCredential"), [
            "LoadCredential=hub-tls-key:/etc/picket/credentials/hub-tls-key",
            "LoadCredential=hub-identity-hmac:/etc/picket/credentials/hub-identity-hmac",
        ])

    def test_no_restreamer_precheck_and_no_credentials_without_a_listed_name(self) -> None:
        self.assertNotIn("ExecCondition=", self.text)
        self.assertEqual(directive_lines(self.text, "LoadCredential"), [
            "LoadCredential=hub-tls-key:/etc/picket/credentials/hub-tls-key",
        ])

    def test_hub_config_can_poll_a_local_vision_role(self) -> None:
        text = unit.render_role_config(parse(tomllib.loads(HUB.replace(
            'storage_node_id = "storage-01"',
            'storage_node_id = "storage-01"\nvision_url = "https://127.0.0.1:18690"\nvision_node_id = "vision-hub"'))), "ignored")
        self.assertIn('[vision]\nbase_url = "https://127.0.0.1:18690"\nnode_id = "vision-hub"', text)


class VenvUnitTests(unittest.TestCase):
    """python = "venv" runs the role's own interpreter through the current link, and nothing else changes."""

    def test_hub_exec_start_uses_the_release_venv(self) -> None:
        text = render(HUB.replace("[hub]\n", '[hub]\npython = "venv"\n'))
        self.assertIn("ExecStart=/opt/picket/hub/current/venv/bin/python -m picket_hub --config /etc/picket/hub.toml",
                      text.splitlines())
        self.assertNotIn("/usr/bin/python3", text)
        self.assertEqual(render(HUB), render(HUB.replace("[hub]\n", '[hub]\npython = "system"\n')))

    def test_vision_exec_condition_and_exec_start_use_the_release_venv(self) -> None:
        text = render(VISION.replace("[vision]\n", '[vision]\npython = "venv"\n'))
        self.assertIn("ExecStart=/opt/picket/vision/current/venv/bin/python -m picket_vision.service "
                      "--config /etc/picket/vision.toml --state-dir /var/lib/picket/vision "
                      "--restreamer-binary /opt/picket/bin/restreamer --segment-seconds 60", text.splitlines())
        self.assertTrue(any(line.startswith("ExecCondition=/opt/picket/vision/current/venv/bin/python -c ")
                            for line in text.splitlines()))
        self.assertNotIn("/usr/bin/python3", text)

    def test_storage_unit_keeps_the_system_interpreter(self) -> None:
        self.assertIn("ExecStart=/usr/bin/python3 -m picket_storage.service", unit.render_unit(fakes.make_descriptor()))


class StorageUnitTests(unittest.TestCase):
    def test_storage_unit_keeps_private_devices_sandboxing(self) -> None:
        text = unit.render_unit(fakes.make_descriptor())
        self.assertIn("PrivateDevices=yes", text.splitlines())

    def test_storage_unit_keeps_its_own_shape(self) -> None:
        text = unit.render_unit(fakes.make_descriptor())
        self.assertIn("Description=Picket storage node", text)
        self.assertIn("RequiresMountsFor=/srv/picket-media", text)
        self.assertIn("ExecStartPre=/usr/bin/python3 -c ", text)
        self.assertIn("s.bind(('192.0.2.20',0))", text)
        self.assertNotIn("WorkingDirectory=", text)

    def test_every_role_stops_its_children_through_the_service(self) -> None:
        # FFmpeg writes its open segment only when the service stops it alone; a second signal
        # from systemd makes it exit without the segment.
        for text in (unit.render_unit(fakes.make_descriptor()), render(VISION), render(HUB)):
            with self.subTest(text.splitlines()[1]):
                self.assertEqual(directive_lines(text, "KillMode"), ["KillMode=mixed"])
                self.assertEqual(directive_lines(text, "TimeoutStopSec"), ["TimeoutStopSec=120"])


class HelperAcceptsUnitsTests(unittest.TestCase):
    """The root helper validates every unit it writes. Vision and hub units must pass that check."""

    def setUp(self) -> None:
        self.sandbox = fakes.Sandbox()
        self.addCleanup(self.sandbox.close)

    def test_vision_and_hub_units_pass_the_allowlist(self) -> None:
        self.sandbox.helper.validate_unit(render(VISION))
        self.sandbox.helper.validate_unit(render(HUB))

    def test_helper_refuses_working_directory(self) -> None:
        text = render(HUB).replace("[Service]\n", "[Service]\nWorkingDirectory=/opt/picket/hub/current\n")
        with self.assertRaises(self.sandbox.helper_module.Refused):
            self.sandbox.helper.validate_unit(text)

    def test_storage_unit_boot_network_check_passes_root_helper_allowlist(self) -> None:
        media = fakes.MEDIA
        self.sandbox.helper._ismount = lambda path: True
        self.sandbox.helper.real(media).mkdir(parents=True, exist_ok=True)
        self.sandbox.helper.real("/etc/picket").mkdir(parents=True, exist_ok=True)
        self.sandbox.helper.verb_register_media_root(media)
        self.sandbox.helper.validate_unit(unit.render_unit(fakes.make_descriptor()), "storage")

    def test_root_helper_allows_only_manager_reexec_without_a_unit(self) -> None:
        calls = []
        self.sandbox.helper._run = lambda argv: calls.append(argv)
        self.assertEqual(self.sandbox.helper.verb_systemctl("daemon-reexec"), "done")
        self.assertEqual(calls, [["systemctl", "daemon-reexec"]])
        with self.assertRaises(self.sandbox.helper_module.Refused):
            self.sandbox.helper.verb_systemctl("daemon-reexec", "picket-storage.service")


class RuntimeWatchdogPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = fakes.Sandbox()
        self.addCleanup(self.sandbox.close)
        self.desc = fakes.make_descriptor()

    def test_default_off_does_not_create_a_manager_dropin(self) -> None:
        item = plan._watchdog_item(self.desc, self.sandbox.host)
        self.assertEqual(item.state, "keep")
        self.assertEqual(item.steps, ())

    def test_enabled_requires_watchdog_device_and_reexecs_systemd(self) -> None:
        enabled = dataclasses.replace(self.desc, settings={"runtime_watchdog": True})
        item = plan._watchdog_item(enabled, self.sandbox.host)
        self.assertEqual(item.state, "blocked")
        device = self.sandbox.host.real("/dev/watchdog0")
        device.parent.mkdir(parents=True, exist_ok=True)
        device.touch()
        item = plan._watchdog_item(enabled, self.sandbox.host)
        self.assertEqual(item.state, "change")
        self.assertEqual([(s.verb, s.args) for s in item.steps], [("write-watchdog", ("on",))])

    def test_disabling_an_existing_setting_writes_zero(self) -> None:
        target = self.sandbox.host.real(plan.WATCHDOG_DROPIN)
        target.parent.mkdir(parents=True)
        target.write_text("[Manager]\nRuntimeWatchdogSec=30s\n")
        item = plan._watchdog_item(self.desc, self.sandbox.host)
        self.assertEqual(item.state, "change")
        self.assertEqual([(s.verb, s.args) for s in item.steps], [("write-watchdog", ("off",))])

    def test_root_helper_writes_only_the_fixed_watchdog_dropin(self) -> None:
        helper = self.sandbox.helper
        calls = []
        helper._run = lambda argv: calls.append(argv)
        self.assertEqual(helper.verb_write_watchdog("on"), "done")
        written = helper.real(plan.WATCHDOG_DROPIN)
        self.assertEqual(written.read_text(), "[Manager]\nRuntimeWatchdogSec=30s\n")
        self.assertEqual(calls, [["systemctl", "daemon-reexec"]])
        helper.verb_write_watchdog("off")
        self.assertNotIn("RuntimeWatchdogSec=30s", written.read_text())
        with self.assertRaises(self.sandbox.helper_module.Refused):
            helper.verb_write_watchdog("60s")
        self.assertEqual(self.sandbox.helper_module.WATCHDOG_DROPIN, plan.WATCHDOG_DROPIN)


if __name__ == "__main__":
    unittest.main()
