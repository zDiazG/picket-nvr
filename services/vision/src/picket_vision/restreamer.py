"""The vision-local restreamer: protected go2rtc configuration and child supervision.

The restreamer is the only consumer of each camera's selected profile on the vision host
(ADR-0008). Capture, live view and detection read its loopback output, so adding a reader
never adds a camera session. Copied and adapted from the storage node's restreamer.

Credentials stay out of process arguments, logs and exceptions:

* the child is started as ``<binary> -config <file>`` and nothing else;
* the file lives in the state directory with mode 0600 and holds the only copy of the
  camera URLs with credentials; it is written again at every start and removed on stop;
* the child's stderr is read here, redacted and kept as one short line;
* errors name the camera or credential file, never its content.

A credential file holds one line, ``user:password``, split at the first colon.

The RTSP listener and nothing else is enabled: the go2rtc API, WebRTC and SRTP listeners
are switched off, and RTSP binds 127.0.0.1 only. Loopback does not stop another local
user from reading a stream; ADR-0008 and the storage design leave local consumer
isolation to the host unit and its user.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

from .config import Camera

CONFIG_NAME = "restreamer.yaml"
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 30.0
STABLE_AFTER_S = 10.0
CAMERA_RTSP_PORT = 554
MAX_ERROR_CHARS = 200
USERINFO = re.compile(r"//[^/@\s]*@")


class RestreamerError(RuntimeError):
    """Configuration could not be built. The message never contains credential content."""


def stream_name(camera: Camera) -> str:
    """Stream name served on the loopback listener: the camera's configured source name."""
    return camera.restreamer_source


def raw_stream_name(camera: Camera, profile: str) -> str:
    """Derived loopback name for one unmodified camera profile."""
    if profile not in ("main", "sub"):
        raise RestreamerError("camera profile must be main or sub")
    return f"{camera.id}_{profile}_raw"


def camera_stream_path(camera: Camera) -> str:
    """RTSP path of the camera's configured profile on the camera.

    TODO(M2.8): replace with the stream URI probed through ONVIF. Until then these are the
    paths the supported vendor uses for its main and sub profiles.
    """
    return {"main": "/onvif1", "sub": "/onvif2"}[camera.profile]


def read_credential(credentials_dir: Path, camera: Camera) -> tuple[str, str]:
    path = credentials_dir / camera.credential
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise RestreamerError(f"credential file {camera.credential} for {camera.id} is unreadable") from None
    user, sep, password = text.partition(":")
    if not sep or not user or not password or "\n" in text or "\r" in text:
        raise RestreamerError(f"credential file {camera.credential} for {camera.id} is not 'user:password'")
    return user, password


HOST = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\])$")
SOURCE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def camera_url(camera: Camera, user: str, password: str) -> str:
    """The only kind of source this module emits: rtsp to the camera's host, port 554.

    The host comes from the ONVIF address and must be a name, an IPv4 address or a bracketed
    IPv6 address. Anything else (a scheme, a path, a shell-like token) is refused, so a
    configuration cannot make the restreamer run a command or read a file."""
    host = camera.onvif.rsplit(":", 1)[0]
    if not HOST.match(host):
        raise RestreamerError(f"camera {camera.id} has an address the restreamer refuses")
    return (f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{CAMERA_RTSP_PORT}"
            f"{camera_stream_path(camera)}")


