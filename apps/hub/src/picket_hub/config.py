"""Hub configuration, read from one TOML file. Unknown keys are refused."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class ConfigError(ValueError):
    """The configuration file is unusable. The message never contains a secret."""


@dataclass(frozen=True)
class StorageNode:
    base_url: str
    node_id: str
    client_cert: Path
    client_key: Path
    ca: Path
    timeout_seconds: float = 15.0

    @property
    def expected_san(self) -> str:
        return f"urn:picket:node:storage:{self.node_id}"


@dataclass(frozen=True)
class VisionNode:
    base_url: str
    node_id: str
    client_cert: Path
    client_key: Path
    ca: Path
    timeout_seconds: float = 15.0

    @property
    def expected_san(self) -> str:
        return f"urn:picket:node:vision:{self.node_id}"


@dataclass(frozen=True)
class CameraConfig:
    id: str
    name: str
    restream_url: str = field(default="", repr=False)   # optional override; empty: use the storage node's relay


@dataclass(frozen=True)
class LiveConfig:
    segment_seconds: int = 2
    list_size: int = 6
    idle_stop_seconds: int = 60
    session_ttl_seconds: int = 30
    start_timeout_seconds: int = 20
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    # Camera ID -> RTSP URL of a restreamer on a vision node, used only when the storage node cannot
    # produce the stream. The hub never reads a camera directly.
    fallback_urls: dict = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class SessionConfig:
    idle_seconds: int = 12 * 3600
    absolute_seconds: int = 30 * 24 * 3600
    recent_sign_in_seconds: int = 900
    cookie_name: str = "__Host-picket-session"
    secure_cookie: bool = True


@dataclass(frozen=True)
class ArchiveConfig:
    segment_seconds: int = 300   # nominal length; only used when an interval gives no better estimate


@dataclass(frozen=True)
class ExportsConfig:
    directory: Path | None = None            # None: `exports` in the data directory
    quota_bytes: int = 10 * 1024 ** 3
    max_range_seconds: int = 3600
    retention_seconds: int = 86400


@dataclass(frozen=True)
class NodesConfig:
    poll_seconds: int = 30   # health poll interval; three missed polls make a node unreachable


@dataclass(frozen=True)
class Config:
    listen_host: str
    listen_port: int
    data_dir: Path
    public_origin: str
    extra_origins: tuple[str, ...]
    web_dist: Path | None
    trust_forwarded_for: bool
    storage: StorageNode
    vision: VisionNode | None
    cameras: tuple[CameraConfig, ...]
    live: LiveConfig
    session: SessionConfig
    archive: ArchiveConfig
    nodes: NodesConfig = NodesConfig()
    exports: ExportsConfig = ExportsConfig()

    def camera(self, camera_id: str) -> CameraConfig | None:
        for camera in self.cameras:
            if camera.id == camera_id:
                return camera
        return None

    @property
    def allowed_origins(self) -> frozenset[str]:
        return frozenset((self.public_origin, *self.extra_origins))


def _table(data: dict, name: str, allowed: set[str], required: set[str] = frozenset(), optional_table=False) -> dict:
    value = data.get(name, {} if optional_table else None)
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] is required")
    extra = set(value) - allowed
    if extra:
        raise ConfigError(f"[{name}] has unknown keys: {', '.join(sorted(extra))}")
    missing = required - set(value)
    if missing:
        raise ConfigError(f"[{name}] is missing: {', '.join(sorted(missing))}")
    return value


def _origin(text: object, name: str) -> str:
    if not isinstance(text, str):
        raise ConfigError(f"{name} must be a string")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/") \
            or parts.query or parts.fragment or parts.username:
        raise ConfigError(f"{name} must be an origin such as https://hub.example.net")
    return f"{parts.scheme}://{parts.netloc}"


def _int(value: object, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name} must be an integer from {low} to {high}")
    return value


def _path(value: object, name: str, base: Path) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{name} must be a path")
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path)


def parse(data: dict, base: Path) -> Config:
    extra = set(data) - {"listen", "data_dir", "public_origin", "extra_origins", "web_dist",
                         "trust_forwarded_for", "storage", "vision", "cameras", "live", "session", "archive", "nodes",
                         "exports"}
    if extra:
        raise ConfigError(f"unknown keys: {', '.join(sorted(extra))}")
    listen = _table(data, "listen", {"host", "port"}, {"host", "port"})
    storage = _table(data, "storage", {"base_url", "node_id", "client_cert", "client_key", "ca",
                                       "timeout_seconds"},
                     {"base_url", "node_id", "client_cert", "client_key", "ca"})
    base_url = storage["base_url"]
    parts = urlsplit(base_url) if isinstance(base_url, str) else None
    if parts is None or parts.scheme != "https" or not parts.netloc or parts.path not in ("", "/") \
            or parts.username or parts.query:
        raise ConfigError("storage.base_url must be an https URL without a path")
    if not isinstance(storage["node_id"], str) or not NODE_ID.match(storage["node_id"]):
        raise ConfigError("storage.node_id is not a valid node ID")
    node = StorageNode(
        base_url=f"{parts.scheme}://{parts.netloc}", node_id=storage["node_id"],
        client_cert=_path(storage["client_cert"], "storage.client_cert", base),
        client_key=_path(storage["client_key"], "storage.client_key", base),
        ca=_path(storage["ca"], "storage.ca", base),
        timeout_seconds=float(_int(storage.get("timeout_seconds", 15), "storage.timeout_seconds", 1, 300)))

    vision = None
    if "vision" in data:
        vision_raw = _table(data, "vision", {"base_url", "node_id", "timeout_seconds"}, {"base_url", "node_id"})
        vision_url = vision_raw["base_url"]
        vision_parts = urlsplit(vision_url) if isinstance(vision_url, str) else None
        if vision_parts is None or vision_parts.scheme != "https" or not vision_parts.netloc \
                or vision_parts.path not in ("", "/") or vision_parts.username or vision_parts.query \
                or vision_parts.fragment:
            raise ConfigError("vision.base_url must be an https URL without a path")
        if not isinstance(vision_raw["node_id"], str) or not NODE_ID.match(vision_raw["node_id"]):
            raise ConfigError("vision.node_id is not a valid node ID")
        if vision_raw["node_id"] == node.node_id:
            raise ConfigError("vision.node_id must differ from storage.node_id")
        vision = VisionNode(
            base_url=f"{vision_parts.scheme}://{vision_parts.netloc}", node_id=vision_raw["node_id"],
            client_cert=node.client_cert, client_key=node.client_key, ca=node.ca,
            timeout_seconds=float(_int(vision_raw.get("timeout_seconds", 15), "vision.timeout_seconds", 1, 300)))

    cameras_raw = data.get("cameras", [])
    if not isinstance(cameras_raw, list):
        raise ConfigError("cameras must be a list of [[cameras]] tables")
    cameras: list[CameraConfig] = []
    for entry in cameras_raw:
        if not isinstance(entry, dict) or set(entry) - {"id", "name", "restream_url"} \
                or not {"id", "name"} <= set(entry):
            raise ConfigError("each [[cameras]] entry needs id and name, and may have restream_url")
        if not isinstance(entry["id"], str) or not IDENTIFIER.match(entry["id"]):
            raise ConfigError("a camera id must be lowercase letters, digits and dashes")
        if any(c.id == entry["id"] for c in cameras):
            raise ConfigError(f"camera {entry['id']} is listed twice")
        if not isinstance(entry["name"], str) or not 0 < len(entry["name"]) <= 100:
            raise ConfigError("a camera name must be 1 to 100 characters")
        url = entry.get("restream_url", "")
        if url != "" and (not isinstance(url, str) or urlsplit(url).scheme not in ("rtsp", "rtsps")):
            raise ConfigError("a camera restream_url must be an rtsp:// URL")
        cameras.append(CameraConfig(entry["id"], entry["name"], url))

    live_raw = _table(data, "live", {"segment_seconds", "list_size", "idle_stop_seconds",
                                     "session_ttl_seconds", "start_timeout_seconds", "ffmpeg", "ffprobe",
                                     "fallback_urls"},
                      optional_table=True)
    d = LiveConfig()
    live = LiveConfig(
        segment_seconds=_int(live_raw.get("segment_seconds", d.segment_seconds), "live.segment_seconds", 1, 10),
        list_size=_int(live_raw.get("list_size", d.list_size), "live.list_size", 3, 30),
        idle_stop_seconds=_int(live_raw.get("idle_stop_seconds", d.idle_stop_seconds),
                               "live.idle_stop_seconds", 1, 3600),
        session_ttl_seconds=_int(live_raw.get("session_ttl_seconds", d.session_ttl_seconds),
                                 "live.session_ttl_seconds", 5, 600),
        start_timeout_seconds=_int(live_raw.get("start_timeout_seconds", d.start_timeout_seconds),
                                   "live.start_timeout_seconds", 2, 120),
        ffmpeg=str(live_raw.get("ffmpeg", d.ffmpeg)), ffprobe=str(live_raw.get("ffprobe", d.ffprobe)))
    fallbacks = live_raw.get("fallback_urls", {})
    if not isinstance(fallbacks, dict):
        raise ConfigError("live.fallback_urls must be a table of camera ID to rtsp:// URL")
    for camera_id, url in fallbacks.items():
        if not IDENTIFIER.match(camera_id) or not isinstance(url, str) or urlsplit(url).scheme not in ("rtsp", "rtsps"):
            raise ConfigError("live.fallback_urls maps a camera ID to an rtsp:// URL")
    live = LiveConfig(**{**live.__dict__, "fallback_urls": dict(fallbacks)})
    s_raw = _table(data, "session", {"idle_seconds", "absolute_seconds", "recent_sign_in_seconds",
                                     "secure_cookie"}, optional_table=True)
    sd = SessionConfig()
    secure = s_raw.get("secure_cookie", True)
    if not isinstance(secure, bool):
        raise ConfigError("session.secure_cookie must be true or false")
    session = SessionConfig(
        idle_seconds=_int(s_raw.get("idle_seconds", sd.idle_seconds), "session.idle_seconds", 60, 10**7),
        absolute_seconds=_int(s_raw.get("absolute_seconds", sd.absolute_seconds), "session.absolute_seconds",
                              60, 10**8),
        recent_sign_in_seconds=_int(s_raw.get("recent_sign_in_seconds", sd.recent_sign_in_seconds),
                                    "session.recent_sign_in_seconds", 10, 10**5),
        cookie_name=sd.cookie_name if secure else "picket_session", secure_cookie=secure)
    a_raw = _table(data, "archive", {"segment_seconds"}, optional_table=True)
    archive = ArchiveConfig(_int(a_raw.get("segment_seconds", 300), "archive.segment_seconds", 1, 3600))

    n_raw = _table(data, "nodes", {"poll_seconds"}, optional_table=True)
    nodes = NodesConfig(_int(n_raw.get("poll_seconds", 30), "nodes.poll_seconds", 1, 3600))

    e_raw = _table(data, "exports", {"directory", "quota_bytes", "max_range_seconds", "retention_seconds"},
                   optional_table=True)
    ed = ExportsConfig()
    exports = ExportsConfig(
        directory=_path(e_raw["directory"], "exports.directory", base) if "directory" in e_raw else None,
        quota_bytes=_int(e_raw.get("quota_bytes", ed.quota_bytes), "exports.quota_bytes", 1, 2**53),
        max_range_seconds=_int(e_raw.get("max_range_seconds", ed.max_range_seconds),
                               "exports.max_range_seconds", 60, 86400),
        retention_seconds=_int(e_raw.get("retention_seconds", ed.retention_seconds),
                               "exports.retention_seconds", 60, 604800))

    extra_origins = data.get("extra_origins", [])
    if not isinstance(extra_origins, list):
        raise ConfigError("extra_origins must be a list")
    web_dist = data.get("web_dist")
    trust = data.get("trust_forwarded_for", False)
    if not isinstance(trust, bool):
        raise ConfigError("trust_forwarded_for must be true or false")
    host = listen["host"]
    if not isinstance(host, str) or not host:
        raise ConfigError("listen.host must be an address")
    return Config(
        listen_host=host, listen_port=_int(listen["port"], "listen.port", 1, 65535),
        data_dir=_path(data.get("data_dir"), "data_dir", base),
        public_origin=_origin(data.get("public_origin"), "public_origin"),
        extra_origins=tuple(_origin(o, "extra_origins") for o in extra_origins),
        web_dist=_path(web_dist, "web_dist", base) if web_dist else None,
        trust_forwarded_for=trust, storage=node, cameras=tuple(cameras), live=live, session=session,
        archive=archive, nodes=nodes, vision=vision, exports=exports)


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {type(exc).__name__}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc
    return parse(data, path.resolve().parent)
