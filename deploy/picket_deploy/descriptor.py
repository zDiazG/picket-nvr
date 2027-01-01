"""Host descriptor: loading and validation.

A descriptor may list several roles, but one run converges one role (`--role`, or the only
role listed). The storage fields keep their names; vision and hub read their own table.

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
from urllib.parse import urlsplit

SCHEMA = 1
ROLES = ("storage", "vision", "hub")
UNIT_KINDS = ("system",)
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
ACCOUNT = re.compile(r"^picket(-[a-z0-9]+)*\Z")
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}\Z")
MEMORY = re.compile(r"^[1-9][0-9]*[KMGT]\Z")
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./+@:-]+\Z")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\Z")
CAMERA_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
SYSTEM_PREFIXES = ("/boot", "/dev", "/etc", "/proc", "/root", "/run", "/sys", "/usr",
                   "/bin", "/sbin", "/lib", "/lib64", "/opt", "/var")
DEFAULT_PATHS = {"etc_dir": "/etc/picket", "opt_dir": "/opt/picket", "state_dir": "/var/lib/picket/storage",
                 "backup_dir": "/var/lib/picket/deploy/backups"}
PATH_ROOTS = {"etc_dir": "/etc/picket", "opt_dir": "/opt/picket", "state_dir": "/var/lib/picket",
              "backup_dir": "/var/lib/picket"}
# Credentials named by role configuration. The unit loads each key for the service; the operator
# provides the source file under /etc/picket/credentials.
TLS_CREDENTIAL = {"vision": "vision-tls-key", "hub": "hub-tls-key"}
PYTHON_MODES = ("system", "venv")  # hub and vision only; see deploy/README and docs/operations.md
DEFAULT_SPOOL_BYTES = 10 * 2**30
DEFAULT_SPOOL_AGE = 86400

# role -> (keys allowed in its table, keys required in its table). Values mirror the component's loader.
ROLE_KEYS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "storage": (frozenset({"port", "service_user", "read_group", "release_source", "release_version",
                           "memory_max", "reserve_bytes", "instance_id", "credentials", "unit_kind",
                           "runtime_watchdog"}),
                frozenset({"release_source", "release_version"})),
    # services/vision/src/picket_vision/config.py: listen, storage peer, spool, instance_id, node_id
    "vision": (frozenset({"release_source", "release_version", "listen_address", "port", "node_id",
                          "storage_url", "storage_instance_id", "instance_id", "service_user", "memory_max",
                          "credentials", "spool_max_bytes", "spool_max_age_seconds", "unit_kind", "python"}),
               frozenset({"release_source", "release_version", "listen_address", "port", "node_id",
                          "storage_url", "storage_instance_id"})),
    # apps/hub/src/picket_hub/config.py: listen, data_dir, public_origin, storage peer
    "hub": (frozenset({"release_source", "release_version", "listen_address", "port", "public_origin",
                       "storage_url", "storage_node_id", "service_user", "memory_max", "credentials", "unit_kind",
                       "python", "vision_url", "vision_node_id"}),
            frozenset({"release_source", "release_version", "listen_address", "port", "public_origin",
                       "storage_url", "storage_node_id"})),
}


# Names the storage node accepts for a camera's PTZ behavior profile.
PTZ_PROFILES = ("standard", "timed-step-ptz")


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
    ptz_profile: str | None = None


@dataclass(frozen=True)
class Descriptor:
    manage_packages: bool
    bind: tuple[str, ...]
    media_root: str | None  # storage only
    filesystem_uuid: str | None  # storage only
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
    backup_dir: str = "/var/lib/picket/deploy/backups"
    role: str = "storage"
    unit_kind: str = "system"
    settings: dict[str, Any] = field(default_factory=dict)  # role-specific values, validated
    python: str = "system"  # "venv": the release's own virtual environment runs the role (hub, vision)

    @property
    def listen_address(self) -> str:
        return self.bind[0]

    @property
    def install_root(self) -> str:
        return f"{self.opt_dir}/{self.role}"

    @property
    def install_dir(self) -> str:
        return f"{self.install_root}/{self.release_version}"

    @property
    def current_link(self) -> str:
        return f"{self.install_root}/current"

    @property
    def config_path(self) -> str:
        return f"{self.etc_dir}/{self.role}.toml"

    @property
    def dropin_dir(self) -> str:
        return f"{self.etc_dir}/{self.role}.d"

    @property
    def credentials_dir(self) -> str:
        return f"{self.etc_dir}/credentials"

    @property
    def marker_path(self) -> str:
        return f"{self.media_root}/.picket-media.toml"

    @property
    def uses_venv(self) -> bool:
        return self.python == "venv"

    @property
    def unit_name(self) -> str:
        return f"picket-{self.role}.service"

    @property
    def all_credentials(self) -> tuple[str, ...]:
        names = [c.credential for c in self.cameras]
        if self.role in TLS_CREDENTIAL:
            names.append(TLS_CREDENTIAL[self.role])
        names += list(self.credentials)
        return tuple(dict.fromkeys(names))


def _table(data: dict, key: str, allowed: set[str] | frozenset[str], required: set[str] | frozenset[str] = frozenset()) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise DescriptorError(f"{key} must be a table")
    unknown = sorted(set(value) - set(allowed))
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


def _boolean(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise DescriptorError(f"{key} must be a boolean")
    return value


def _string(value: Any, key: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise DescriptorError(f"{key} has an invalid format")
    return value


def _address(value: Any, key: str) -> str:
    try:
        parsed = ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise DescriptorError(f"{key} must be an IP address") from None
    if parsed.is_unspecified:
        raise DescriptorError(f"{key} must not be a wildcard address")
    return value


def _https_url(value: Any, key: str) -> str:
    """Vision's storage peer: an https URL, as its loader accepts it."""
    if not isinstance(value, str) or not value.startswith("https://") or len(value) > 255 \
            or re.search(r"\s", value):
        raise DescriptorError(f"{key} must be an https URL")
    return value


