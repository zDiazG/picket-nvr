"""Read-only host checks. Each returns ok, warn or error with a one-line reason."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass

from . import packages
from . import component
from .descriptor import Descriptor
from .host import Host, HostAccessError

MIN_PYTHON = (3, 11)
MIN_SYSTEMD = 252
SUPPORTED = {"debian": {"12", "13"}, "ubuntu": {"24.04"}}
MARKER_LAYOUT = 1
EMPTY_ROOT_IGNORED = {"lost+found"}


@dataclass(frozen=True)
class Check:
    name: str
    level: str  # ok, warn, error
    message: str


def read_marker(host: Host, path: str) -> tuple[dict | None, str | None]:
    """The parsed media marker, or (None, reason) when absent, unreadable or not readable by this user."""
    try:
        text = host.read_text(path)
    except HostAccessError:
        return None, "permission"
    if text is None:
        return None, "absent"
    try:
        return tomllib.loads(text), None
    except tomllib.TOMLDecodeError:
        return None, "unreadable"


def root_entries(host: Host, root: str) -> list[str] | None:
    """Entries in the media root that are not Picket's own, or None when this user cannot list it."""
    try:
        return [n for n in host.listdir(root) if n not in EMPTY_ROOT_IGNORED]
    except HostAccessError:
        return None


def missing_commands(host: Host) -> list[str]:
    return [c for c in packages.ESSENTIAL_COMMANDS if not host.which(c)]


def run(desc: Descriptor, host: Host, install_missing: bool = False) -> list[Check]:
    """install_missing: apply may install essential packages, so a gap is a warning, not an error."""
    checks: list[Check] = []

    def add(name: str, level: str, message: str) -> None:
        checks.append(Check(name, level, message))

    release = host.os_release()
    ident, version = release.get("ID", "unknown"), release.get("VERSION_ID", "")
    fam = packages.family(release)
    if ident in SUPPORTED and version in SUPPORTED[ident]:
        add("distribution", "ok", f"{ident} {version}")
    elif ident in SUPPORTED:
        add("distribution", "warn", f"{ident} {version} is not a validated release")
    elif fam == "arch":
        add("distribution", "ok", f"{ident} (rolling)")
    else:
        add("distribution", "warn", f"{ident} {version} is not a validated distribution")

    py = host.python_version()
    if py >= MIN_PYTHON:
        add("python", "ok", f"{py[0]}.{py[1]}.{py[2]}")
    else:
        add("python", "error", f"{py[0]}.{py[1]} is older than {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")

    systemd = host.systemd_version()
    if systemd is None:
        add("systemd", "error", "version not readable")
    elif systemd >= MIN_SYSTEMD:
        add("systemd", "ok", f"{systemd}")
    else:
        add("systemd", "error", f"{systemd} is older than {MIN_SYSTEMD}, needed for service credentials")

    gaps = missing_commands(host)
    for command in packages.ESSENTIAL_COMMANDS:
        if command not in gaps:
            add(f"command {command}", "ok", "found")
            continue
        pkgs = ", ".join(packages.missing_packages(fam, [command])) or "unknown package"
        if install_missing:
            add(f"command {command}", "warn", f"missing, apply installs package {pkgs}")
        else:
            add(f"command {command}", "error",
                f"missing, install package {pkgs} or pass --install-missing (manage_packages is false)")

    for address in desc.bind:
        state = host.bind_state(address, desc.port)
        unit_active = host.unit_state(desc.unit_name)["active"] == "active"
        if state == "free":
            add(f"port {address}:{desc.port}", "ok", "free")
        elif state == "in-use" and unit_active:
            add(f"port {address}:{desc.port}", "ok", f"held by {desc.unit_name}")
        elif state == "in-use":
            add(f"port {address}:{desc.port}", "error", "in use by another program")
        else:
            add(f"port {address}:{desc.port}", "error", "address is not assigned to this host")

    if desc.role == "storage":
        _media(desc, host, add)

    if desc.read_group is not None:
        add("group", "ok", "present" if host.group_exists(desc.read_group) else "will be created")
    add("service user", "ok", "present, reused" if host.user_exists(desc.service_user) else "will be created")

    if desc.uses_venv:
        found = host.exists(component.lock_source(desc)) or host.exists(f"{desc.install_dir}/requirements.lock")
        add("requirements lock", "ok" if found else "error",
            "found" if found else f"no requirements.lock in {desc.release_source}")
        built = host.exists(f"{desc.install_dir}/venv/pyvenv.cfg")
        if not built and fam == "debian" and not host.package_installed("python3-venv", fam):
            if install_missing:
                add("python3-venv", "warn", "missing, apply installs it")
            else:
                add("python3-venv", "error", "missing, install python3-venv or pass --install-missing (manage_packages is false)")

    package = component.package(desc.role)
    source = f"{desc.release_source}/src/{package}"
    if not host.is_dir(source):
        add("release source", "error", f"src/{package} not found under {desc.role}.release_source")
    else:
        try:
            digest = host.tree_digest(f"{desc.release_source}/src")
        except ValueError as exc:
            add("release source", "error", str(exc))
        else:
            installed = host.read_text(f"{desc.install_dir}/.tree-sha256")
            if installed is None:
                add("release source", "ok", f"version {desc.release_version} not installed yet")
            elif installed.strip() == digest:
                add("release source", "ok", f"version {desc.release_version} installed, content matches")
            else:
                add("release source", "error",
                    f"version {desc.release_version} is installed with other content, bump {desc.role}.release_version")

    clock = host.clock_synchronized()
    if clock is None:
        add("clock", "warn", "synchronization state not readable")
    elif clock:
        add("clock", "ok", "synchronized")
    else:
        add("clock", "warn", "not synchronized")
    return checks