def render_config(port: int, streams: dict[str, str | list[str]]) -> str:
    """go2rtc YAML. Values are JSON strings, which are valid YAML scalars.

    Direct inputs must be camera RTSP URLs. Joined inputs may use only the fixed loopback
    video and audio forms built below; arbitrary go2rtc source prefixes are refused.
    """
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise RestreamerError("restream port must be between 1 and 65535")
    for name, url in streams.items():
        if not SOURCE.match(name):
            raise RestreamerError("a stream name is not a plain source name")
        if isinstance(url, str):
            try:
                parsed = urlsplit(url)
                host = f"[{parsed.hostname}]" if parsed.hostname and ":" in parsed.hostname else parsed.hostname
                safe_camera_source = (parsed.scheme == "rtsp" and parsed.hostname is not None
                                      and host is not None and HOST.fullmatch(host) is not None
                                      and parsed.port == CAMERA_RTSP_PORT and parsed.username and parsed.password
                                      and parsed.path in ("/onvif1", "/onvif2")
                                      and not parsed.query and not parsed.fragment)
            except ValueError:
                safe_camera_source = False
            if not safe_camera_source or any(c in url for c in "\r\n\x00"):
                raise RestreamerError(f"stream {name} is not a camera RTSP source")
            continue
        if not isinstance(url, list) or len(url) != 2:
            raise RestreamerError(f"stream {name} is not a configured camera source")
        video, audio = url
        if not isinstance(video, str) or not isinstance(audio, str):
            raise RestreamerError(f"stream {name} is not a configured joined source")
        video_match = re.fullmatch(
            rf"rtsp://127\.0\.0\.1:{port}/([a-z0-9][a-z0-9_-]{{0,62}}_sub_raw)\?video=h264,h265", video)
        audio_match = re.fullmatch(
            rf"ffmpeg:rtsp://127\.0\.0\.1:{port}/([a-z0-9][a-z0-9_-]{{0,62}}_main_raw)"
            r"\?audio#audio=aac#raw=-ar 48000 -ac 1", audio)
        if (video_match is None or audio_match is None or not isinstance(streams.get(video_match.group(1)), str)
                or not isinstance(streams.get(audio_match.group(1)), str) or name == video_match.group(1)
                or name == audio_match.group(1)):
            raise RestreamerError(f"stream {name} is not a configured joined source")
    lines = [
        "# generated by picket-vision; holds camera credentials, mode 0600",
        "api:", '  listen: ""',
        "webrtc:", '  listen: ""',
        "srtp:", '  listen: ""',
        "rtsp:", f'  listen: "127.0.0.1:{port}"',
        "log:", "  level: warn",
        "streams:",
    ]
    for name, url in sorted(streams.items()):
        lines.append(f"  {name}: {json.dumps(url)}")
    return "\n".join(lines) + "\n"


