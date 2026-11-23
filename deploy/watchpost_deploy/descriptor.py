"""Host descriptor: loading and validation.

Errors name the offending key and never repeat the value, so a mistyped secret in
the wrong place does not reach a terminal or a log.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA = 1
ROLES = ("storage",)
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
ACCOUNT = re.compile(r"^watchpost(-[a-z0-9]+)*\Z")
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}\Z")
MEMORY = re.compile(r"^[1-9][0-9]*[KMGT]\Z")
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./+@:-]+\Z")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
CAMERA_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
SYSTEM_PREFIXES = ("/boot", "/dev", "/etc", "/proc", "/root", "/run", "/sys", "/usr",
                   "/bin", "/sbin", "/lib", "/lib64", "/opt", "/var")
DEFAULT_PATHS = {"etc_dir": "/etc/watchpost", "opt_dir": "/opt/watchpost", "state_dir": "/var/lib/watchpost/storage",
                 "backup_dir": "/var/lib/watchpost/deploy/backups"}
PATH_ROOTS = {"etc_dir": "/etc/watchpost", "opt_dir": "/opt/watchpost", "state_dir": "/var/lib/watchpost",
              "backup_dir": "/var/lib/watchpost"}


class DescriptorError(ValueError):
    """The descriptor is unreadable or breaks the schema. The message names a key only."""


@dataclass(frozen=True)
class Camera:
    id: str
    address: str
    vendor: str
    credential: str
    name: str
    profile: str
    onvif_port: int


@dataclass(frozen=True)
class Descriptor:
    manage_packages: bool
    bind: tuple[str, ...]
    media_root: str
    filesystem_uuid: str
    port: int
    service_user: str
    read_group: str | None
    release_source: str
    release_version: str
    memory_max: str
    reserve_bytes: int
    instance_id: str | None
    credentials: tuple[str, ...]
    cameras: tuple[Camera, ...]
    etc_dir: str
    opt_dir: str
    state_dir: str
    deploy_state_dir: str | None
    roles: tuple[str, ...] = field(default=("storage",))
    extra_sources: bool = True
    backup_dir: str = "/var/lib/watchpost/deploy/backups"

    @property
    def listen_address(self) -> str:
        return self.bind[0]

    @property
    def install_dir(self) -> str:
        return f"{self.opt_dir}/storage/{self.release_version}"

    @property
    def current_link(self) -> str:
        return f"{self.opt_dir}/storage/current"

    @property
    def config_path(self) -> str:
        return f"{self.etc_dir}/storage.toml"

    @property
    def dropin_dir(self) -> str:
        return f"{self.etc_dir}/storage.d"

    @property
    def credentials_dir(self) -> str:
        return f"{self.etc_dir}/credentials"

    @property
    def marker_path(self) -> str:
        return f"{self.media_root}/.watchpost-media.toml"

    @property
    def unit_name(self) -> str:
        return "watchpost-storage.service"

    @property
    def all_credentials(self) -> tuple[str, ...]:
        names = [c.credential for c in self.cameras] + list(self.credentials)
        return tuple(dict.fromkeys(names))


def _table(data: dict, key: str, allowed: set[str], required: set[str] = frozenset()) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise DescriptorError(f"{key} must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise DescriptorError(f"{key} has unknown key {unknown[0]}")
    for name in sorted(required):
        if name not in value:
            raise DescriptorError(f"{key}.{name} is required")
    return value


def _path(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value.startswith("/") or not SAFE_PATH.match(value):
        raise DescriptorError(f"{key} must be an absolute path of letters, digits and ._+@:/-")
    if PurePosixPath(value).as_posix() != value or ".." in value.split("/") or value == "/":
        raise DescriptorError(f"{key} must be a normalized path without '..'")
    return value


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _integer(value: Any, key: str, low: int, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise DescriptorError(f"{key} must be an integer in range")
    return value


def _string(value: Any, key: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise DescriptorError(f"{key} has an invalid format")
    return value


def media_root_problem(path: str) -> str | None:
    """Why a path cannot be a media root, or None. Mirrors the root helper's rule."""
    if path.count("/") < 2:
        return "too shallow"
    for prefix in SYSTEM_PREFIXES:
        if _inside(path, prefix):
            return "inside a system directory"
    return None


