"""Fakes shared by the deploy tests. Nothing here touches the real system or calls sudo."""

from __future__ import annotations

import hashlib
import importlib.machinery
import json
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from picket_deploy import descriptor as descriptor_module  # noqa: E402
from picket_deploy import extra_sources, restreamer as restreamer_module  # noqa: E402
from picket_deploy.host import Host  # noqa: E402
from picket_deploy.runner import HelperRunner, RootRunner, RunnerError  # noqa: E402
from picket_deploy.host import tree_digest  # noqa: E402

HELPER_PATH = ROOT / "picket-root-helper"
FS_UUID = "0a1b2c3d-0000-4000-8000-000000000001"
INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
MEDIA = "/srv/picket-media"
SOURCE = "/work/picket-storage"

DESCRIPTOR_TEXT = f"""
schema = 1
roles = ["storage"]

[host]
bind = ["192.0.2.20"]
media_root = "{MEDIA}"
filesystem_uuid = "{FS_UUID}"

[storage]
release_source = "{SOURCE}"
release_version = "0.1.0"
read_group = "picket-read"
credentials = ["storage-tls-key"]

[cameras.front-door]
address = "192.0.2.50"
vendor = "acme"
credential = "camera-front-door"
"""

VISION_TEXT = """
schema = 1
roles = ["vision"]

[vision]
release_source = "/work/picket-vision"
release_version = "0.1.0"
listen_address = "192.0.2.30"
port = 8795
node_id = "vision-01"
storage_url = "https://192.0.2.20:8790"
storage_instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
"""

HUB_TEXT = """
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


def load_helper_module():
    loader = importlib.machinery.SourceFileLoader("picket_root_helper", str(HELPER_PATH))
    spec = importlib.util.spec_from_loader("picket_root_helper", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["picket_root_helper"] = module
    loader.exec_module(module)
    return module


def make_descriptor(text: str = DESCRIPTOR_TEXT):
    import tomllib
    return descriptor_module.parse(tomllib.loads(text))


def add_credentials(host: Host, desc) -> None:
    for name in desc.all_credentials:
        host.credentials_present.add(f"{desc.credentials_dir}/{name}")


class FakeHost(Host):
    """A Host whose files live under a temporary root and whose probes are scripted."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.release = {"ID": "debian", "VERSION_ID": "13"}
        self.python = (3, 12, 0)
        self.systemd = 257
        self.commands = {"python3", "ffmpeg", "ffprobe", "openssl"}
        self.mount_uuid = FS_UUID
        self.free = 500 * 2**30
        self.binds: dict[tuple[str, int], str] = {}
        self.users: set[str] = set()
        self.groups: set[str] = set()
        self.units: dict[str, dict[str, str]] = {}
        self.clock: bool | None = True
        self.owners: dict[str, tuple[str, str]] = {}
        self.uid = 1000
        self.installed_packages: set[str] = set()
        self.credentials_present: set[str] = set()
        self.missing_credentials: set[str] = set()
        self.credentials_hidden = False     # True: a user who may not look into the credentials directory
        self.pci: set[str] = set()
        self.ids = iter(f"00000000-0000-4000-8000-{n:012d}" for n in range(1, 100))

    def os_release(self):
        return dict(self.release)

    def python_version(self):
        return self.python

    def systemd_version(self):
        return self.systemd

    def package_installed(self, name, fam):
        return name in self.installed_packages

    def is_file(self, path):
        if path.startswith("/etc/picket/credentials/"):
            return path not in self.missing_credentials and (path in self.credentials_present or super().is_file(path))
        return path in self.credentials_present or super().is_file(path)

    def file_seen(self, path):
        return None if self.credentials_hidden else self.is_file(path)

    def pci_ids(self):
        return set(self.pci)

    def which(self, command):
        return f"/usr/bin/{command}" if command in self.commands else None

    def findmnt_uuid(self, path):
        return self.mount_uuid

    def free_bytes(self, path):
        return self.free

    def bind_state(self, address, port):
        return self.binds.get((address, port), "free")

    def user_exists(self, name):
        return name in self.users

    def group_exists(self, name):
        return name in self.groups

    def clock_synchronized(self):
        return self.clock

    def unit_state(self, unit):
        return dict(self.units.get(unit, {"active": "inactive", "enabled": "disabled"}))

    def owner_group(self, path):
        if not os.path.lexists(self.real(path)):
            return None
        return self.owners.get(path, ("root", "root"))

    def euid(self):
        return self.uid

    def new_uuid(self):
        return next(self.ids)

    def snapshot(self) -> dict[str, tuple]:
        """Every path under the root with its mode and, for files, content: to prove nothing changed."""
        seen = {}
        for current, dirs, files in os.walk(self.root):
            for name in dirs + files:
                path = Path(current) / name
                info = os.lstat(path)
                content = path.read_bytes() if path.is_file() and not path.is_symlink() else None
                seen[str(path.relative_to(self.root))] = (info.st_mode, content)
        return seen


