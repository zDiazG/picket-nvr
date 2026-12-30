"""Plan and apply against a temporary root-prefixed filesystem and a fake root runner."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import unittest
from unittest import mock

import deploy_fakes as fakes
from picket_deploy import apply as apply_module
from picket_deploy import cli, component, plan, preflight, status
from picket_deploy.host import HostAccessError
from picket_deploy.runner import PrintRunner

MARKER = ".picket-media.toml"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host, self.desc = self.sb.host, self.sb.desc
        fakes.add_credentials(self.host, self.desc)
        self.log: list[str] = []

    def apply(self, **kwargs) -> int:
        return apply_module.run(self.desc, self.host, self.sb.runner(), self.sb.state, out=self.log.append, **kwargs)

    def media(self, name: str = ""):
        return self.host.real(self.desc.media_root) / name


class PlanTests(Base):
    def test_plan_changes_nothing_and_is_stable(self) -> None:
        before = self.host.snapshot()
        first = plan.render(self.desc, plan.build(self.desc, self.host, None))
        second = plan.render(self.desc, plan.build(self.desc, self.host, None))
        self.assertEqual(first, second)
        self.assertEqual(before, self.host.snapshot())
        self.assertFalse(self.sb.state.exists())
        self.assertEqual(self.sb.calls, [])

    def test_plan_lists_every_change_on_a_fresh_host(self) -> None:
        text = plan.render(self.desc, plan.build(self.desc, self.host, None))
        for expected in ("create group picket-read", "create system user picket-storage",
                         "tmpfiles.d entry", "/opt/picket/storage/0.1.0", "/opt/picket/storage/current",
                         "configuration skeleton /etc/picket/storage.toml", "credentials directory",
                         "/etc/picket/storage.d", "(root:root 0700)", "unit /etc/systemd/system/picket-storage.service",
                         "media root /srv/picket-media (picket-storage:picket-read 2750)",
                         "initialize media marker", "enable picket-storage.service", "tcp/8790", "192.0.2.20"):
            self.assertIn(expected, text)
        self.assertNotIn("start picket-storage", text)
        self.assertIn("change(s) pending", text)

    def test_plan_without_read_group_uses_0750_and_skips_group(self) -> None:
        desc = fakes.make_descriptor(fakes.DESCRIPTOR_TEXT.replace('read_group = "picket-read"\n', ""))
        text = plan.render(desc, plan.build(desc, self.host, None))
        self.assertNotIn("create group", text)
        self.assertIn("(picket-storage:picket-storage 0750)", text)

    def test_plan_start_flag_adds_start(self) -> None:
        text = plan.render(self.desc, plan.build(self.desc, self.host, None, start=True))
        self.assertIn("start picket-storage.service", text)

    def test_plan_marks_foreign_data_as_blocked(self) -> None:
        (self.media() / "photos").mkdir()
        items = plan.build(self.desc, self.host, None)
        self.assertEqual([i.state for i in items if "marker" in i.description], ["blocked"])

    def test_plan_names_a_missing_credential_file(self) -> None:
        self.host.missing_credentials.add(f"{self.desc.credentials_dir}/storage-tls-key")
        descriptions = [item.description for item in plan.build(self.desc, self.host, None)
                        if item.state == "blocked"]
        self.assertIn("required credential file is missing: /etc/picket/credentials/storage-tls-key",
                      descriptions)

    def test_a_credential_this_user_may_not_look_at_is_not_called_missing(self) -> None:
        """Regression: the credentials directory is root-only, so a normal user got a traceback or a
        false "missing" and could never apply."""
        self.host.credentials_hidden = True
        items = [i for i in plan.build(self.desc, self.host, None) if "/credentials/" in i.description]
        self.assertTrue(items)
        self.assertEqual({i.state for i in items}, {"keep"})
        self.assertIn("not visible to this user", items[0].description)


class VenvPlanTests(unittest.TestCase):
    """python = "venv" for the hub: the order of the venv steps and what the plan refuses or keeps."""

    LOCK = "fastapi==0.163.0 \\\n    --hash=sha256:" + "a" * 64 + "\n"

    def setUp(self) -> None:
        self.sb = fakes.Sandbox()
        self.addCleanup(self.sb.close)
        self.host = self.sb.host
        source = self.host.real("/work/picket-hub")
        (source / "src/picket_hub").mkdir(parents=True)
        (source / "src/picket_hub/__init__.py").write_text("")
        (source / "requirements.lock").write_text(self.LOCK)
        self.desc = fakes.make_descriptor(fakes.HUB_TEXT + 'python = "venv"\n')
        fakes.add_credentials(self.host, self.desc)

    def descriptions(self, items=None) -> list[str]:
        return [i.description for i in (items if items is not None else plan.build(self.desc, self.host, None))]

    def test_the_venv_comes_after_the_tree_and_before_the_switch_and_the_unit(self) -> None:
        items = plan.build(self.desc, self.host, None)
        descs = self.descriptions(items)
        def at(prefix: str) -> int:
            return next(k for k, text in enumerate(descs) if text.startswith(prefix))
        self.assertLess(at("install release 0.1.0"), at("install requirements.lock"))
        self.assertLess(at("install requirements.lock"), at("create virtual environment"))
        self.assertLess(at("create virtual environment"), at("point /opt/picket/hub/current"))
        self.assertLess(at("create virtual environment"), at("write unit"))
        lock = next(i.steps[0] for i in items if i.description.startswith("install requirements.lock"))
        self.assertEqual((lock.verb, lock.args), ("install-file", (
            "/opt/picket/hub/0.1.0/requirements.lock", "/work/picket-hub/requirements.lock",
            "root", "root", "0644", "--create-only")))
        venv = next(i.steps[0] for i in items if i.description.startswith("create virtual environment"))
        self.assertEqual((venv.verb, venv.args), ("make-venv", ("/opt/picket/hub/0.1.0", "picket-hub")))
        self.assertTrue(any(d.startswith("install python3-venv") for d in descs))

    def test_the_system_python_plans_no_venv(self) -> None:
        descs = self.descriptions(plan.build(fakes.make_descriptor(fakes.HUB_TEXT), self.host, None))
        self.assertFalse([d for d in descs if "venv" in d or "requirements.lock" in d])

    def test_a_missing_lock_blocks_the_plan_and_preflight(self) -> None:
        (self.host.real("/work/picket-hub") / "requirements.lock").unlink()
        items = plan.build(self.desc, self.host, None)
        self.assertEqual([i.state for i in items if "requirements.lock" in i.description], ["blocked"])
        checks = {c.name: c for c in preflight.run(self.desc, self.host)}
        self.assertEqual(checks["requirements lock"].level, "error")

    def test_an_installed_venv_is_kept(self) -> None:
        release = self.host.real("/opt/picket/hub/0.1.0")
        (release / "venv").mkdir(parents=True)
        (release / "venv/pyvenv.cfg").write_text("home = /usr/bin\n")
        (release / "requirements.lock").write_text(self.LOCK)
        items = plan.build(self.desc, self.host, None)
        self.assertEqual([i.state for i in items if "virtual environment" in i.description], ["keep"])
        self.assertFalse([i for i in items if i.description.startswith("create virtual environment")])
        self.assertFalse([d for d in self.descriptions(items) if "python3-venv" in d])
        checks = {c.name: c for c in preflight.run(self.desc, self.host)}
        self.assertNotIn("python3-venv", checks)

    def test_python3_venv_is_checked_by_preflight_and_planned_as_a_package(self) -> None:
        checks = {c.name: c for c in preflight.run(self.desc, self.host)}
        self.assertEqual(checks["python3-venv"].level, "error")
        checks = {c.name: c for c in preflight.run(self.desc, self.host, install_missing=True)}
        self.assertEqual(checks["python3-venv"].level, "warn")
        self.host.installed_packages.add("python3-venv")
        self.assertFalse([d for d in self.descriptions() if "python3-venv" in d])


class ApplyTests(Base):
    def test_missing_credential_refuses_before_running_any_step(self) -> None:
        self.host.missing_credentials.add(f"{self.desc.credentials_dir}/storage-tls-key")
        self.assertEqual(self.apply(start=True), apply_module.EXIT_REFUSED)
        self.assertIn("/etc/picket/credentials/storage-tls-key", "\n".join(self.log))
        self.assertEqual(self.sb.steps_run, [])

    def test_fresh_apply_converges(self) -> None:
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertTrue(self.host.user_exists("picket-storage"))
        self.assertEqual(self.host.readlink("/opt/picket/storage/current"), "/opt/picket/storage/0.1.0")
        self.assertTrue(self.host.exists("/opt/picket/storage/0.1.0/picket_storage/service.py"))
        self.assertTrue(self.host.exists("/opt/picket/storage/0.1.0/.tree-sha256"))
        self.assertEqual(self.host.mode("/etc/picket/credentials"), 0o700)
        self.assertEqual(self.host.mode("/etc/picket/storage.d"), 0o755)
        self.assertEqual(self.host.mode(self.desc.media_root), 0o2750)
        self.assertEqual(self.host.owner_group(self.desc.media_root), ("picket-storage", "picket-read"))
        unit = self.host.read_text("/etc/systemd/system/picket-storage.service")
        for line in ("NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "UMask=0027",
                     "MemoryMax=1G", "RequiresMountsFor=/srv/picket-media", "StateDirectory=picket/storage",
                     "LoadCredential=camera-front-door:/etc/picket/credentials/camera-front-door",
                     "LoadCredential=storage-tls-key:/etc/picket/credentials/storage-tls-key",
                     "Restart=on-failure", "ExecCondition=",
                     "ExecStart=/usr/bin/python3 -m picket_storage.service --config /etc/picket/storage.toml "
                     "--state-dir /var/lib/picket/storage"):
            self.assertIn(line, unit)
        self.assertEqual(self.host.units["picket-storage.service"]["enabled"], "enabled")
        self.assertNotEqual(self.host.units["picket-storage.service"].get("active"), "active")
        self.assertIn("converged", self.log[-1])

    def test_marker_and_config_share_one_new_instance_id(self) -> None:
        self.apply()
        marker = self.media(MARKER).read_text()
        config = self.host.read_text("/etc/picket/storage.toml")
        self.assertIn('component = "storage"', marker)
        instance = marker.split('instance_id = "')[1].split('"')[0]
        self.assertIn(f'instance_id = "{instance}"', config)
        self.assertEqual(self.host.mode(f"{self.desc.media_root}/{MARKER}"), 0o640)

    def test_config_skeleton_is_valid_toml_with_the_camera(self) -> None:
        import tomllib
        self.apply()
        data = tomllib.loads(self.host.read_text("/etc/picket/storage.toml"))
        self.assertEqual(data["media"]["filesystem_uuid"], fakes.FS_UUID)
        self.assertEqual(data["listen"]["address"], "192.0.2.20")
        self.assertEqual(data["camera"][0]["onvif"], "192.0.2.50:5000")

    def test_second_apply_is_idempotent(self) -> None:
        self.apply()
        steps_first = len(self.sb.steps_run)
        snapshot = self.host.snapshot()
        self.log.clear()
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertEqual(len(self.sb.steps_run), steps_first, "second run issued privileged steps")
        self.assertEqual(snapshot, self.host.snapshot())
        self.assertEqual(plan.pending(plan.build(self.desc, self.host, plan.choose_instance_id(self.desc, self.host))), [])

    def test_operator_config_is_never_overwritten(self) -> None:
        self.apply()
        path = self.host.real("/etc/picket/storage.toml")
        path.write_text("# edited by the operator\n" + path.read_text())
        edited = path.read_text()
        self.assertEqual(self.apply(), 0)
        self.assertEqual(path.read_text(), edited)

    def test_existing_operator_config_is_kept_on_a_fresh_install(self) -> None:
        (self.host.real("/etc/picket")).mkdir()
        (self.host.real("/etc/picket/storage.toml")).write_text("# mine\n")
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertEqual(self.host.read_text("/etc/picket/storage.toml"), "# mine\n")

    def test_helper_refuses_to_clobber_config_even_if_asked(self) -> None:
        self.apply()
        staged = self.sb.state / "x.toml"
        staged.write_text("replacement\n")
        original = self.host.read_text("/etc/picket/storage.toml")
        result = self.sb.helper.dispatch(["install-file", "/etc/picket/storage.toml", str(staged),
                                          "root", "root", "0644", "--create-only"])
        self.assertIn("kept", result)
        self.assertEqual(self.host.read_text("/etc/picket/storage.toml"), original)

    def test_media_marker_is_never_rewritten(self) -> None:
        self.apply()
        marker = self.media(MARKER)
        marker.write_text(marker.read_text() + "# operator note\n")
        kept = marker.read_text()
        self.apply()
        self.assertEqual(marker.read_text(), kept)

    def test_existing_marker_instance_wins_over_a_new_one(self) -> None:
        self.media(MARKER).write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{fakes.INSTANCE}"\ncreation_release = "0.0.1"\n')
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertIn(fakes.INSTANCE, self.host.read_text("/etc/picket/storage.toml"))

    def test_marker_is_not_written_into_a_non_empty_root(self) -> None:
        (self.media() / "photos").mkdir()
        self.assertEqual(self.apply(), apply_module.EXIT_REFUSED)
        self.assertFalse(self.media(MARKER).exists())
        self.assertEqual(self.sb.steps_run, [])

    def test_preflight_error_refuses_before_any_change(self) -> None:
        self.host.mount_uuid = "ffffffff-0000-4000-8000-000000000002"
        before = self.host.snapshot()
        self.assertEqual(self.apply(), apply_module.EXIT_REFUSED)
        self.assertEqual(self.sb.steps_run, [])
        self.assertEqual(before, self.host.snapshot())
        self.assertEqual(self.history()[-1]["outcome"], "refused")

    def history(self) -> list[dict]:
        text = (self.sb.state / "history.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines()]

    def test_history_records_verbs_without_content(self) -> None:
        self.apply()
        self.apply()
        entries = self.history()
        self.assertEqual([e["outcome"] for e in entries], ["ok", "ok"])
        self.assertEqual(entries[1]["verbs"], [])
        verbs = {v[0] for v in entries[0]["verbs"]}
        self.assertTrue({"create-user", "install-file", "install-tree", "write-unit", "systemctl"} <= verbs)
        self.assertNotIn("NoNewPrivileges", json.dumps(entries))
        self.assertEqual((self.sb.state / "history.jsonl").stat().st_mode & 0o777, 0o600)

    def test_failed_step_is_reported_and_recorded(self) -> None:
        self.sb._run = lambda argv: (_ for _ in ()).throw(self.sb.helper_module.Failed("boom"))
        self.sb.helper._run = self.sb._run
        self.assertEqual(self.apply(), apply_module.EXIT_FAILED)
        self.assertEqual(self.history()[-1]["outcome"], "failed")

    def test_lock_contention(self) -> None:
        self.sb.state.mkdir(parents=True)
        with open(self.sb.state / "lock", "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.apply(), apply_module.EXIT_LOCKED)
        self.assertEqual(self.sb.steps_run, [])
        self.assertEqual(self.apply(), 0)

    def test_start_flag_starts_the_unit(self) -> None:
        self.assertEqual(self.apply(start=True), 0, "\n".join(self.log))
        self.assertEqual(self.host.units["picket-storage.service"]["active"], "active")


class PackagePolicyTests(Base):
    def test_manage_packages_installs_missing_essentials(self) -> None:
        self.host.commands.discard("ffmpeg")
        self.host.commands.discard("ffprobe")
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertIn(["apt-get", "install", "-y", "--no-install-recommends", "ffmpeg"], self.sb.calls)

    def test_unmanaged_host_refuses_without_install_missing(self) -> None:
        self.desc = fakes.make_descriptor("manage_packages = false\n" + fakes.DESCRIPTOR_TEXT)
        self.host.commands.discard("openssl")
        self.assertEqual(self.apply(), apply_module.EXIT_REFUSED)
        self.assertTrue(any("openssl" in line for line in self.log))
        self.assertEqual(self.sb.steps_run, [])
        self.assertEqual(self.apply(install_missing=True), 0, "\n".join(self.log))
        self.assertTrue(any(c[0] == "apt-get" and "openssl" in c for c in self.sb.calls))

    def test_arch_uses_pacman_and_arch_package_names(self) -> None:
        self.host.release = {"ID": "arch"}
        (self.host.real("/etc/os-release")).write_text('ID=arch\n')
        self.host.commands.discard("python3")
        self.assertEqual(self.apply(), 0, "\n".join(self.log))
        self.assertIn(["pacman", "-S", "--needed", "--noconfirm", "python"], self.sb.calls)


class PrintRootCommandsTests(Base):
    def test_prints_a_script_and_changes_nothing(self) -> None:
        before = self.host.snapshot()
        runner = PrintRunner("picket-root-helper")
        code = apply_module.run(self.desc, self.host, runner, self.sb.state, print_only=True, out=self.log.append)
        self.assertEqual(code, 0)
        script = runner.script()
        self.assertIn("set -euo pipefail", script)
        self.assertIn("picket-root-helper create-user picket-storage", script)
        self.assertIn("picket-root-helper register-media-root /srv/picket-media", script)
        self.assertIn("<<'PICKET_EOF'", script)
        self.assertEqual(before, self.host.snapshot())
        self.assertFalse(self.sb.state.exists())
        self.assertEqual(self.sb.calls, [])


class CliTests(Base):
    def write_descriptor(self):
        path = self.sb.state.parent / "host.toml"
        path.write_text(fakes.DESCRIPTOR_TEXT)
        return str(path)

    def call(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), host=self.host)
        return code, out.getvalue(), err.getvalue()

    def test_preflight_plan_and_status(self) -> None:
        descriptor = self.write_descriptor()
        code, out, _ = self.call("preflight", "-d", descriptor)
        self.assertEqual(code, 0)
        self.assertIn("[ok   ] python", out)
        code, out, _ = self.call("plan", "-d", descriptor)
        self.assertEqual(code, 0)
        self.assertIn("change(s) pending", out)
        code, out, _ = self.call("status", "-d", descriptor)
        self.assertIn("current: not set", out)
        self.assertIn("not installed", out)

    def test_preflight_exit_code_on_error(self) -> None:
        self.host.python = (3, 9, 0)
        code, out, _ = self.call("preflight", "-d", self.write_descriptor())
        self.assertEqual(code, apply_module.EXIT_REFUSED)
        self.assertIn("[error] python", out)

    def test_bad_descriptor_names_the_key(self) -> None:
        path = self.sb.state.parent / "bad.toml"
        path.write_text(fakes.DESCRIPTOR_TEXT.replace("192.0.2.20", "0.0.0.0"))
        code, _, err = self.call("plan", "-d", str(path))
        self.assertEqual(code, apply_module.EXIT_REFUSED)
        self.assertIn("host.bind", err)
        self.assertNotIn("0.0.0.0", err)

    def test_print_root_commands_through_the_cli(self) -> None:
        before = self.host.snapshot()
        code, out, _ = self.call("apply", "--print-root-commands", "-d", self.write_descriptor(),
                                 "--state-dir", str(self.sb.state))
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("#!/usr/bin/env bash"))
        self.assertEqual(before, self.host.snapshot())
        self.assertFalse(self.sb.state.exists())


class StatusTests(Base):
    def test_status_after_apply(self) -> None:
        self.apply(start=True)
        state_dir = self.host.real(self.desc.state_dir)
        state_dir.mkdir(parents=True)
        (state_dir / "status.json").write_text(json.dumps({"recorder": "running", "cameras": [1, 2], "bytes": 5}))
        text = "\n".join(status.collect(self.desc, self.host))
        self.assertIn("installed versions: 0.1.0", text)
        self.assertIn("current: /opt/picket/storage/0.1.0", text)
        self.assertIn("active, enabled", text)
        self.assertIn("recorder: running", text)
        self.assertIn("cameras: list of 2", text)

    def test_status_survives_a_media_marker_this_user_cannot_read(self) -> None:
        with mock.patch.object(component, "media_layout", side_effect=HostAccessError("no")):
            text = "\n".join(status.collect(self.desc, self.host))
        self.assertIn("media unreadable by this user", text)

    def test_unreadable_status_json(self) -> None:
        text = "\n".join(status.collect(self.desc, self.host))
        self.assertIn("status.json: not readable or not present", text)
        state_dir = self.host.real(self.desc.state_dir)
        state_dir.mkdir(parents=True)
        (state_dir / "status.json").write_text("{nope")
        self.assertIn("not valid JSON", "\n".join(status.collect(self.desc, self.host)))


if __name__ == "__main__":
    unittest.main()