def _origin(value: Any, key: str, schemes: tuple[str, ...]) -> str:
    """An origin without a path, as the hub's loader accepts it."""
    if not isinstance(value, str):
        raise DescriptorError(f"{key} must be an origin such as https://hub.example.net")
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.netloc or parts.path not in ("", "/") \
            or parts.query or parts.fragment or parts.username:
        raise DescriptorError(f"{key} must be an origin such as https://hub.example.net")
    return f"{parts.scheme}://{parts.netloc}"


def media_root_problem(path: str) -> str | None:
    """Why a path cannot be a media root, or None. Mirrors the root helper's rule."""
    if path.count("/") < 2:
        return "too shallow"
    for prefix in SYSTEM_PREFIXES:
        if _inside(path, prefix):
            return "inside a system directory"
    return None


def _choice(value: Any, key: str, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise DescriptorError(f"{key} must be one of: {', '.join(allowed)}")
    return value


def _unit_kind(section: dict, role: str) -> str:
    kind = section.get("unit_kind", "system")
    if kind not in UNIT_KINDS:
        raise DescriptorError(f"{role}.unit_kind must be one of: {', '.join(UNIT_KINDS)}")
    return kind


def _role_fields(role: str, section: dict) -> dict[str, Any]:
    """Validated values of one role's table, keyed by the Descriptor field they fill.

    Storage keeps its historical fields. Vision and hub take their listen address from the
    table, and their component-specific values go to `settings`."""
    if role == "storage":
        return {"port": _integer(section.get("port", 8790), "storage.port", 1024, 65535),
                "service_user": _string(section.get("service_user", "picket-storage"), "storage.service_user", ACCOUNT),
                "reserve_bytes": _integer(section.get("reserve_bytes", 21474836480), "storage.reserve_bytes", 0),
                "memory_max": _string(section.get("memory_max", "1G"), "storage.memory_max", MEMORY),
                "release_source": _path(section["release_source"], "storage.release_source"),
                "release_version": _string(section["release_version"], "storage.release_version", VERSION),
                "instance_id": _string(section["instance_id"], "storage.instance_id", UUID) if "instance_id" in section else None,
                "settings": {"runtime_watchdog": _boolean(section.get("runtime_watchdog", False),
                                                            "storage.runtime_watchdog")},
                "python": "system",
                }
    settings: dict[str, Any] = {}
    fields = {
        "port": _integer(section["port"], f"{role}.port", 1024, 65535),
        "service_user": _string(section.get("service_user", f"picket-{role}"), f"{role}.service_user", ACCOUNT),
        "reserve_bytes": 0,
        "memory_max": _string(section.get("memory_max", "1G"), f"{role}.memory_max", MEMORY),
        "release_source": _path(section["release_source"], f"{role}.release_source"),
        "release_version": _string(section["release_version"], f"{role}.release_version", VERSION),
        "bind": (_address(section["listen_address"], f"{role}.listen_address"),),
        "instance_id": None,
        "python": _choice(section.get("python", "system"), f"{role}.python", PYTHON_MODES),
    }
    if role == "vision":
        settings["node_id"] = _string(section["node_id"], "vision.node_id", NODE_ID)
        settings["storage_url"] = _https_url(section["storage_url"], "vision.storage_url")
        settings["storage_instance_id"] = _string(section["storage_instance_id"], "vision.storage_instance_id", UUID)
        settings["spool_max_bytes"] = _integer(section.get("spool_max_bytes", DEFAULT_SPOOL_BYTES),
                                               "vision.spool_max_bytes", 1)
        settings["spool_max_age_seconds"] = _integer(section.get("spool_max_age_seconds", DEFAULT_SPOOL_AGE),
                                                     "vision.spool_max_age_seconds", 1)
        if "instance_id" in section:
            fields["instance_id"] = _string(section["instance_id"], "vision.instance_id", UUID)
    else:  # hub
        settings["public_origin"] = _origin(section["public_origin"], "hub.public_origin", ("http", "https"))
        settings["storage_url"] = _origin(section["storage_url"], "hub.storage_url", ("https",))
        settings["storage_node_id"] = _string(section["storage_node_id"], "hub.storage_node_id", NODE_ID)
        if ("vision_url" in section) != ("vision_node_id" in section):
            raise DescriptorError("hub.vision_url and hub.vision_node_id must be set together")
        if "vision_url" in section:
            settings["vision_url"] = _origin(section["vision_url"], "hub.vision_url", ("https",))
            settings["vision_node_id"] = _string(section["vision_node_id"], "hub.vision_node_id", NODE_ID)
    fields["settings"] = settings
    return fields


def parse(data: dict[str, Any], role: str | None = None) -> Descriptor:
    """The descriptor for one role. role None means the only role listed; several roles need an explicit one."""
    unknown = sorted(set(data) - {"schema", "roles", "manage_packages", "extra_sources", "host", "paths", "cameras", *ROLES})
    if unknown:
        raise DescriptorError(f"unknown top-level key {unknown[0]}")
    if data.get("schema") != SCHEMA:
        raise DescriptorError(f"schema must be {SCHEMA}")
    roles = data.get("roles")
    if not isinstance(roles, list) or not roles or len(set(roles)) != len(roles) \
            or any(not isinstance(r, str) or r not in ROLES for r in roles):
        raise DescriptorError(f"roles must be a list of distinct names from: {', '.join(ROLES)}")
    roles = tuple(roles)
    for name in ROLES:
        if name in data and name not in roles:
            raise DescriptorError(f"{name} table is present but {name} is not listed in roles")
    if role is None:
        if len(roles) != 1:
            raise DescriptorError("roles lists more than one role; choose one with --role")
        role = roles[0]
    if role not in roles:
        raise DescriptorError("the selected role is not listed in roles")

    manage = data.get("manage_packages", True)
    if not isinstance(manage, bool):
        raise DescriptorError("manage_packages must be a boolean")
    use_extra = data.get("extra_sources", True)
    if not isinstance(use_extra, bool):
        raise DescriptorError("extra_sources must be a boolean")

    section = _table(data, role, *ROLE_KEYS[role])
    fields = _role_fields(role, section)
    unit_kind = _unit_kind(section, role)
    credentials: tuple[str, ...] = ()
    if "credentials" in section:
        raw = section["credentials"]
        if not isinstance(raw, list):
            raise DescriptorError(f"{role}.credentials must be a list")
        credentials = tuple(_string(c, f"{role}.credentials", NAME) for c in raw)
    read_group = None
    if role == "storage" and section.get("read_group") is not None:
        read_group = _string(section["read_group"], "storage.read_group", ACCOUNT)

    paths = _table(data, "paths", set(DEFAULT_PATHS) | {"deploy_state_dir"})
    resolved = {}
    for key, default in DEFAULT_PATHS.items():
        if key == "state_dir" and role != "storage":
            default = f"/var/lib/picket/{role}"
        resolved[key] = _path(paths.get(key, default), f"paths.{key}")
        if not _inside(resolved[key], PATH_ROOTS[key]):
            raise DescriptorError(f"paths.{key} must be inside {PATH_ROOTS[key]}")
    deploy_state = paths.get("deploy_state_dir")
    if deploy_state is not None:
        deploy_state = _path(deploy_state, "paths.deploy_state_dir")

    media_root = filesystem_uuid = None
    bind: tuple[str, ...] = fields.pop("bind", ())
    if role == "storage":
        host = _table(data, "host", {"bind", "media_root", "filesystem_uuid"}, {"bind", "media_root", "filesystem_uuid"})
        bind_list = host["bind"]
        if not isinstance(bind_list, list) or not bind_list or not all(isinstance(a, str) for a in bind_list):
            raise DescriptorError("host.bind must be a non-empty list of addresses")
        for address in bind_list:
            try:
                parsed = ipaddress.ip_address(address)
            except ValueError:
                raise DescriptorError("host.bind has an invalid address") from None
            if parsed.is_unspecified:
                raise DescriptorError("host.bind must not be a wildcard address")
        bind = tuple(bind_list)
        media_root = _path(host["media_root"], "host.media_root")
        problem = media_root_problem(media_root)
        if problem:
            raise DescriptorError(f"host.media_root is not usable: {problem}")
        filesystem_uuid = _string(host["filesystem_uuid"], "host.filesystem_uuid", UUID)
        if any(_inside(media_root, p) or _inside(p, media_root) for p in resolved.values()):
            raise DescriptorError("host.media_root must not overlap the install paths")
    # [host] and [cameras] describe the storage host. A run for another role ignores them when
    # storage is listed (they are shared with it), and refuses them when it is not.
    if "storage" not in roles:
        for shared in ("host", "cameras"):
            if shared in data:
                raise DescriptorError(f"the {shared} table applies to the storage role only")
    cameras = _cameras(data) if role == "storage" else []

    return Descriptor(
        manage_packages=manage, bind=bind, media_root=media_root, filesystem_uuid=filesystem_uuid,
        port=fields["port"], service_user=fields["service_user"], read_group=read_group,
        release_source=fields["release_source"], release_version=fields["release_version"],
        memory_max=fields["memory_max"], reserve_bytes=fields["reserve_bytes"],
        instance_id=fields["instance_id"], credentials=credentials, cameras=tuple(cameras),
        etc_dir=resolved["etc_dir"], opt_dir=resolved["opt_dir"], state_dir=resolved["state_dir"],
        deploy_state_dir=deploy_state, roles=roles, extra_sources=use_extra,
        backup_dir=resolved["backup_dir"], role=role, unit_kind=unit_kind, settings=fields["settings"],
        python=fields["python"])


def _cameras(data: dict) -> list[Camera]:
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
        extra = sorted(set(entry) - {"address", "vendor", "credential", "name", "profile", "onvif_port", "ptz_profile"})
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
        ptz_profile = entry.get("ptz_profile")
        if ptz_profile is not None and ptz_profile not in PTZ_PROFILES:
            raise DescriptorError(f"{where}.ptz_profile must be one of {', '.join(PTZ_PROFILES)}")
        cameras.append(Camera(
            id=cid, address=entry["address"], vendor=vendor,
            credential=_string(entry["credential"], f"{where}.credential", NAME),
            name=name, profile=profile, onvif_port=_integer(entry.get("onvif_port", 5000), f"{where}.onvif_port", 1, 65535),
            ptz_profile=ptz_profile))
    return cameras


def load(path: Path, role: str | None = None) -> Descriptor:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise DescriptorError(f"descriptor cannot be read ({type(exc).__name__})") from None
    except tomllib.TOMLDecodeError as exc:
        raise DescriptorError(f"descriptor is not valid TOML ({exc})") from None
    return parse(data, role)
