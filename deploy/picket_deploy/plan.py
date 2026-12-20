"""Compares the descriptor with the host and lists the steps that would converge it.

Building a plan only reads. `apply` runs the same plan, so what `plan` prints is what
`apply` does.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import component, packages, preflight
from . import restreamer as restreamer_module
from .descriptor import Descriptor
from .host import Host
from .runner import Stage, Step
from .unit import render_marker, render_role_config, render_tmpfiles, render_unit

HELPER_CONFIG = "root-helper.toml"
PLACEHOLDER_ID = "<generated at apply>"
RESTREAMER_ROLES = ("storage", "vision")  # roles whose service runs the restreamer
WATCHDOG_DROPIN = "/etc/systemd/system.conf.d/50-picket-storage-watchdog.conf"


@dataclass(frozen=True)
class Item:
    state: str  # change, keep, blocked
    description: str
    steps: tuple[Step, ...] = ()
    prepare: Callable[[], object] | None = None  # runs as the deploying user before the steps (a download)


def choose_instance_id(desc: Descriptor, host: Host) -> str | None:
    """Descriptor value, else the media marker's, else the existing configuration's."""
    if desc.instance_id:
        return desc.instance_id
    if desc.role == "storage":
        marker, _ = preflight.read_marker(host, desc.marker_path)
        if marker and isinstance(marker.get("instance_id"), str):
            return marker["instance_id"]
    text = host.read_text(desc.config_path)
    if text:
        try:
            value = tomllib.loads(text).get("instance_id")
        except tomllib.TOMLDecodeError:
            value = None
        if isinstance(value, str):
            return value
    return None


def _dir_item(host: Host, path: str, owner: str, group: str, mode: int, label: str) -> Item:
    mode_text = f"{mode:04o}"
    if not host.is_dir(path):
        return Item("change", f"create {label} {path} ({owner}:{group} {mode_text})",
                    (Step(f"create {path}", "make-dir", (path, owner, group, mode_text)),))
    if host.owner_group(path) != (owner, group) or host.mode(path) != mode:
        return Item("change", f"set owner and mode of {label} {path} ({owner}:{group} {mode_text})",
                    (Step(f"set owner and mode of {path}", "set-owner-mode", (path, owner, group, mode_text)),))
    return Item("keep", f"{label} {path} ({owner}:{group} {mode_text})")


def _restreamer_item(desc: Descriptor, host: Host, entry, download_dir, fetch) -> Item:
    path = restreamer_module.install_path(desc.opt_dir)
    if isinstance(entry, restreamer_module.RestreamerError):
        return Item("blocked", f"restreamer {path}: {entry}")
    label = f"restreamer {entry.version} ({entry.platform}) at {path}"
    if host.sha256(path) == entry.sha256:
        return Item("keep", label)
    source = f"{download_dir}/{entry.asset}" if download_dir else f"<downloads>/{entry.asset}"
    prepare = None
    if download_dir:
        def prepare() -> None:
            restreamer_module.fetch(entry, Path(download_dir), fetch)
    return Item("change", f"install {label} (download verified against the manifest SHA-256)",
                (Step("install restreamer", "install-restreamer", (path, source, entry.sha256)),), prepare)


def build(desc: Descriptor, host: Host, instance_id: str | None, start: bool = False, *,
          restreamer=None, download_dir: str | None = None, fetch=None) -> list[Item]:
    """instance_id None means a new one is generated at apply; the plan shows a placeholder.

    restreamer: the pinned entry (or a RestreamerError); loaded from the manifest when None.
    download_dir: where the verified download is staged; None in a read-only plan."""
    if restreamer is None:
        try:
            restreamer = restreamer_module.load(host.machine())
        except restreamer_module.RestreamerError as exc:
            restreamer = exc
    iid = instance_id or PLACEHOLDER_ID
    user = desc.service_user
    items: list[Item] = []

    gaps = preflight.missing_commands(host)
    fam = packages.family(host.os_release())
    pkgs = packages.missing_packages(fam, gaps)
    if pkgs:
        items.append(Item("change", f"install essential packages: {', '.join(pkgs)}",
                          (Step("install packages", "install-packages", tuple(pkgs)),)))
    venv_built = host.exists(f"{desc.install_dir}/venv/pyvenv.cfg")
    if desc.uses_venv and not venv_built and fam == "debian" and not host.package_installed("python3-venv", fam):
        items.append(Item("change", "install python3-venv (the release venv needs ensurepip)",
                          (Step("install packages", "install-packages", ("python3-venv",)),)))

    if desc.read_group:  # storage only: the group that may read media
        if host.group_exists(desc.read_group):
            items.append(Item("keep", f"group {desc.read_group}"))
        else:
            items.append(Item("change", f"create group {desc.read_group} (sysusers.d entry)",
                              (Step(f"create group {desc.read_group}", "create-group", (desc.read_group,)),)))
    if host.user_exists(user):
        items.append(Item("keep", f"system user {user}"))
    else:
        items.append(Item("change", f"create system user {user} (sysusers.d entry)",
                          (Step(f"create user {user}", "create-user", (user,)),)))

    dirs = [
        (desc.etc_dir, "root", 0o755, "configuration directory"),
        (desc.credentials_dir, "root", 0o700, "credentials directory"),
        (desc.opt_dir, "root", 0o755, "install root"),
        (desc.install_root, "root", 0o755, "install directory"),
        (f"{desc.opt_dir}/bin", "root", 0o755, "binary directory"),
    ]
    if desc.role != "hub":  # drop-ins are read by storage and vision only
        dirs.insert(1, (desc.dropin_dir, "root", 0o755, "drop-in directory"))
    for path, owner, mode, label in dirs:
        items.append(_dir_item(host, path, owner, "root", mode, label))
    if desc.role in RESTREAMER_ROLES:
        items.append(_restreamer_item(desc, host, restreamer, download_dir, fetch))

    if desc.role == "storage":  # before the unit: its ReadWritePaths names the media root
        items.append(_media_registration(desc, host))
        items.append(_watchdog_item(desc, host))

    tmpfiles_name = f"picket-{desc.role}"
    tmpfiles = render_tmpfiles(desc)
    if host.read_text(f"/etc/tmpfiles.d/{tmpfiles_name}.conf") == tmpfiles:
        items.append(Item("keep", "tmpfiles.d entry for the state directory"))
    else:
        items.append(Item("change", f"write tmpfiles.d entry for {desc.state_dir}",
                          (Step("write tmpfiles entry", "write-tmpfiles", (tmpfiles_name, Stage("tmpfiles", tmpfiles))),)))

    if host.exists(f"{desc.install_dir}/.tree-sha256"):
        items.append(Item("keep", f"release {desc.release_version} installed in {desc.install_dir}"))
    else:
        items.append(Item("change", f"install release {desc.release_version} into {desc.install_dir}",
                          (Step("install release tree", "install-tree",
                                (f"{desc.release_source}/src", desc.install_dir)),)))
    if desc.uses_venv:
        items.extend(_venv_items(desc, host))
    if host.readlink(desc.current_link) == desc.install_dir:
        items.append(Item("keep", f"{desc.current_link} -> {desc.install_dir}"))
    else:
        items.append(Item("change", f"point {desc.current_link} at {desc.install_dir}",
                          (Step("switch current", "set-symlink", (desc.current_link, desc.install_dir)),)))

    if host.exists(desc.config_path):
        items.append(Item("keep", f"{desc.config_path} exists, left untouched"))
    else:
        items.append(Item("change", f"write configuration skeleton {desc.config_path} (only because it is missing)",
                          (Step("write configuration skeleton", "install-file",
                                (desc.config_path, Stage(f"{desc.role}.toml", render_role_config(desc, iid)),
                                 "root", "root", "0644", "--create-only")),)))

    unit = render_unit(desc)
    unit_path = f"/etc/systemd/system/{desc.unit_name}"
    unit_changed = host.read_text(unit_path) != unit
    if unit_changed:
        items.append(Item("change", f"write unit {unit_path}",
                          (Step("write unit", "write-unit", (desc.unit_name, Stage("unit", unit))),
                           Step("reload systemd", "systemctl", ("daemon-reload",)))))
    else:
        items.append(Item("keep", f"unit {unit_path}"))

    if desc.role == "storage":
        items.extend(_media_items(desc, host, iid, user))

    state = host.unit_state(desc.unit_name) if host.exists(unit_path) else {"active": "inactive", "enabled": "disabled"}
    if state["enabled"] == "enabled" and not unit_changed:
        items.append(Item("keep", f"{desc.unit_name} enabled"))
    else:
        items.append(Item("change", f"enable {desc.unit_name}",
                          (Step("enable unit", "systemctl", ("enable", desc.unit_name)),)))
    if start and state["active"] != "active":
        items.append(Item("change", f"start {desc.unit_name}", (Step("start unit", "systemctl", ("start", desc.unit_name)),)))
    elif state["active"] == "active":
        items.append(Item("keep", f"{desc.unit_name} active"))
    else:
        items.append(Item("keep", f"{desc.unit_name} not started (pass --start once TLS material and credentials exist)"))
    return items


def _watchdog_item(desc: Descriptor, host: Host) -> Item:
    """Manage the host watchdog only through this named system manager drop-in."""
    enabled = desc.settings.get("runtime_watchdog", False)
    exists = host.exists("/dev/watchdog0")
    if enabled and not exists:
        return Item("blocked", "runtime watchdog requested but /dev/watchdog0 is absent")
    current = host.read_text(WATCHDOG_DROPIN)
    if not enabled and current is None:
        return Item("keep", "runtime watchdog disabled (no Picket systemd drop-in)")
    desired = "[Manager]\nRuntimeWatchdogSec=30s\n" if enabled else "[Manager]\n# Runtime watchdog disabled by Picket\n"
    if current == desired:
        return Item("keep", f"runtime watchdog {'enabled at 30 seconds' if enabled else 'disabled'}")
    steps: list[Step] = []
    if not host.is_dir("/etc/systemd/system.conf.d"):
        steps.append(Step("create system manager drop-in directory", "make-dir",
                          ("/etc/systemd/system.conf.d", "root", "root", "0755")))
    steps.extend((Step("write runtime watchdog setting", "install-file",
                       (WATCHDOG_DROPIN, Stage("storage-watchdog.conf", desired), "root", "root", "0644")),
                  Step("re-exec systemd to apply manager setting", "systemctl", ("daemon-reexec",))))
    return Item("change", f"{'enable' if enabled else 'disable'} 30-second runtime watchdog", tuple(steps))


def _venv_items(desc: Descriptor, host: Host) -> list[Item]:
    """python = "venv": the lock file and the venv of the release directory. Both come after the
    release tree and before the switch and the unit, so a failed build leaves the unit as it was."""
    release = desc.install_dir
    if host.exists(f"{release}/venv/pyvenv.cfg"):
        return [Item("keep", f"virtual environment {release}/venv")]
    if not host.exists(component.lock_source(desc)) and not host.exists(f"{release}/requirements.lock"):
        return [Item("blocked", f"no requirements.lock in {desc.release_source}; python = \"venv\" needs the role's lock")]
    steps = component.venv_steps(desc, release)
    items = []
    if host.exists(f"{release}/requirements.lock"):
        items.append(Item("keep", f"requirements.lock in {release}"))
    else:
        items.append(Item("change", f"install requirements.lock into {release}", (steps[0],)))
    items.append(Item("change", f"create virtual environment {release}/venv (hashed wheels from the lock)", (steps[1],)))
    return items


def _media_registration(desc: Descriptor, host: Host) -> Item:
    """Storage only: the root helper must know the media root before any unit names it."""
    text = host.read_text(f"{desc.etc_dir}/{HELPER_CONFIG}")
    registered = False
    if text:
        try:
            registered = desc.media_root in tomllib.loads(text).get("media_roots", [])
        except tomllib.TOMLDecodeError:
            registered = False
    if registered:
        return Item("keep", f"media root {desc.media_root} registered with the root helper")
    return Item("change", f"register media root {desc.media_root} with the root helper",
                (Step("register media root", "register-media-root", (desc.media_root,)),))


def _media_items(desc: Descriptor, host: Host, iid: str, user: str) -> list[Item]:
    """Storage only: the media root's mode and owner, and its marker."""
    items: list[Item] = []
    group = desc.read_group or user
    mode = 0o2750 if desc.read_group else 0o750
    items.append(_dir_item(host, desc.media_root, user, group, mode, "media root"))

    marker, reason = preflight.read_marker(host, desc.marker_path)
    if marker is not None:
        items.append(Item("keep", f"media marker {desc.marker_path} exists, left untouched"))
    elif reason in ("unreadable", "permission") or preflight.root_entries(host, desc.media_root) != []:
        # Unlistable (None) and non-empty roots both block: an unknown root is never initialized.
        items.append(Item("blocked", f"media marker {desc.marker_path}: root is not empty, not listable, "
                                     "or the marker is unreadable or not readable by this user"))
    else:
        items.append(Item("change", f"initialize media marker {desc.marker_path} (empty root, first apply)",
                          (Step("write media marker", "install-file",
                                (desc.marker_path, Stage("marker", render_marker(iid, desc.release_version)),
                                 user, group, "0640", "--create-only")),)))
    return items


def pending(items: list[Item]) -> list[Item]:
    return [i for i in items if i.state == "change"]


def render(desc: Descriptor, items: list[Item]) -> str:
    lines = [f"[{i.state:6}] {i.description}" for i in items]
    lines.append("")
    lines.append(f"note: allow tcp/{desc.port} on {', '.join(desc.bind)} from the intended clients; "
                 "firewall rules are not changed by this tool")
    changes = len(pending(items))
    lines.append(f"{changes} change(s) pending" if changes else "nothing to change")
    return "\n".join(lines)
