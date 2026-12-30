"""Loading and validating the vision node configuration.

The node reads its main TOML file, then every ``*.toml`` in the drop-in directory in
name order (ADR-0009). Later files override earlier keys. Tables merge key by key; the
``camera`` list merges by camera id, so a generated drop-in can add or replace one
camera without restating the others; any other list is replaced whole.

The checks mirror ``schemas/vision/configuration.schema.json`` in picket-contracts,
plus the cross-field rules the schema cannot express. A test compares both against the
contracts fixtures. Secrets never appear here: the configuration names credential files,
it does not hold their contents.

Structure follows the storage node's loader (same author and project, copied and adapted).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .ids import valid_camera_id

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CREDENTIAL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
ONVIF = re.compile(r"^[A-Za-z0-9.\-\[\]:]+:[0-9]{1,5}$")
LABEL = re.compile(r"^[a-z][a-z0-9_ ]{0,39}$")
MODEL_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SOURCE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")

DEFAULT_RESTREAM_PORT = 8554
DEFAULT_FALLBACK_AFTER_SECONDS = 120
DEFAULT_CACHE_MAX_BYTES = 2 * 1024**3
DEFAULT_CACHE_MAX_AGE_SECONDS = 600
DEFAULT_HEADROOM_SECONDS = 3600
DEFAULT_MODE = "motion"
DEFAULT_PRE_SECONDS = 5
DEFAULT_POST_SECONDS = 5
MODES = ("all", "motion", "events")


class ConfigError(ValueError):
    """The configuration is unreadable or breaks the schema. The node must not start."""


@dataclass(frozen=True)
class RecordingPolicy:
    mode: str
    pre_capture_seconds: int
    post_capture_seconds: int


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    onvif: str
    profile: str
    restreamer_source: str
    credential: str
    recording: RecordingPolicy
    fallback_only: bool = False
    fallback_sessions: int = 1
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Listen:
    address: str
    port: int
    tls_certificate: Path
    tls_key_credential: str
    client_ca: Path


@dataclass(frozen=True)
class Peer:
    url: str
    instance_id: str
    node_id: str | None = None   # storage only: the node ID in its certificate's URI name


@dataclass(frozen=True)
class Spool:
    path: Path
    max_bytes: int
    max_age_seconds: int
    fallback_after_seconds: int


@dataclass(frozen=True)
class Cache:
    path: Path | None          # None: the service uses a directory under its state directory
    max_bytes: int
    max_age_seconds: int
    headroom_seconds: int


@dataclass(frozen=True)
class Config:
    instance_id: str
    node_id: str
    listen: Listen
    storage: Peer
    hub: Peer | None
    restream_port: int
    spool: Spool
    cache: Cache
    recording: RecordingPolicy
    detection_enabled: bool
    cameras: tuple[Camera, ...]
    ntfy: dict[str, str] | None
    raw: dict[str, Any]


# -- loading and merging ------------------------------------------------------------------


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


def merged_tables(main: Path, dropin_dir: Path | None = None) -> dict[str, Any]:
    data = _read(main)
    folder = dropin_dir if dropin_dir is not None else main.with_suffix(".d")
    if folder.is_dir():
        for extra in sorted(folder.glob("*.toml")):
            data = _merge(data, _read(extra))
    return data


# -- field validators ---------------------------------------------------------------------

Check = Callable[[Any, str], Any]


def integer(low: int, high: int | None = None) -> Check:
    def check(value: Any, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
            bound = f"between {low} and {high}" if high is not None else f"at least {low}"
            raise ConfigError(f"{name} must be an integer {bound}")
        return value
    return check


def number(low: float, high: float | None = None, exclusive_low: bool = False) -> Check:
    def check(value: Any, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{name} must be a number")
        if (value <= low if exclusive_low else value < low) or (high is not None and value > high):
            raise ConfigError(f"{name} is out of range")
        return value
    return check


def boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


def text(minimum: int = 1, maximum: int = 255, pattern: re.Pattern | None = None, what: str = "") -> Check:
    def check(value: Any, name: str) -> str:
        if not isinstance(value, str) or not minimum <= len(value) <= maximum or (pattern and not pattern.match(value)):
            raise ConfigError(f"{name} must be {what or f'{minimum} to {maximum} characters'}")
        return value
    return check


def choice(*options: str) -> Check:
    def check(value: Any, name: str) -> str:
        if value not in options:
            raise ConfigError(f"{name} must be one of {', '.join(options)}")
        return value
    return check


def absolute(value: Any, name: str) -> Path:
    if not isinstance(value, str) or len(value) < 2 or not value.startswith("/") or "\x00" in value \
            or ".." in value.split("/"):
        raise ConfigError(f"{name} must be an absolute path without '..'")
    return Path(value)


def https_url(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.startswith("https://") or len(value) > 255 \
            or len(value) == len("https://") or re.search(r"\s", value):
        raise ConfigError(f"{name} must be an https URL")
    return value


def uuid_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not UUID.match(value):
        raise ConfigError(f"{name} must be a lowercase UUID")
    return value


def array(item: Check, maximum: int, unique: bool = False, minimum: int = 0) -> Check:
    def check(value: Any, name: str) -> list:
        if not isinstance(value, list) or not minimum <= len(value) <= maximum:
            raise ConfigError(f"{name} must be a list of {minimum} to {maximum} items")
        checked = [item(entry, f"{name}[{i}]") for i, entry in enumerate(value)]
        if unique and len(set(map(repr, checked))) != len(checked):
            raise ConfigError(f"{name} must not repeat an item")
        return checked
    return check


def polygon(value: Any, name: str) -> list:
    unit = number(0, 1)

    def vertex(entry: Any, label: str) -> list:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ConfigError(f"{label} must be an [x, y] pair")
        return [unit(entry[0], f"{label}.x"), unit(entry[1], f"{label}.y")]
    return array(vertex, 64, minimum=3)(value, name)


def table(value: Any, name: str, fields: dict[str, Check], required: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a table")
    unknown = set(value) - set(fields)
    if unknown:
        raise ConfigError(f"{name} has unknown keys: {', '.join(sorted(unknown))}")
    absent = set(required) - set(value)
    if absent:
        raise ConfigError(f"{name} lacks: {', '.join(sorted(absent))}")
    prefix = f"{name}." if name else ""
    return {key: fields[key](item, f"{prefix}{key}") for key, item in value.items()}


# -- the schema, table by table -----------------------------------------------------------

RECORDING_FIELDS: dict[str, Check] = {
    "mode": choice(*MODES),
    "pre_capture_seconds": integer(0, 60),
    "post_capture_seconds": integer(0, 60),
}


def _subtable(fields: dict[str, Check], required: tuple[str, ...] = ()) -> Check:
    return lambda value, name: table(value, name, fields, required)


LABELS = array(text(1, 40, LABEL, "a lowercase label"), 100, unique=True)
IDENT = text(1, 32, re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$"), "lowercase letters, digits and dashes")

CAMERA_FIELDS: dict[str, Check] = {
    "id": IDENT,
    "name": text(1, 100),
    "onvif": text(3, 300, ONVIF, "host:port"),
    "profile": choice("main", "sub"),
    "restreamer_source": text(1, 63, SOURCE_NAME, "a source name, never an address"),
    "credential": text(1, 63, CREDENTIAL, "a credential name"),
    "fallback_only": boolean,
    "fallback_sessions": integer(0, 1),
    "recording": _subtable(RECORDING_FIELDS),
    "motion": _subtable({
        "enabled": boolean,
        "sensitivity": integer(1, 100),
        "min_area": number(0, 1, exclusive_low=True),
        "masks": array(polygon, 16),
    }),
    "zone": array(_subtable({
        "id": IDENT, "name": text(1, 100), "polygon": polygon, "entry_frames": integer(1, 30),
    }, required=("id", "name", "polygon")), 32),
    "detection": _subtable({
        "enabled": boolean,
        "target_fps": number(0.1, 30),
        "min_fps": number(0.1, 30),
        "score_threshold": number(0, 1),
        "labels": LABELS,
        "alert_labels": LABELS,
        "alert_zones": array(IDENT, 32, unique=True),
    }),
    "filter": array(_subtable({
        "label": text(1, 40, LABEL, "a lowercase label"),
        "min_score": number(0, 1),
        "min_area": number(0, 1, exclusive_low=True),
        "max_area": number(0, 1, exclusive_low=True),
        "min_aspect": number(0, 100, exclusive_low=True),
        "max_aspect": number(0, 100, exclusive_low=True),
        "masks": array(polygon, 16),
    }, required=("label",)), 100),
    "snapshots": _subtable({
        "enabled": boolean,
        "max_age_days": integer(1, 3650),
        "max_bytes": integer(1),
    }),
}
CAMERA_REQUIRED = ("id", "name", "onvif", "restreamer_source", "credential")

TOP_FIELDS: dict[str, Check] = {
    "schema": lambda v, n: v if v == 1 and not isinstance(v, bool) else _fail(f"{n} must be 1"),
    "instance_id": uuid_text,
    "node_id": text(1, 32, re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$"), "lowercase letters, digits and dashes"),
    "listen": _subtable({
        "address": text(1, 255),
        "port": integer(1, 65535),
        "tls_certificate": absolute,
        "tls_key_credential": text(1, 63, CREDENTIAL, "a credential name"),
        "client_ca": absolute,
    }, required=("address", "port", "tls_certificate", "tls_key_credential", "client_ca")),
    "storage": _subtable({"url": https_url, "instance_id": uuid_text, "node_id": text(1, 63, NODE_ID, "a node ID")},
                         required=("url", "instance_id")),
    "hub": _subtable({"url": https_url, "instance_id": uuid_text}, required=("url", "instance_id")),
    "restreamer": _subtable({"port": integer(1, 65535)}),
    "spool": _subtable({
        "path": absolute,
        "max_bytes": integer(1),
        "max_age_seconds": integer(60, 2592000),
        "fallback_after_seconds": integer(10, 86400),
    }, required=("path", "max_bytes", "max_age_seconds")),
    "cache": _subtable({
        "path": absolute,
        "max_bytes": integer(1),
        "max_age_seconds": integer(10, 86400),
        "headroom_seconds": integer(60, 86400),
    }),
    "recording": _subtable(RECORDING_FIELDS),
    "detection": _subtable({
        "enabled": boolean,
        "model": _subtable({
            "name": text(1, 64, MODEL_NAME, "a model name"),
            "path": absolute,
            "sha256": text(64, 64, SHA256, "a lowercase SHA-256"),
        }, required=("name",)),
        "working_width": integer(160, 3840),
        "working_height": integer(90, 2160),
        "tiles_per_second_budget": integer(1),
        "full_pass_interval_seconds": integer(1, 3600),
        "stationary_seconds": integer(1, 3600),
    }, required=("enabled",)),
    "events": _subtable({
        "open_after_frames": integer(1, 30),
        "end_after_seconds": integer(1, 3600),
        "max_seconds": integer(60, 86400),
    }),
    "outbox": _subtable({"max_bytes": integer(1), "max_age_seconds": integer(60, 2592000)}),
    "camera": lambda value, name: _cameras(value, name),
    "notify": _subtable({
        "ntfy": _subtable({
            "server": https_url,
            "topic": text(1, 100),
            "token_credential": text(1, 63, CREDENTIAL, "a credential name"),
        }, required=("server", "topic", "token_credential")),
    }),
}
TOP_REQUIRED = ("schema", "instance_id", "node_id", "listen", "storage", "spool")


def _fail(message: str):
    raise ConfigError(message)


def _cameras(value: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ConfigError("camera must be an array of tables")
    checked = []
    for number_, entry in enumerate(value, 1):
        checked.append(table(entry, f"camera #{number_}", CAMERA_FIELDS, CAMERA_REQUIRED))
    return checked


def nested(a: Path, b: Path) -> bool:
    """True when either path is the other or lies inside it. Symlinks are resolved when the
    paths exist, so a link into the cache is caught on the host."""
    first, second = a.resolve(), b.resolve()
    return first == second or first in second.parents or second in first.parents


def _cross_checks(data: dict[str, Any]) -> None:
    """Rules JSON Schema cannot express."""
    cache_path = data.get("cache", {}).get("path")
    if cache_path is not None and nested(data["spool"]["path"], cache_path):
        raise ConfigError("spool.path and cache.path must not contain one another: "
                          "the cache removes every file it does not know")
    seen: set[str] = set()
    sources: set[str] = set()
    for camera in data.get("camera", []):
        where = f"camera {camera['id']}: "
        if not valid_camera_id(camera["id"]):
            raise ConfigError(where + "id must be lowercase letters, digits and dashes")
        if camera["id"] in seen:
            raise ConfigError(where + "duplicate id")
        seen.add(camera["id"])
        if camera["restreamer_source"] in sources:
            raise ConfigError(where + "restreamer_source is used by another camera")
        sources.add(camera["restreamer_source"])
        zones = [zone["id"] for zone in camera.get("zone", [])]
        if len(set(zones)) != len(zones):
            raise ConfigError(where + "duplicate zone id")
        detection = camera.get("detection", {})
        for zone in detection.get("alert_zones", []):
            if zone not in zones:
                raise ConfigError(where + f"alert_zones names unknown zone {zone}")
        if detection.get("min_fps", 2) > detection.get("target_fps", 5):
            raise ConfigError(where + "min_fps is above target_fps")
        for entry in camera.get("filter", []):
            if entry.get("min_aspect", 0) > entry.get("max_aspect", 100):
                raise ConfigError(where + "filter min_aspect is above max_aspect")
            if entry.get("min_area", 0) > entry.get("max_area", 1):
                raise ConfigError(where + "filter min_area is above max_area")
    detection = data.get("detection", {})
    if detection.get("enabled") and "path" not in detection.get("model", {}):
        raise ConfigError("detection is enabled but detection.model has no path")


def parse(data: dict[str, Any]) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("the configuration must be a table")
    unknown = set(data) - set(TOP_FIELDS)
    if unknown:
        raise ConfigError(f"unknown top-level keys: {', '.join(sorted(unknown))}")
    absent = set(TOP_REQUIRED) - set(data)
    if absent:
        raise ConfigError(f"missing {', '.join(sorted(absent))}")
    checked = {key: TOP_FIELDS[key](value, key) for key, value in data.items()}
    _cross_checks(checked)

    base = checked.get("recording", {})
    default = RecordingPolicy(base.get("mode", DEFAULT_MODE),
                              base.get("pre_capture_seconds", DEFAULT_PRE_SECONDS),
                              base.get("post_capture_seconds", DEFAULT_POST_SECONDS))
    cameras = []
    for entry in checked.get("camera", []):
        own = entry.get("recording", {})
        policy = RecordingPolicy(own.get("mode", default.mode),
                                 own.get("pre_capture_seconds", default.pre_capture_seconds),
                                 own.get("post_capture_seconds", default.post_capture_seconds))
        fallback_only = entry.get("fallback_only", False)
        cameras.append(Camera(id=entry["id"], name=entry["name"], onvif=entry["onvif"],
                              profile=entry.get("profile", "sub" if fallback_only else "main"),
                              restreamer_source=entry["restreamer_source"], credential=entry["credential"],
                              recording=policy, fallback_only=fallback_only,
                              fallback_sessions=entry.get("fallback_sessions", 1), raw=entry))
    spool = checked["spool"]
    cache = checked.get("cache", {})
    notify = checked.get("notify", {})
    hub = checked.get("hub")
    return Config(
        instance_id=checked["instance_id"],
        node_id=checked["node_id"],
        listen=Listen(**checked["listen"]),
        storage=Peer(**checked["storage"]),
        hub=Peer(**hub) if hub else None,
        restream_port=checked.get("restreamer", {}).get("port", DEFAULT_RESTREAM_PORT),
        spool=Spool(path=spool["path"], max_bytes=spool["max_bytes"], max_age_seconds=spool["max_age_seconds"],
                    fallback_after_seconds=spool.get("fallback_after_seconds", DEFAULT_FALLBACK_AFTER_SECONDS)),
        cache=Cache(path=cache.get("path"),
                    max_bytes=cache.get("max_bytes", DEFAULT_CACHE_MAX_BYTES),
                    max_age_seconds=cache.get("max_age_seconds", DEFAULT_CACHE_MAX_AGE_SECONDS),
                    headroom_seconds=cache.get("headroom_seconds", DEFAULT_HEADROOM_SECONDS)),
        recording=default,
        detection_enabled=bool(checked.get("detection", {}).get("enabled", False)),
        cameras=tuple(cameras),
        ntfy=dict(notify["ntfy"]) if "ntfy" in notify else None,
        raw=checked,
    )


def load(main: Path, dropin_dir: Path | None = None) -> Config:
    """Read, merge and validate. Raises ConfigError with a message that names the problem
    and never prints a value that could be a secret."""
    return parse(merged_tables(main, dropin_dir))