def write_private(path: Path, text: str) -> None:
    """Write with mode 0600 from the first byte, then replace atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


class Restreamer:
    def __init__(
        self,
        *,
        binary: str,
        state_dir: Path,
        cameras: tuple[Camera, ...] | list[Camera],
        credentials_dir: Path | None,
        port: int = 8554,
        backoff_start: float = BACKOFF_START_S,
        backoff_max: float = BACKOFF_MAX_S,
        stable_after: float = STABLE_AFTER_S,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.binary = binary
        self.state_dir = state_dir
        self.cameras = tuple(cameras)
        self.credentials_dir = credentials_dir
        self.port = port
        self.backoff_start = backoff_start
        self.backoff_max = backoff_max
        self.stable_after = stable_after
        self.clock = clock
        self.config_path = state_dir / CONFIG_NAME
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._running = False
        self._restarts = 0
        self._last_error = ""
        self._down_since: datetime | None = None
        self._secrets: list[str] = []

    # -- configuration --------------------------------------------------------------------

    def build_config(self) -> str:
        """Read the credentials and render the configuration. A camera whose credential
        cannot be read is left out and reported; the others still get a stream."""
        streams: dict[str, str | list[str]] = {}
        secrets: list[str] = []
        problems: list[str] = []
        configured_names = {stream_name(camera) for camera in self.cameras}
        raw_names = {raw_stream_name(camera, profile) for camera in self.cameras if camera.profile == "sub"
                     for profile in ("main", "sub")}
        if configured_names & raw_names:
            raise RestreamerError("a configured restream source collides with a derived profile source")
        for camera in self.cameras:
            try:
                if self.credentials_dir is None:
                    raise RestreamerError(f"no credentials directory for {camera.id}")
                user, password = read_credential(self.credentials_dir, camera)
            except RestreamerError as exc:
                problems.append(str(exc))
                continue
            try:
                configured = stream_name(camera)
                if camera.profile == "main":
                    streams[configured] = camera_url(camera, user, password)
                else:
                    raw_sub = raw_stream_name(camera, "sub")
                    raw_main = raw_stream_name(camera, "main")
                    if raw_sub in streams or raw_main in streams or raw_sub == configured or raw_main == configured:
                        raise RestreamerError(f"camera {camera.id} has colliding restream source names")
                    streams[raw_sub] = camera_url(camera, user, password)
                    main = replace(camera, profile="main")
                    streams[raw_main] = camera_url(main, user, password)
                    streams[configured] = [
                        f"rtsp://127.0.0.1:{self.port}/{raw_sub}?video=h264,h265",
                        f"ffmpeg:rtsp://127.0.0.1:{self.port}/{raw_main}?audio#audio=aac#raw=-ar 48000 -ac 1",
                    ]
            except RestreamerError as exc:
                problems.append(str(exc))
                for name in (stream_name(camera), raw_stream_name(camera, "sub"),
                             raw_stream_name(camera, "main")):
                    streams.pop(name, None)
                continue
            secrets += [password, quote(password, safe=""), user, quote(user, safe="")]
        with self._lock:
            self._secrets = [s for s in set(secrets) if len(s) >= 3]
            if problems:
                self._last_error = "; ".join(problems)[:MAX_ERROR_CHARS]
        if not streams:
            raise RestreamerError("; ".join(problems) or "no cameras configured")
        return render_config(self.port, streams)

    def _redact(self, text: str) -> str:
        with self._lock:
            secrets = list(self._secrets)
        for secret in secrets:
            text = text.replace(secret, "***")
        return USERINFO.sub("//***@", text)[:MAX_ERROR_CHARS]

    # -- supervision ----------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("the restreamer is already started")
        self._stop.clear()
        self._down_since = self.clock()
        self._thread = threading.Thread(target=self._supervise, name="restreamer", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 15.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=timeout + 5)
        self.config_path.unlink(missing_ok=True)

    def state(self) -> dict:
        with self._lock:
            down = self._down_since
            return {
                "running": self._running,
                "restarts": self._restarts,
                "last_error": self._last_error,
                "down_since_utc": down.isoformat() if down else "",
            }

    @property
    def down_since(self) -> datetime | None:
        """When the restreamer last stopped being healthy; None while it is up. It counts as
        up only after the child has run for ``stable_after`` seconds."""
        with self._lock:
            return self._down_since

    def _fail(self, message: str) -> None:
        with self._lock:
            self._last_error = message[:MAX_ERROR_CHARS]
            self._running = False
            if self._down_since is None:
                self._down_since = self.clock()

    def _supervise(self) -> None:
        backoff = self.backoff_start
        while not self._stop.is_set():
            try:
                write_private(self.config_path, self.build_config())
            except (RestreamerError, OSError) as exc:
                self._fail(str(exc) if isinstance(exc, RestreamerError) else f"cannot write configuration ({type(exc).__name__})")
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)
                continue
            try:
                proc = subprocess.Popen(
                    [self.binary, "-config", str(self.config_path)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    start_new_session=True)
            except OSError as exc:
                self._fail(f"cannot start the restreamer ({type(exc).__name__})")
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)
                continue
            lines: list[str] = []
            reader = threading.Thread(target=self._drain, args=(proc, lines), daemon=True)
            reader.start()
            with self._lock:
                self._proc = proc
                self._running = True
            began = time.monotonic()
            healthy = False
            while proc.poll() is None and not self._stop.wait(0.1):
                if not healthy and time.monotonic() - began >= self.stable_after:
                    healthy = True
                    backoff = self.backoff_start
                    with self._lock:
                        self._down_since = None
            self._terminate(proc)
            reader.join(timeout=5)
            if proc.stderr is not None:
                proc.stderr.close()
            with self._lock:
                self._proc = None
            if self._stop.is_set():
                with self._lock:
                    self._running = False
                return
            tail = self._redact(lines[-1]) if lines else ""
            with self._lock:
                self._restarts += 1
            self._fail(f"exited with {proc.returncode}" + (f": {tail}" if tail else ""))
            self._stop.wait(backoff)
            backoff = min(backoff * 2, self.backoff_max)

    @staticmethod
    def _drain(proc: subprocess.Popen, lines: list[str]) -> None:
        assert proc.stderr is not None
        try:
            for raw in proc.stderr:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    lines.append(text)
                    del lines[:-5]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        """Stop the child and its group; TERM first, KILL if it does not leave."""
        if proc.poll() is not None:
            return
        for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 10)):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue
