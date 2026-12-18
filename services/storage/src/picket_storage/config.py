"""Loading and validating the storage node configuration.

The node reads its main TOML file, then every ``*.toml`` in the drop-in directory in
name order (ADR-0009). Later files override earlier keys. Tables merge key by key; the
``camera`` list merges by camera id, so a generated drop-in can add or replace one
camera without restating the others; any other list is replaced whole.

The checks mirror ``schemas/storage/configuration.schema.json`` in picket-contracts.
A test compares both against the contracts fixtures. Secrets never appear here: the
configuration names credential files, it does not hold their contents.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .ids import valid_camera_id
from .onvif import PTZ_PROFILES

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CREDENTIAL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
STREAM_PATH = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:%/?-]{0,254}$")
ORIGIN = re.compile(r"^https://[A-Za-z0-9.\-\[\]:]{1,253}$")
ONVIF = re.compile(r"^[A-Za-z0-9.\-\[\]:]+:[0-9]{1,5}$")
# 24/7 profile names (ADR-0028): main and sub are canonical, primary and secondary aliases.
PROFILES = {"main": "main", "sub": "sub", "primary": "main", "secondary": "sub"}
MANAGED_DROPIN = "90-ui.toml"   # the generated drop-in, in /etc (host command) or the state directory (API)


def canonical_profile(value: object) -> str | None:
    """main or sub for a known name or alias; None otherwise."""
    return PROFILES.get(value) if isinstance(value, str) else None


def find_credential(directories, name: str) -> Path | None:
    """The first existing credential file of that name. The state credentials directory
    (written through the API) comes before the systemd credentials directory."""
    for folder in directories:
        if folder is not None and (Path(folder) / name).is_file():
            return Path(folder) / name
    return None


class ConfigError(ValueError):
    """The configuration is unreadable or breaks the schema. The node must not start."""


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    vendor: str
    onvif: str
    profile: str
    credential: str
    # Optional RTSP paths on the camera for its two profiles; None keeps the restreamer's
    # defaults. Read before the contracts schema carries them (contract follow-up).
    main_path: str | None = None
    sub_path: str | None = None
    # Named PTZ behavior profile (onvif.PTZ_PROFILES); None means the standard behavior.
    ptz_profile: str | None = None

    def __post_init__(self) -> None:
        # Aliases read from older files or passed by callers become the canonical name.
        canonical = canonical_profile(self.profile)
        if canonical is not None and canonical != self.profile:
            object.__setattr__(self, "profile", canonical)

    @property
    def is_main(self) -> bool:
        return self.profile == "main"

    @property
    def sidecar_profile(self) -> str:
        """The profile word written into sidecars (segment-sidecar schema 1)."""
        return "primary" if self.is_main else "secondary"


@dataclass(frozen=True)
class Config:
    instance_id: str
    media_root: Path
    filesystem_uuid: str
    reserve_bytes: int
    segment_seconds: int
    max_age_days: int
    max_bytes_per_camera: int
    clips_max_age_days: int
    clips_max_bytes: int
    listen_address: str
    listen_port: int
    restream_port: int
    quarantine_max_bytes: int | None
    cameras: tuple[Camera, ...]
    ntfy: dict[str, str] | None
    raw: dict[str, Any]
    listen_public_origin: str | None = None
    live_relays: int = 4   # most live streams relayed to the hub at once; 0 switches the relay off


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        elif key == "camera" and isinstance(value, list) and isinstance(merged.get(key), list):
            by_id = {item.get("id"): item for item in merged[key]}
            order = [item.get("id") for item in merged[key]]
            for item in value:
                if item.get("id") not in by_id:
                    order.append(item.get("id"))
                by_id[item.get("id")] = item
            merged[key] = [by_id[i] for i in order]
        else:
            merged[key] = value
    return merged


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path.name}: unreadable ({type(exc).__name__})") from exc


def dropin_files(main: Path, dropin_dir: Path | None = None, managed_dir: Path | None = None) -> list[Path]:
    """Drop-ins in merge order: by file name across the operator directory and the node's
    managed directory; for the same name the managed file applies last (ADR-0028)."""
    folder = dropin_dir if dropin_dir is not None else main.with_suffix(".d")
    files = []
    for rank, directory in enumerate((folder, managed_dir)):
        if directory is not None and directory.is_dir():
            files += [(path.name, rank, path) for path in directory.glob("*.toml")]
    return [path for _name, _rank, path in sorted(files)]


def merged_tables(main: Path, dropin_dir: Path | None = None, managed_dir: Path | None = None,
                  replace: dict[Path, dict[str, Any] | None] | None = None) -> dict[str, Any]:
    """The merged tables. ``replace`` substitutes the content of named files (None: the file
    is absent), so a proposed drop-in can be validated before it is written."""
    replace = replace or {}
    data = _read(main)
    files = dropin_files(main, dropin_dir, managed_dir)
    files += [path for path in replace if path not in files]
    files.sort(key=lambda path: (path.name, 0 if managed_dir is None or path.parent != managed_dir else 1))
    for extra in files:
        if extra in replace:
            if replace[extra] is not None:
                data = _merge(data, replace[extra])
        else:
            data = _merge(data, _read(extra))
    return data


def _table(data: dict, key: str, allowed: set[str], required: set[str], where: str) -> dict:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"{where}{key} must be a table")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"{where}{key} has unknown keys: {', '.join(sorted(unknown))}")
    absent = required - set(value)
    if absent:
        raise ConfigError(f"{where}{key} lacks: {', '.join(sorted(absent))}")
    return value


def _integer(value: Any, name: str, low: int, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        bound = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise ConfigError(f"{name} must be an integer {bound}")
    return value


def _absolute(value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or ".." in value.split("/"):
        raise ConfigError(f"{name} must be an absolute path without '..'")
    return Path(value)


def parse(data: dict[str, Any]) -> Config:
    top_allowed = {"schema", "instance_id", "media", "retention", "listen", "restream", "camera", "notify"}
    unknown = set(data) - top_allowed
    if unknown:
        raise ConfigError(f"unknown top-level keys: {', '.join(sorted(unknown))}")
    for key in ("schema", "instance_id", "media", "retention", "listen"):
        if key not in data:
            raise ConfigError(f"missing {key}")
    if data["schema"] != 1:
        raise ConfigError("schema must be 1")
    if not isinstance(data["instance_id"], str) or not UUID.match(data["instance_id"]):
        raise ConfigError("instance_id must be a lowercase UUID")

    media = _table(data, "media", {"root", "filesystem_uuid", "reserve_bytes", "segment_seconds",
                                   "quarantine_max_bytes"},
                   {"root", "filesystem_uuid", "reserve_bytes", "segment_seconds"}, "")
    if not isinstance(media["filesystem_uuid"], str) or not UUID.match(media["filesystem_uuid"]):
        raise ConfigError("media.filesystem_uuid must be a lowercase UUID")
    restream = _table(data, "restream", {"port", "live_relays"}, set(), "") if "restream" in data else {}
    retention = _table(data, "retention", {"continuous", "clips"}, {"continuous", "clips"}, "")
    continuous = _table(retention, "continuous", {"max_age_days", "max_bytes_per_camera"},
                        {"max_age_days", "max_bytes_per_camera"}, "retention.")
    clips = _table(retention, "clips", {"max_age_days", "max_bytes"}, {"max_age_days", "max_bytes"}, "retention.")
    # public_origin is read here before the contracts schema carries it (follow-up in
    # picket-contracts); the node ignores its absence.
    listen = _table(data, "listen", {"address", "port", "tls_certificate", "tls_key_credential", "client_ca",
                                     "public_origin"},
                    {"address", "port", "tls_certificate", "tls_key_credential", "client_ca"}, "")
    if not isinstance(listen["address"], str) or not 1 <= len(listen["address"]) <= 255:
        raise ConfigError("listen.address must be a non-empty string")
    _absolute(listen["tls_certificate"], "listen.tls_certificate")
    _absolute(listen["client_ca"], "listen.client_ca")
    if not isinstance(listen["tls_key_credential"], str) or not CREDENTIAL.match(listen["tls_key_credential"]):
        raise ConfigError("listen.tls_key_credential must be a credential name")

    public_origin = listen.get("public_origin")
    if public_origin is not None and (not isinstance(public_origin, str) or not ORIGIN.match(public_origin)):
        raise ConfigError("listen.public_origin must be an https origin such as https://host:8443")

    cameras: list[Camera] = []
    seen: set[str] = set()
    entries = data.get("camera", [])
    if not isinstance(entries, list):
        raise ConfigError("camera must be an array of tables")
    for number, entry in enumerate(entries, 1):
        where = f"camera #{number}: "
        if not isinstance(entry, dict):
            raise ConfigError(where + "must be a table")
        keys = {"id", "name", "vendor", "onvif", "profile", "credential"}
        optional = {"main_path", "sub_path", "ptz_profile"}
        if set(entry) - keys - optional or keys - set(entry):
            raise ConfigError(where + "needs " + ", ".join(sorted(keys)) + "; may have " + ", ".join(sorted(optional)))
        if "ptz_profile" in entry and entry["ptz_profile"] not in PTZ_PROFILES:
            raise ConfigError(where + "ptz_profile must be one of " + ", ".join(sorted(PTZ_PROFILES)))
        for name in (optional - {"ptz_profile"}) & set(entry):
            value = entry[name]
            if not isinstance(value, str) or not STREAM_PATH.match(value) \
                    or ".." in value.split("?", 1)[0].split("/"):
                raise ConfigError(where + f"{name} must be an RTSP path starting with / and no '..'")
        if not valid_camera_id(entry["id"]) or len(entry["id"]) > 32:
            raise ConfigError(where + "id must be lowercase letters, digits and dashes")
        if entry["id"] in seen:
            raise ConfigError(where + f"duplicate id {entry['id']}")
        seen.add(entry["id"])
        if not isinstance(entry["name"], str) or not 1 <= len(entry["name"]) <= 100:
            raise ConfigError(where + "name must be 1 to 100 characters")
        if not isinstance(entry["vendor"], str) or not 1 <= len(entry["vendor"]) <= 40:
            raise ConfigError(where + "vendor must be 1 to 40 characters")
        if not isinstance(entry["onvif"], str) or not ONVIF.match(entry["onvif"]):
            raise ConfigError(where + "onvif must be host:port")
        if canonical_profile(entry["profile"]) is None:
            raise ConfigError(where + "profile must be main or sub (or primary or secondary)")
        if not isinstance(entry["credential"], str) or not CREDENTIAL.match(entry["credential"]):
            raise ConfigError(where + "credential must be a credential name")
        cameras.append(Camera(**{**entry, "profile": canonical_profile(entry["profile"])}))

    ntfy = None
    if "notify" in data:
        notify = _table(data, "notify", {"ntfy"}, set(), "")
        if "ntfy" in notify:
            block = _table(notify, "ntfy", {"server", "topic", "token_credential"},
                           {"server", "topic", "token_credential"}, "notify.")
            if not isinstance(block["server"], str) or not block["server"].startswith("https://") \
                    or len(block["server"]) > 255 or re.search(r"\s", block["server"]):
                raise ConfigError("notify.ntfy.server must be an https URL")
            if not isinstance(block["topic"], str) or not 1 <= len(block["topic"]) <= 100:
                raise ConfigError("notify.ntfy.topic must be 1 to 100 characters")
            if not isinstance(block["token_credential"], str) or not CREDENTIAL.match(block["token_credential"]):
                raise ConfigError("notify.ntfy.token_credential must be a credential name")
            ntfy = dict(block)

    return Config(
        instance_id=data["instance_id"],
        media_root=_absolute(media["root"], "media.root"),
        filesystem_uuid=media["filesystem_uuid"],
        reserve_bytes=_integer(media["reserve_bytes"], "media.reserve_bytes", 0),
        segment_seconds=_integer(media["segment_seconds"], "media.segment_seconds", 10, 3600),
        max_age_days=_integer(continuous["max_age_days"], "retention.continuous.max_age_days", 1, 3650),
        max_bytes_per_camera=_integer(continuous["max_bytes_per_camera"], "retention.continuous.max_bytes_per_camera", 1),
        clips_max_age_days=_integer(clips["max_age_days"], "retention.clips.max_age_days", 1, 3650),
        clips_max_bytes=_integer(clips["max_bytes"], "retention.clips.max_bytes", 1),
        listen_address=listen["address"],
        listen_port=_integer(listen["port"], "listen.port", 1, 65535),
        restream_port=_integer(restream.get("port", 8554), "restream.port", 1, 65535),
        quarantine_max_bytes=(_integer(media["quarantine_max_bytes"], "media.quarantine_max_bytes", 0)
                              if "quarantine_max_bytes" in media else None),
        cameras=tuple(cameras),
        ntfy=ntfy,
        raw=data,
        listen_public_origin=public_origin,
        live_relays=_integer(restream.get("live_relays", 4), "restream.live_relays", 0, 32),
    )


def load(main: Path, dropin_dir: Path | None = None, managed_dir: Path | None = None) -> Config:
    """Read, merge and validate. Raises ConfigError with a message that names the problem
    and never prints a value that could be a secret."""
    return parse(merged_tables(main, dropin_dir, managed_dir))


def filesystem_uuid_of(path: Path) -> str | None:
    """UUID of the filesystem holding path, from util-linux ``findmnt``; None if unknown."""
    try:
        out = subprocess.run(["findmnt", "-n", "-o", "UUID", "--target", str(path)],
                             capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out.lower() or None


def check_filesystem(config: Config, uuid_of: Callable[[Path], str | None] = filesystem_uuid_of) -> None:
    """Refuse unless the media root sits on the configured filesystem."""
    from .root import RootRefused

    actual = uuid_of(config.media_root)
    if actual is None:
        raise RootRefused("the filesystem of the media root could not be identified")
    if actual != config.filesystem_uuid:
        raise RootRefused("media root is not on the configured filesystem")