def parse(data: dict[str, Any]) -> Descriptor:
    unknown = sorted(set(data) - {"schema", "roles", "manage_packages", "extra_sources", "host", "storage", "paths", "cameras"})
    if unknown:
        raise DescriptorError(f"unknown top-level key {unknown[0]}")
    if data.get("schema") != SCHEMA:
        raise DescriptorError(f"schema must be {SCHEMA}")
    roles = data.get("roles")
    if not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles):
        raise DescriptorError(f"roles must be a list of: {', '.join(ROLES)}")
    manage = data.get("manage_packages", True)
    if not isinstance(manage, bool):
        raise DescriptorError("manage_packages must be a boolean")

    use_extra = data.get("extra_sources", True)
    if not isinstance(use_extra, bool):
        raise DescriptorError("extra_sources must be a boolean")

    host = _table(data, "host", {"bind", "media_root", "filesystem_uuid"}, {"bind", "media_root", "filesystem_uuid"})
    bind = host["bind"]
    if not isinstance(bind, list) or not bind or not all(isinstance(a, str) for a in bind):
        raise DescriptorError("host.bind must be a non-empty list of addresses")
    for address in bind:
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            raise DescriptorError("host.bind has an invalid address") from None
        if parsed.is_unspecified:
            raise DescriptorError("host.bind must not be a wildcard address")
    media_root = _path(host["media_root"], "host.media_root")
    problem = media_root_problem(media_root)
    if problem:
        raise DescriptorError(f"host.media_root is not usable: {problem}")
    uuid = _string(host["filesystem_uuid"], "host.filesystem_uuid", UUID)

    storage = _table(data, "storage", {"port", "service_user", "read_group", "release_source", "release_version",
                                       "memory_max", "reserve_bytes", "instance_id", "credentials"},
                     {"release_source", "release_version"})
    user = _string(storage.get("service_user", "watchpost-storage"), "storage.service_user", ACCOUNT)
    group = storage.get("read_group")
    if group is not None:
        group = _string(group, "storage.read_group", ACCOUNT)
    instance = storage.get("instance_id")
    if instance is not None:
        instance = _string(instance, "storage.instance_id", UUID)
    credentials = storage.get("credentials", [])
    if not isinstance(credentials, list):
        raise DescriptorError("storage.credentials must be a list")
    credentials = tuple(_string(c, "storage.credentials", NAME) for c in credentials)

    paths = _table(data, "paths", set(DEFAULT_PATHS) | {"deploy_state_dir"})
    resolved = {}
    for key, default in DEFAULT_PATHS.items():
        resolved[key] = _path(paths.get(key, default), f"paths.{key}")
        if not _inside(resolved[key], PATH_ROOTS[key]):
            raise DescriptorError(f"paths.{key} must be inside {PATH_ROOTS[key]}")
    deploy_state = paths.get("deploy_state_dir")
    if deploy_state is not None:
        deploy_state = _path(deploy_state, "paths.deploy_state_dir")
    if any(_inside(media_root, p) or _inside(p, media_root) for p in resolved.values()):
        raise DescriptorError("host.media_root must not overlap the install paths")

    cameras_raw = data.get("cameras", {})
    if not isinstance(cameras_raw, dict):
        raise DescriptorError("cameras must be a table of tables")
    cameras = []
    for cid, entry in cameras_raw.items():
        if not CAMERA_ID.match(cid):
            raise DescriptorError("cameras has an invalid camera id")
        where = f"cameras.{cid}"
        if not isinstance(entry, dict):
            raise DescriptorError(f"{where} must be a table")
        extra = sorted(set(entry) - {"address", "vendor", "credential", "name", "profile", "onvif_port"})
        if extra:
            raise DescriptorError(f"{where} has unknown key {extra[0]}")
        for need in ("address", "vendor", "credential"):
            if need not in entry:
                raise DescriptorError(f"{where}.{need} is required")
        try:
            ipaddress.ip_address(entry["address"])
        except (ValueError, TypeError):
            raise DescriptorError(f"{where}.address must be an IP address") from None
        vendor = entry["vendor"]
        if not isinstance(vendor, str) or not 1 <= len(vendor) <= 40:
            raise DescriptorError(f"{where}.vendor must be 1 to 40 characters")
        name = entry.get("name", cid)
        if not isinstance(name, str) or not 1 <= len(name) <= 100:
            raise DescriptorError(f"{where}.name must be 1 to 100 characters")
        profile = entry.get("profile", "secondary")
        if profile not in ("primary", "secondary"):
            raise DescriptorError(f"{where}.profile must be primary or secondary")
        cameras.append(Camera(
            id=cid, address=entry["address"], vendor=vendor,
            credential=_string(entry["credential"], f"{where}.credential", NAME),
            name=name, profile=profile, onvif_port=_integer(entry.get("onvif_port", 5000), f"{where}.onvif_port", 1, 65535)))

    return Descriptor(
        manage_packages=manage, bind=tuple(bind), media_root=media_root, filesystem_uuid=uuid,
        port=_integer(storage.get("port", 8790), "storage.port", 1024, 65535),
        service_user=user, read_group=group,
        release_source=_path(storage["release_source"], "storage.release_source"),
        release_version=_string(storage["release_version"], "storage.release_version", VERSION),
        memory_max=_string(storage.get("memory_max", "1G"), "storage.memory_max", MEMORY),
        reserve_bytes=_integer(storage.get("reserve_bytes", 21474836480), "storage.reserve_bytes", 0),
        instance_id=instance, credentials=credentials, cameras=tuple(cameras),
        etc_dir=resolved["etc_dir"], opt_dir=resolved["opt_dir"], state_dir=resolved["state_dir"],
        deploy_state_dir=deploy_state, roles=tuple(roles), extra_sources=use_extra,
        backup_dir=resolved["backup_dir"])


def load(path: Path) -> Descriptor:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise DescriptorError(f"descriptor cannot be read ({type(exc).__name__})") from None
    except tomllib.TOMLDecodeError as exc:
        raise DescriptorError(f"descriptor is not valid TOML ({exc})") from None
    return parse(data)