def _media(desc: Descriptor, host: Host, add) -> None:
    root = desc.media_root
    if not host.is_dir(root):
        add("media root", "error", "directory does not exist")
        return
    uuid = host.findmnt_uuid(root)
    if not uuid:
        add("media filesystem", "error", "UUID of the mounted filesystem not readable")
    elif uuid != desc.filesystem_uuid:
        add("media filesystem", "error", "UUID differs from host.filesystem_uuid, wrong or missing mount")
    else:
        add("media filesystem", "ok", "UUID matches")
    try:
        free = host.free_bytes(root)
    except OSError:
        add("free space", "error", "not readable")
    else:
        gib = free / 2**30
        if free < desc.reserve_bytes:
            add("free space", "error", f"{gib:.1f} GiB free, below the reserve")
        elif free < 2 * desc.reserve_bytes:
            add("free space", "warn", f"{gib:.1f} GiB free, under twice the reserve")
        else:
            add("free space", "ok", f"{gib:.1f} GiB free")

    marker, reason = read_marker(host, desc.marker_path)
    if marker is not None:
        if marker.get("component") != "storage":
            add("media marker", "error", "marker names another component")
        elif not isinstance(marker.get("version"), int) or marker["version"] > MARKER_LAYOUT:
            add("media marker", "error", "layout is newer than this tool, install a newer release")
        elif marker["version"] < MARKER_LAYOUT:
            add("media marker", "error", "older layout, run upgrade")
        elif desc.instance_id and marker.get("instance_id") != desc.instance_id:
            add("media marker", "error", "belongs to another instance, adoption is not implemented")
        else:
            add("media marker", "ok", "present, instance matches")
    elif reason == "unreadable":
        add("media marker", "error", "present but unreadable")
    elif reason == "permission":
        add("media marker", "error", "not readable by this user, so the marker cannot be checked: "
            "give this user read access to the media root (group picket-read) and run again")
    else:
        foreign = root_entries(host, root)
        if foreign is None:
            add("media marker", "error", "absent or present, but the media root cannot be listed by this user")
        elif foreign:
            add("media marker", "error", "absent and the directory is not empty, refusing to adopt foreign data")
        else:
            add("media marker", "ok", "absent, empty root: first apply initializes it")


def has_errors(checks: list[Check]) -> bool:
    return any(c.level == "error" for c in checks)


def render(checks: list[Check]) -> str:
    width = max((len(c.name) for c in checks), default=0)
    return "\n".join(f"[{c.level:5}] {c.name:{width}}  {c.message}" for c in checks)