FAKE_RESTREAMER = b"restreamer-binary-for-tests\n"
FAKE_RESTREAMER_SHA = hashlib.sha256(FAKE_RESTREAMER).hexdigest()


def fake_restreamer_entry() -> restreamer_module.Restreamer:
    return restreamer_module.Restreamer("0.0.0-test", "linux/amd64", "restreamer-test", "https://example.invalid/restreamer-test",
                                        FAKE_RESTREAMER_SHA)


def fake_download(url, dest) -> None:
    """Stands in for the network: nothing is ever downloaded in tests."""
    Path(dest).write_bytes(FAKE_RESTREAMER)


class Sandbox:
    """A temporary fake root with a media directory, a release source and a scripted Host."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "root"
        for path in ("etc", "opt", "var/lib", "srv/picket-media", f"{SOURCE.lstrip('/')}/src/picket_storage"):
            (self.root / path).mkdir(parents=True)
        (self.root / SOURCE.lstrip("/") / "src/picket_storage/__init__.py").write_text("VERSION = 1\n")
        (self.root / SOURCE.lstrip("/") / "src/picket_storage/service.py").write_text("def main(): pass\n")
        (self.root / "etc/os-release").write_text('ID=debian\nVERSION_ID="13"\n')
        self.state = Path(self.tmp.name) / "state"
        self.host = FakeHost(self.root)
        self.desc = make_descriptor()
        add_credentials(self.host, self.desc)
        self.helper_module = load_helper_module()
        self.calls: list[list[str]] = []
        self.patches = [mock.patch.object(restreamer_module, "load", lambda machine=None, **kw: fake_restreamer_entry()),
                        mock.patch.object(extra_sources, "download", fake_download)]
        for patch in self.patches:
            patch.start()
        self.helper = self.helper_module.Helper(
            root=self.root, trusted_uids={os.getuid()}, chown=self._chown, run=self._run, ismount=lambda p: True,
            restreamers={FAKE_RESTREAMER_SHA})
        self.steps_run: list[str] = []
        self.installed: list[list[str]] = []

    def close(self) -> None:
        for patch in self.patches:
            patch.stop()
        self.tmp.cleanup()

    def _chown(self, path: Path, owner: str, group: str) -> None:
        try:
            logical = "/" + str(Path(path).relative_to(self.root))
        except ValueError:
            return
        self.host.owners[logical] = (owner, group)

    def _run(self, argv: list[str]) -> None:
        self.calls.append(argv)
        if argv[0] == "systemd-sysusers":
            line = Path(argv[1]).read_text().split()
            (self.host.groups if line[0] == "g" else self.host.users).add(line[1])
        elif argv[0] == "systemctl" and argv[1] in ("enable", "start"):
            state = self.host.units.setdefault(argv[2], {"active": "inactive", "enabled": "disabled"})
            state["enabled" if argv[1] == "enable" else "active"] = "enabled" if argv[1] == "enable" else "active"
        elif argv[0] in ("apt-get", "pacman"):
            self.host.commands |= {"python3", "ffmpeg", "ffprobe", "openssl"}
            self.installed.append(argv)

    def runner(self) -> HelperRunner:
        def execute(command, capture_output=True, text=True):
            self.steps_run.append(command[1])
            try:
                self.helper.dispatch(command[1:])
            except self.helper_module.Refused as exc:
                return subprocess.CompletedProcess(command, 2, "", f"refused: {exc}")
            except self.helper_module.Failed as exc:
                return subprocess.CompletedProcess(command, 1, "", f"failed: {exc}")
            return subprocess.CompletedProcess(command, 0, "", "")

        return HelperRunner("picket-root-helper", self.state / "staging", euid=0, runner=execute)


class FakeComponent(RootRunner):
    """A root runner that applies the effects of each verb to a FakeHost's temporary tree.

    The component is a data file plus a layout number. `fail` maps "verb" or "verb:first-arg" to the
    occurrence numbers (1-based) that raise RunnerError. `silent_start` lists start occurrences that
    leave the unit active but write no status.json, so the health check fails.
    """

    def __init__(self, host, desc, fail=None, silent_start=()) -> None:
        self.host, self.desc = host, desc
        self.fail = fail or {}
        self.silent_start = set(silent_start)
        self.log: list[str] = []
        self.counts: dict[str, int] = {}
        self.restored: list[str] = []
        self.restore_warnings: list[str] = []

    @staticmethod
    def key(step) -> str:
        first = step.args[0] if step.args and step.verb in ("run-component", "systemctl") else None
        return f"{step.verb}:{first}" if first else step.verb

    def real(self, path):
        return self.host.real(path)

    def run(self, step) -> str:
        key = self.key(step)
        self.log.append(key)
        self.counts[key] = self.counts.get(key, 0) + 1
        if self.counts[key] in self.fail.get(key, ()) or self.counts[key] in self.fail.get(step.verb, ()):
            raise RunnerError(f"{step.verb} failed (1): injected at {key} #{self.counts[key]}")
        return getattr(self, "do_" + step.verb.replace("-", "_"))(*step.args)

    def do_read_state_file(self, path):
        real = self.real(path)
        if not real.is_file():
            return json.dumps({"mtime": None, "text": None})
        return json.dumps({"mtime": real.stat().st_mtime, "text": real.read_text()})

    def do_make_dir(self, path, owner, group, mode):
        self.real(path).mkdir(parents=True, exist_ok=True)
        return ""

    def do_systemctl(self, action, unit=""):
        state = self.host.units.setdefault(unit, {"active": "inactive", "enabled": "enabled"})
        if action == "stop":
            state["active"] = "inactive"
        elif action == "start":
            state["active"] = "active"
            if self.counts["systemctl:start"] not in self.silent_start:
                (self.real(self.desc.state_dir) / "status.json").write_text('{"recorder": "running"}')
        return ""

    def do_install_tree(self, src, dest):
        import shutil
        target = self.real(dest)
        if not target.exists():
            shutil.copytree(self.real(src), target)
            (target / ".tree-sha256").write_text(tree_digest(target) + "\n")
        return ""

    def do_install_file(self, dest, src, owner, group, mode, *flags):
        target = self.real(dest)
        if "--create-only" in flags and target.exists():
            return "kept existing file"
        target.write_text(self.real(src).read_text())
        return "written"

    def do_make_venv(self, release, user):
        venv = self.real(release) / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
        return "created"

    def do_set_symlink(self, link, target):
        path = self.real(link)
        if path.is_symlink():
            path.unlink()
        path.symlink_to(target)
        return ""

    def data_file(self):
        return self.real(self.desc.state_dir) / "data.txt"

    def do_run_component(self, action, *args):
        state = self.real(self.desc.state_dir)
        if action == "backup":
            archive = self.real(args[4])
            archive.write_text(json.dumps({"data": self.data_file().read_text(), "format": (state / "FORMAT").read_text() if (state / "FORMAT").exists() else None,
                                           "release": args[0]}))
            return json.dumps({"archive": args[4], "files": 2, "backup_id": "b1"})
        if action == "verify":
            if not self.real(args[1]).is_file():
                raise RunnerError("run-component failed (2): refused: archive missing")
            return json.dumps({"ok": True, "files": 2, "instance_id": INSTANCE})
        if action == "restore":
            body = json.loads(self.real(args[1]).read_text())
            self.data_file().write_text(body["data"])
            if body["format"] is not None:
                (state / "FORMAT").write_text(body["format"])
            self.restored.append(args[1])
            return json.dumps({"instance_id": INSTANCE, "warnings": self.restore_warnings, "media": {"state": "intact"}, "reindex": "needed", "restored": {"databases": 1}})
        if action == "migrate":
            self.data_file().write_text(self.data_file().read_text() + "+migrated")
            (state / "FORMAT").write_text("2\n")
            return ""
        raise AssertionError(action)

    def lifecycle_setup(self, layout_release: int | None = 2, migrate: bool = True, prev="0.0.9", active=True):
        """An installed previous release, state at layout 1, and a release source at the descriptor's version."""
        root = self.host.root
        old = root / f"opt/picket/storage/{prev}/picket_storage"
        old.mkdir(parents=True)
        (old / "__init__.py").write_text("OLD = 1\n")
        (old.parent / ".tree-sha256").write_text("old\n")
        (root / "opt/picket/storage/current").symlink_to(f"/opt/picket/storage/{prev}")
        src = root / SOURCE.lstrip("/") / "src/picket_storage"
        if layout_release is not None:
            (src / "LAYOUT").write_text(f"{layout_release}\n")
        if migrate:
            (src / "migrate.py").write_text("def main(): pass\n")
        state = root / "var/lib/picket/storage"
        state.mkdir(parents=True)
        (state / "data.txt").write_text("data-v1")
        (state / "FORMAT").write_text("1\n")
        (root / "etc/picket").mkdir(parents=True, exist_ok=True)
        (root / "etc/picket/storage.toml").write_text("schema = 1\n")
        (root / "etc/systemd/system").mkdir(parents=True, exist_ok=True)
        (root / "etc/systemd/system/picket-storage.service").write_text("[Service]\n")
        self.host.units["picket-storage.service"] = {"active": "active" if active else "inactive", "enabled": "enabled"}
        (root / "var/lib/picket/deploy/backups").mkdir(parents=True)
