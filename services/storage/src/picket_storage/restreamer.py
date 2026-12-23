"""The storage-local restreamer: protected go2rtc configuration and child supervision.

The restreamer registers the configured main and sub profiles for each camera. The
24/7 recorder reads the configured recording profile; HD live shares the main source,
and SD live combines sub-profile video with AAC audio from main. Readers share each
named source, so another reader does not add a camera session.

Credentials stay out of process arguments, logs and exceptions:

* the child is started as ``<binary> -config <file>`` and nothing else;
* the file lives in the state directory with mode 0600 and holds the only copy of the
  camera URLs with credentials; it is written again at every start and removed on stop;
* the child's stderr is read here, redacted and kept as one short line;
* errors name the camera or credential file, never its content.

A credential file holds one line, ``user:password``, split at the first colon.

RTSP binds 127.0.0.1 only, and WebRTC and SRTP are switched off. The control API listens on
no TCP port. When the service gives an ``api_socket``, go2rtc serves its API on that Unix
socket, in a directory only the service user can enter (ADR-0029). The node uses it for two
things: adding, replacing and removing one camera's stream without restarting the process,
and reading a stream as fragmented MP4 for the hub's live relay (live_relay.py). Without
a socket (or when its path is too long for the kernel) the API stays off, a stream change
restarts the process as before, and the live relay is unavailable. Loopback RTSP does not
stop another local user from reading a stream; ADR-0008 and the storage design leave local
consumer isolation to the host unit and its user.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlencode

from .config import Camera, find_credential

CONFIG_NAME = "restreamer.yaml"
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 30.0
STABLE_AFTER_S = 10.0
CAMERA_RTSP_PORT = 554
MAX_ERROR_CHARS = 200
API_TIMEOUT_S = 5.0
MAX_SOCKET_PATH_BYTES = 100   # sun_path holds 108 bytes on Linux; keep a margin
USERINFO = re.compile(r"//[^/@\s]*@")


class RestreamerError(RuntimeError):
    """Configuration could not be built. The message never contains credential content."""


def _digest(url: str | list[str]) -> str:
    """Compare sources without keeping their credentials around."""
    value = url if isinstance(url, str) else json.dumps(url, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def stream_name(camera: Camera) -> str:
    """Stream name served on the loopback listener: ``<id>_main`` or ``<id>_sub``."""
    return f"{camera.id}_{'main' if camera.is_main else 'sub'}"


def live_stream_name(camera: Camera, profile: str) -> str:
    """The hub live pool name for an explicit SD or HD profile."""
    if profile == "hd":
        return stream_name(replace(camera, profile="main"))
    if profile == "sd":
        return f"{camera.id}_live_sd"
    raise RestreamerError("live profile must be sd or hd")


def camera_stream_path(camera: Camera) -> str:
    """RTSP path of the camera's configured profile on the camera.

    The camera's ``main_path`` (primary profile) or ``sub_path`` (secondary profile) from the
    configuration when set; otherwise the path the supported vendor uses for its two profiles.

    TODO(M1.10): fill the two paths from the stream URI probed through ONVIF (``cameras add``
    could write them) instead of asking the operator.
    """
    if camera.is_main:
        return camera.main_path or "/onvif1"
    return camera.sub_path or "/onvif2"


def read_credential(credentials_dir, camera: Camera) -> tuple[str, str]:
    """``credentials_dir`` is one directory or a sequence searched in order."""
    folders = [credentials_dir] if isinstance(credentials_dir, (str, Path)) else list(credentials_dir)
    path = find_credential(folders, camera.credential) or Path(folders[0] if folders else ".") / camera.credential
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise RestreamerError(f"credential file {camera.credential} for {camera.id} is unreadable") from None
    user, sep, password = text.partition(":")
    if not sep or not user or not password or "\n" in text or "\r" in text:
        raise RestreamerError(f"credential file {camera.credential} for {camera.id} is not 'user:password'")
    return user, password


def camera_url(camera: Camera, user: str, password: str) -> str:
    host = camera.onvif.rsplit(":", 1)[0]
    return (f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{CAMERA_RTSP_PORT}"
            f"{camera_stream_path(camera)}")


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket, for the restreamer's control API."""

    def __init__(self, path: str | Path, timeout: float = API_TIMEOUT_S) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = str(path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


def render_config(port: int, streams: dict[str, str | list[str]], api_socket: Path | str | None = None) -> str:
    """go2rtc YAML. Values are JSON strings, which are valid YAML scalars."""
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise RestreamerError("restream port must be between 1 and 65535")
    lines = [
        "# generated by picket-storage; holds camera credentials, mode 0600",
        "api:", '  listen: ""',
    ]
    if api_socket is not None:
        lines.append(f"  unix_listen: {json.dumps(str(api_socket))}")
    lines += [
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
        api_socket: Path | None = None,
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
        self._reload = False
        self._wake = threading.Event()
        self._sync_lock = threading.Lock()
        self._applied: dict[str, str] = {}   # stream name -> digest of source(s) the child runs with
        # The control API is used only on a socket the kernel can address; otherwise a stream
        # change restarts the child.
        self.api_socket: Path | None = None
        if api_socket is not None and len(str(api_socket).encode()) <= MAX_SOCKET_PATH_BYTES:
            self.api_socket = Path(api_socket)

    # -- configuration --------------------------------------------------------------------

    def build_config(self) -> str:
        """Read the credentials and render the configuration. A camera whose credential
        cannot be read is left out and reported; the others still get a stream."""
        streams = self._collect()
        with self._sync_lock:
            self._applied = {name: _digest(url) for name, url in streams.items()}
        return render_config(self.port, streams, self.api_socket)

    def _collect(self) -> dict[str, str | list[str]]:
        """Stream name to source URL (credentials included) for the cameras that can be
        restreamed now. Raises RestreamerError when none can."""
        streams: dict[str, str | list[str]] = {}
        secrets: list[str] = []
        problems: list[str] = []
        for camera in self.cameras:
            try:
                if self.credentials_dir is None:
                    raise RestreamerError(f"no credentials directory for {camera.id}")
                user, password = read_credential(self.credentials_dir, camera)
            except RestreamerError as exc:
                problems.append(str(exc))
                continue
            # Separate sources let live use main while 24/7 keeps its configured profile.
            # go2rtc opens them on demand and shares each source among local readers.
            for profile in ("main", "sub"):
                source = replace(camera, profile=profile)
                streams[stream_name(source)] = camera_url(source, user, password)
            # The main stream carries G.711 sound, which an MP4 cannot hold, so the readers of
            # the main name get its video as it is and its sound encoded to AAC. The camera
            # address with its login stays in the raw stream only; the encoder reads a loopback
            # address, so no credential reaches a process argument. The encoder reads the sound
            # alone: when it also copied the video, it held the sound back until the video caught
            # up, by several seconds when the camera's tracks started apart, for as long as it ran.
            main = replace(camera, profile="main")
            raw = f"{stream_name(main)}_raw"
            streams[raw] = camera_url(main, user, password)
            streams[stream_name(main)] = [
                f"rtsp://127.0.0.1:{self.port}/{raw}?video=h264,h265",
                f"ffmpeg:rtsp://127.0.0.1:{self.port}/{raw}?audio#audio=aac#raw=-ar 48000 -ac 1",
            ]
            sub = replace(camera, profile="sub")
            streams[live_stream_name(camera, "sd")] = [
                f"rtsp://127.0.0.1:{self.port}/{stream_name(sub)}?video=h264,h265",
                f"rtsp://127.0.0.1:{self.port}/{stream_name(main)}?audio=aac",
            ]
            secrets += [password, quote(password, safe=""), user, quote(user, safe="")]
        with self._lock:
            self._secrets = [s for s in set(secrets) if len(s) >= 3]
            if problems:
                self._last_error = "; ".join(problems)[:MAX_ERROR_CHARS]
        if not streams:
            raise RestreamerError("; ".join(problems) or "no cameras configured")
        return streams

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
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=timeout + 5)
        self.config_path.unlink(missing_ok=True)

    def reconfigure(self, cameras) -> bool:
        """Use a new camera list. Returns True when the child had to restart.

        With the control API available, only the streams that were added, replaced or removed
        change, and every other stream keeps running (ADR-0029). Without it, or when a call
        fails, the child restarts with a new configuration file and every loopback stream drops
        for a few seconds (ADR-0028). A reload is not counted as a failure and waits no backoff."""
        with self._lock:
            self.cameras = tuple(cameras)
        if self._sync_through_api():
            return False
        with self._lock:
            self._reload = True
            proc = self._proc
        self._wake.set()
        if self._thread is None:
            self.start()
            return True
        if proc is not None:
            self._terminate(proc)
        return True

    # -- control API -----------------------------------------------------------------------

    def _api(self, method: str, path: str, query: dict[str, str | list[str]]) -> bytes:
        assert self.api_socket is not None
        connection = UnixHTTPConnection(self.api_socket)
        try:
            connection.request(method, f"{path}?{urlencode(query, doseq=True, quote_via=quote)}" if query else path)
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise RestreamerError(f"the restreamer's control API answered {response.status}")
            return data
        except (OSError, http.client.HTTPException):
            raise RestreamerError("the restreamer's control API did not answer") from None
        finally:
            connection.close()

    @property
    def api_ready(self) -> bool:
        """The child runs and its control API answers."""
        if self.api_socket is None or not self._running or self._proc is None:
            return False
        try:
            self._api("GET", "/api/streams", {})
        except RestreamerError:
            return False
        return True

    def _sync_through_api(self) -> bool:
        """Bring the running child to ``self.cameras`` by adding, replacing and removing
        streams. False when the API cannot be used, in which case nothing is assumed changed
        and the caller restarts the child."""
        if self.api_socket is None or self._thread is None or not self.api_ready:
            return False
        try:
            try:
                wanted = self._collect() if self.cameras else {}
            except RestreamerError:
                wanted = {}   # no camera can be restreamed now (its credential is unreadable)
            with self._sync_lock:
                current = dict(self._applied)
                digests = {name: _digest(url) for name, url in wanted.items()}
                for name in sorted(set(current) - set(wanted)):
                    self._api("DELETE", "/api/streams", {"src": name})
                    current.pop(name, None)
                for name, url in sorted(wanted.items()):
                    if current.get(name) != digests[name]:
                        self._api("PUT", "/api/streams", {"name": name, "src": url})
                        current[name] = digests[name]
                self._applied = current
            return True
        except RestreamerError as exc:
            with self._lock:
                self._last_error = str(exc)[:MAX_ERROR_CHARS]
            return False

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

    def _prepare_socket(self) -> None:
        """A private directory for the API socket, and no stale socket file in it."""
        if self.api_socket is None:
            return
        folder = self.api_socket.parent
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        self.api_socket.unlink(missing_ok=True)

    def _supervise(self) -> None:
        backoff = self.backoff_start
        while not self._stop.is_set():
            if not self.cameras:   # nothing to restream is not a failure: wait for a camera
                with self._lock:
                    self._running = False
                    self._down_since = None
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            try:
                self._prepare_socket()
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
            with self._lock:
                reload, self._reload = self._reload, False
            if reload:
                backoff = self.backoff_start
                continue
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
