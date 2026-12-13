"""What the deploy tool knows about the storage component's own commands, layout and health.

The component supplies, inside its release tree (the package is picket_<role>):
  picket_storage/LAYOUT   one integer, the data layout version the release reads and writes
  picket_storage/migrate  optional module: `python3 -m picket_storage.migrate --config F --state-dir D`,
                             forward only and idempotent (ADR-0012)
  picket_<role>/backup    `create`, `verify` and `restore`; every role (hub and vision restore no clips)
The state directory holds FORMAT (layout version) and the media root its marker; both are
written by the component or by `apply`.
"""

from __future__ import annotations

import json
import tomllib

from .descriptor import Descriptor
from .host import Host, HostAccessError
from .runner import Step

HEALTH_FRESH_SECONDS = 2
# Roles whose service writes status.json into its state directory. Hub writes none, so its health
# is the unit staying active across two polls.
STATUS_ROLES = ("storage", "vision")


def package(role: str) -> str:
    """The importable package of a role's release: picket_storage, picket_vision, picket_hub."""
    return f"picket_{role}"


def _version(text: str | None) -> int | None:
    """An integer layout version from a bare number or a TOML or JSON document with `version`."""
    if text is None:
        return None
    text = text.strip()
    if text.isdigit():
        return int(text)
    for load in (tomllib.loads, json.loads):
        try:
            value = load(text).get("version")
        except (ValueError, AttributeError):
            continue
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def release_layout(host: Host, release_root: str, role: str = "storage") -> int | None:
    """release_root is the directory that contains the role's package."""
    return _version(host.read_text(f"{release_root}/{package(role)}/LAYOUT"))


def state_file(host: Host, path: str, reader=None) -> tuple[float | None, str | None]:
    """Modification time and text of a state file. The service user owns these files. When the
    operator cannot read one, `reader` asks the root helper (read-state-file) for the same two values."""
    try:
        return host.mtime(path), host.read_text(path)
    except HostAccessError:
        if reader is None:
            raise
        info = reader(path)
        return info.get("mtime"), info.get("text")


def state_layout(host: Host, desc: Descriptor, reader=None) -> int | None:
    _, text = state_file(host, f"{desc.state_dir}/FORMAT", reader)
    return _version(text)


def media_layout(host: Host, desc: Descriptor) -> int | None:
    if desc.role != "storage":
        return None
    text = host.read_text(desc.marker_path)
    if text is None:
        return None
    try:
        value = tomllib.loads(text).get("version")
    except tomllib.TOMLDecodeError:
        return None
    return value if isinstance(value, int) else None


def has_migrate(host: Host, release_root: str, role: str = "storage") -> bool:
    base = f"{release_root}/{package(role)}"
    return host.exists(f"{base}/migrate.py") or host.is_dir(f"{base}/migrate")


def version_of(path: str | None) -> str | None:
    return path.rstrip("/").rsplit("/", 1)[-1] if path else None


# Steps. Each is a verb of the root helper; nothing here runs a command itself.

def backup_step(desc: Descriptor, release_dir: str, output: str, media: tuple[str, str, str] | None = None) -> Step:
    """media is (camera, start, end) in UTC with a zone: that range of continuous media is included."""
    return Step("back up configuration and state", "run-component",
                ("backup", release_dir, desc.config_path, desc.dropin_dir, desc.state_dir, output, desc.credentials_dir,
                 desc.service_user) + (tuple(media) if media else ()))


def verify_step(desc: Descriptor, release_dir: str, archive: str) -> Step:
    return Step("verify the backup", "run-component", ("verify", release_dir, archive, desc.service_user))


def restore_step(desc: Descriptor, release_dir: str, archive: str, replace: bool = False) -> Step:
    # No media root here. Storage refuses the live root its archive names, so the helper gives
    # storage an empty scratch media root in its private stage. Pre-upgrade archives hold no clips.
    args = ("restore", release_dir, archive, desc.state_dir, desc.etc_dir, desc.credentials_dir,
            desc.service_user) + (("--replace",) if replace else ())
    return Step("restore the backup", "run-component", args)


def lock_source(desc: Descriptor) -> str:
    """The role's requirements.lock in the release bundle, next to src/."""
    return f"{desc.release_source}/requirements.lock"


def venv_steps(desc: Descriptor, release_dir: str) -> list[Step]:
    """python = "venv": the lock file goes into the release directory, then the venv is built from it.
    Both run after the release tree is installed and before the release is switched to."""
    return [Step("install requirements lock", "install-file",
                 (f"{release_dir}/requirements.lock", lock_source(desc), "root", "root", "0644", "--create-only")),
            Step("create the release venv", "make-venv", (release_dir, desc.service_user))]


def migrate_step(desc: Descriptor, release_dir: str) -> Step:
    return Step("run the component migration", "run-component",
                ("migrate", release_dir, desc.config_path, desc.state_dir, desc.service_user))


def backup_dir_steps(desc: Descriptor, host: Host) -> list[Step]:
    """Create the deploy and backup directories when missing (root, 0700)."""
    steps = []
    parent = desc.backup_dir.rsplit("/", 1)[0]
    for path in (parent, desc.backup_dir):
        if path != "/var/lib/picket" and not host.is_dir(path):
            steps.append(Step(f"create {path}", "make-dir", (path, "root", "root", "0700")))
    return steps


def health(host: Host, desc: Descriptor, started_after: float, timeout: float = 30, interval: float = 2,
           now=None, reader=None) -> tuple[bool, str]:
    """Healthy means: the unit is active and status.json is valid JSON written after the start.
    For a role without status.json, healthy means the unit is active on two polls one interval apart."""
    import time
    clock = now or time.time
    deadline = clock() + timeout
    detail = "unit is not active"
    if desc.role not in STATUS_ROLES:
        seen = 0
        while True:
            if host.unit_state(desc.unit_name)["active"] == "active":
                seen += 1
                if seen == 2:
                    return True, "unit active on two checks"
                host.sleep(interval)
                continue
            seen = 0
            if clock() >= deadline:
                return False, "unit is not active"
            host.sleep(interval)
    while True:
        if host.unit_state(desc.unit_name)["active"] == "active":
            unreadable = False
            try:
                written, text = state_file(host, f"{desc.state_dir}/status.json", reader)
            except HostAccessError:
                written, text, unreadable = None, None, True
            if unreadable:
                detail = "unit is active but status.json is not readable by this user"
            elif written is None or text is None:
                detail = "unit is active but status.json is missing"
            elif written < started_after - HEALTH_FRESH_SECONDS:
                detail = "unit is active but status.json is older than the start"
            else:
                try:
                    if isinstance(json.loads(text), dict):
                        return True, "unit active, status.json fresh"
                    detail = "status.json is not an object"
                except json.JSONDecodeError:
                    detail = "status.json is not valid JSON"
        else:
            detail = "unit is not active"
        if clock() >= deadline:
            return False, detail
        host.sleep(interval)
