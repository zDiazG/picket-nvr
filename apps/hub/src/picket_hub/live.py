"""Live view compatibility HLS: one FFmpeg per camera turns the shared SD profile into fMP4 HLS.

Where the restream comes from, in this order (ADR-0029):

  1. `restream_url` of the camera in the configuration: an RTSP restreamer on the same host, an
     override for staging.
  2. The storage node: `GET /v1/cameras/{id}/live` over mutual TLS. The hub reads the response
     itself, so it checks the node's identity (the URI SAN), and pipes the bytes to FFmpeg's stdin.
     FFmpeg never opens a network connection, and the hub holds no camera credential.
  3. When the node is unreachable, `live.fallback_urls` of the camera: an RTSP restreamer on a
     vision node. A reachable node that refuses a relay request does not trigger this fallback.
     The hub never contacts the camera itself.

The choice is made again each time FFmpeg starts, so a stream moves back to the node on the next
restart after it recovers.

The stream is shared by every viewer. It starts when a live session is created and stops
`idle_stop_seconds` after the last session ended or went quiet. Video is copied as is. The storage
node's SD profile carries AAC audio, which FFmpeg copies into HLS. A direct RTSP override encodes
its audio as AAC because the camera may send G.711.
Files live in a per-camera directory under the data directory and are served only through the
session-checked route, by fixed name pattern, never from request input.
"""

from __future__ import annotations

import asyncio
import contextlib
import httpx
import logging
import re
import shutil
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import CameraConfig, LiveConfig
from .live_feed import FeedInput, FeedSet, FeedUnavailable
from .storage_client import StorageRefused, StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub.live")

FILE_NAME = re.compile(r"^(index\.m3u8|init\.mp4|seg[0-9]{1,9}\.m4s)$")
STREAM_NAME = "live.mp4"       # the low-latency stream of a session, served by `fragments`
TOUCH_SECONDS = 5.0            # how often a playing viewer renews its session
REAUTH_SECONDS = 30.0          # how often an open stream asks again whether its viewer may still watch
RESTART_BACKOFF = 5.0
STILL_TTL = 5.0
MAX_SESSIONS_PER_USER = 32   # a grid of cameras in a few tabs; more is a runaway client


class LiveUnavailable(Exception):
    """The camera stream cannot be produced right now."""


class TooManySessions(Exception):
    """The user already holds the most live sessions one account may have."""


class CodecUnsupported(Exception):
    def __init__(self, codec: str) -> None:
        super().__init__(codec)
        self.codec = codec


@dataclass
class Source:
    """What FFmpeg reads: input arguments, and a node response to pipe into stdin when there is one."""
    kind: str                          # override, node or fallback
    args: list
    response: httpx.Response | None = None
    url: str = ""
    degraded_reason: str | None = None


class ProcessResponse:
    """An asynchronous byte source backed by the shared FFmpeg reader for one RTSP profile."""
    def __init__(self, process: asyncio.subprocess.Process, *, degraded_reason: str | None = None) -> None:
        self.process = process
        self.degraded_reason = degraded_reason

    async def aiter_raw(self):
        assert self.process.stdout is not None
        while chunk := await self.process.stdout.read(64 * 1024):
            yield chunk

    async def aclose(self) -> None:
        if self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()


@dataclass
class LiveSession:
    id: str
    camera_id: str
    user_id: str
    codec: str
    last_seen: float
    profile_preference: str = "auto"


@dataclass
class Stream:
    camera: CameraConfig
    directory: Path
    process: asyncio.subprocess.Process | None = None
    codec: str | None = None
    last_activity: float = 0.0
    last_start: float = 0.0
    stderr_tail: deque = field(default_factory=lambda: deque(maxlen=12))
    drain: asyncio.Task | None = None
    pump: asyncio.Task | None = None
    source_url: str = ""
    source_kind: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None


class LiveManager:
    def __init__(self, root: Path, resolve, storage, config: LiveConfig, clock=time.monotonic) -> None:
        """`resolve(camera_id)` returns the CameraConfig or None; `storage` is the StorageClient."""
        self.root = root
        self.resolve = resolve
        self.storage = storage
        self.config = config
        self.clock = clock
        self.streams: dict[str, Stream] = {}
        self.sessions: dict[str, LiveSession] = {}
        self._reaper: asyncio.Task | None = None
        self._stills: dict[tuple[str, int], tuple[float, bytes]] = {}
        self._still_gate = asyncio.Semaphore(2)
        self.feeds = FeedSet(self.open_feed, config.start_timeout_seconds, config.idle_stop_seconds)

    async def open_feed(self, camera_id: str, profile: str):
        camera = await asyncio.to_thread(self.resolve, camera_id)
        if camera is None:
            # Existing sessions are already authorized. Keep their relay path usable while a
            # configuration refresh is removing the camera from the local inventory.
            return FeedInput(await self.storage.open_live(camera_id, profile))
        try:
            source = await self.open_source(camera, profile=profile)
        except LiveUnavailable as exc:
            raise FeedUnavailable(str(exc)) from None
        if source.response is not None:
            return FeedInput(source.response, degraded_reason=source.degraded_reason)
        audio = ["-c:a", "copy"] if source.kind == "node" else ["-c:a", "aac", "-ar", "48000", "-ac", "1"]
        command = [self.config.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", *source.args,
                   "-map", "0:v:0", "-c:v", "copy", "-map", "0:a:0?", *audio,
                   "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as exc:
            reason = "storage_down_budget_exhausted" if source.kind == "fallback" \
                else "ffmpeg could not start the shared live profile"
            raise FeedUnavailable(reason) from exc
        return FeedInput(ProcessResponse(process, degraded_reason=source.degraded_reason),
                         source="hub_direct", degraded_reason=source.degraded_reason,
                         failure_reason="storage_down_budget_exhausted" if source.kind == "fallback" else None)

    def stream_for(self, camera: CameraConfig) -> Stream:
        stream = self.streams.get(camera.id)
        if stream is None:
            stream = self.streams[camera.id] = Stream(camera, self.root / camera.id)
        return stream

    async def forget(self, camera_id: str) -> None:
        """A camera was removed: end its sessions and stream and drop its files."""
        for key in [k for k, s in self.sessions.items() if s.camera_id == camera_id]:
            self.sessions.pop(key, None)
        await self.feeds.forget(camera_id)
        stream = self.streams.pop(camera_id, None)
        if stream is not None:
            async with stream.lock:
                await self._stop(stream)
            shutil.rmtree(stream.directory, ignore_errors=True)
        for key in [k for k in self._stills if k[0] == camera_id]:
            del self._stills[key]

    # -- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)   # leftovers of a previous run
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._reaper = asyncio.create_task(self._reap_forever(), name="live-reaper")

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
        await self.feeds.close()
        for stream in list(self.streams.values()):
            await self._stop(stream)
        shutil.rmtree(self.root, ignore_errors=True)

    # -- ffmpeg ------------------------------------------------------------------------------
    def _command(self, stream: Stream, source: Source) -> list[str]:
        d = stream.directory
        audio = ["-c:a", "copy"] if source.kind == "node" else ["-c:a", "aac", "-ar", "48000", "-ac", "1"]
        return [self.config.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin",
                *source.args, "-map", "0:v:0", "-c:v", "copy", "-map", "0:a:0?", *audio,
                "-f", "hls", "-hls_time", str(self.config.segment_seconds),
                "-hls_list_size", str(self.config.list_size), "-hls_segment_type", "fmp4",
                "-hls_fmp4_init_filename", "init.mp4",
                "-hls_flags", "delete_segments+independent_segments+omit_endlist+temp_file",
                "-hls_delete_threshold", "2",
                "-hls_segment_filename", str(d / "seg%d.m4s"), str(d / "index.m3u8")]

    @staticmethod
    def _rtsp(url: str, timeout_us: int) -> list:
        return ["-rtsp_transport", "tcp", "-timeout", str(timeout_us), "-i", url]

    async def open_source(self, camera: CameraConfig, timeout_us: int = 15_000_000,
                          profile: str = "sd") -> Source:
        """Choose where FFmpeg reads from. Raises LiveUnavailable when there is no source."""
        if camera.restream_url:
            return Source("override", self._rtsp(camera.restream_url, timeout_us), url=camera.restream_url)
        fallback = self.config.fallback_urls.get(camera.id, "")
        try:
            response = await self.storage.open_live(camera.id, profile)
            return Source("node", ["-f", "mp4", "-i", "pipe:0"], response)
        except StorageRefused as exc:
            raise LiveUnavailable(f"the storage node was refused ({type(exc).__name__})") from None
        except StorageUnavailable as exc:
            reason = f"the storage node is unreachable ({type(exc).__name__})"
        except StorageStatus as exc:
            if exc.status != 503 or exc.code != "node_unreachable":
                raise LiveUnavailable(f"the storage node refused the stream ({exc.status} {exc.code})") from None
            reason = f"the storage node is unreachable ({exc.status} {exc.code})"
        if not fallback:
            raise LiveUnavailable(reason)
        log.warning("live camera=%s: %s; using the fallback restreamer", camera.id, reason)
        degraded_reason = "storage_unreachable"
        return Source("fallback", self._rtsp(fallback, timeout_us), url=fallback,
                      degraded_reason=degraded_reason)

    async def _pump(self, response: httpx.Response, process: asyncio.subprocess.Process) -> None:
        """Copy the node's stream into FFmpeg's stdin until either side ends."""
        assert process.stdin is not None
        try:
            async for chunk in response.aiter_raw():
                process.stdin.write(chunk)
                await process.stdin.drain()
        except (httpx.HTTPError, OSError, ConnectionError):
            pass   # the node stopped, or FFmpeg left; either way the input ends here
        finally:
            with contextlib.suppress(Exception):
                process.stdin.close()
            with contextlib.suppress(Exception):
                await response.aclose()

    async def _spawn(self, stream: Stream) -> None:
        shutil.rmtree(stream.directory, ignore_errors=True)
        stream.directory.mkdir(parents=True, exist_ok=True)
        stream.codec = None
        stream.stderr_tail.clear()
        source = await self.open_source(stream.camera)
        try:
            stream.process = await asyncio.create_subprocess_exec(
                *self._command(stream, source),
                stdin=asyncio.subprocess.PIPE if source.response is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        except OSError as exc:
            if source.response is not None:
                await source.response.aclose()
            raise LiveUnavailable("ffmpeg could not start") from exc
        stream.last_start = self.clock()
        stream.source_url, stream.source_kind = source.url, source.kind
        if source.response is not None:
            stream.pump = asyncio.create_task(self._pump(source.response, stream.process))
        stream.drain = asyncio.create_task(self._drain(stream, stream.process))
        log.info("live stream started camera=%s source=%s", stream.camera.id, source.kind)

    async def _drain(self, stream: Stream, process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        url = stream.source_url
        async for raw in process.stderr:
            line = raw.decode("utf-8", "replace").strip()
            stream.stderr_tail.append((line.replace(url, "<restream>") if url else line)[:300])
        await process.wait()
        if process.returncode not in (0, -15, None) and stream is not None:
            log.warning("live stream ended camera=%s code=%s last=%s", stream.camera.id, process.returncode,
                        list(stream.stderr_tail)[-3:])

    async def _stop(self, stream: Stream) -> None:
        process, stream.process = stream.process, None
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
            log.info("live stream stopped camera=%s", stream.camera.id)
        if stream.pump:
            stream.pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stream.pump
            stream.pump = None
        if stream.drain:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(stream.drain, 2)
            stream.drain = None
        stream.codec = None

    async def _ready(self, stream: Stream) -> None:
        """Wait for the first segment, then read the codec of the stream."""
        deadline = self.clock() + self.config.start_timeout_seconds
        playlist, init = stream.directory / "index.m3u8", stream.directory / "init.mp4"
        while self.clock() < deadline:
            if not stream.running:
                raise LiveUnavailable("the camera stream ended: " + "; ".join(list(stream.stderr_tail)[-2:]))
            with contextlib.suppress(OSError):
                if init.exists() and "#EXTINF" in playlist.read_text(encoding="ascii", errors="replace"):
                    break
            await asyncio.sleep(0.2)
        else:
            raise LiveUnavailable("no video from the camera in time")
        if stream.codec is None:
            stream.codec = await self._probe_codec(init)

    async def _probe_codec(self, init: Path) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                self.config.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=codec_name", "-of", "csv=p=0", str(init), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(process.communicate(), 15)
        except (OSError, asyncio.TimeoutError) as exc:
            raise LiveUnavailable("the stream could not be inspected") from exc
        codec = out.decode().strip().split(",")[0].lower()
        if not re.fullmatch(r"[a-z0-9]{2,16}", codec):
            raise LiveUnavailable("the stream has no video codec")
        return codec

    async def _probe_feed_codec(self, init: bytes) -> str:
        path = self.root / f".probe-{uuid.uuid4().hex}.mp4"
        try:
            await asyncio.to_thread(path.write_bytes, init)
            return await self._probe_codec(path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    async def ensure_hls(self, camera_id: str) -> Stream:
        """Start the SD HLS compatibility packager only when a browser asks for HLS."""
        camera = await asyncio.to_thread(self.resolve, camera_id)
        if camera is None:
            raise LookupError(camera_id)
        stream = self.stream_for(camera)
        async with stream.lock:
            stream.last_activity = self.clock()
            if not stream.running:
                await self._stop(stream)
                await self._spawn(stream)
            await self._ready(stream)
        return stream

    @staticmethod
    def valid_file_name(name: str) -> bool:
        return bool(FILE_NAME.match(name))

    # -- sessions ----------------------------------------------------------------------------
    async def create_session(self, camera_id: str, user_id: str, session_id: str,
                             accepted: list[str], profile_preference: str = "auto") -> tuple[LiveSession, bool]:
        """Returns (session, created). Raises LiveUnavailable, CodecUnsupported or PermissionError."""
        existing = self.sessions.get(session_id)
        if existing is not None:
            if existing.camera_id != camera_id or existing.user_id != user_id:
                raise PermissionError("the session ID belongs to another session")
            self.touch(existing.id)
            return existing, False
        camera = await asyncio.to_thread(self.resolve, camera_id)
        if camera is None:
            raise LookupError(camera_id)
        if sum(1 for s in self.sessions.values() if s.user_id == user_id) >= MAX_SESSIONS_PER_USER:
            raise TooManySessions(user_id)
        try:
            feed, sub = await self.feeds.subscribe(camera_id, "sd")
        except FeedUnavailable as exc:
            raise LiveUnavailable(str(exc)) from None
        try:
            codec = await self._probe_feed_codec(feed.init)
        finally:
            await self.feeds.unsubscribe(feed, sub)
        if codec not in accepted:
            raise CodecUnsupported(codec)
        if profile_preference not in ("auto", "sd", "hd"):
            raise ValueError("profile_preference must be auto, sd or hd")
        session = LiveSession(session_id, camera_id, user_id, codec, self.clock(), profile_preference)
        self.sessions[session_id] = session
        # Auto starts the shared HD pool while the browser begins with the SD path.
        if profile_preference in ("auto", "hd"):
            self.feeds.schedule_warm(camera_id, "hd")
        return session, True

    def touch(self, session_id: str) -> LiveSession | None:
        session = self.sessions.get(session_id)
        if session is None:
            return None
        now = self.clock()
        if now - session.last_seen > self.config.session_ttl_seconds:
            self.sessions.pop(session_id, None)
            return None
        session.last_seen = now
        if session.camera_id in self.streams:
            self.streams[session.camera_id].last_activity = now
        return session

    def end(self, session_id: str) -> LiveSession | None:
        session = self.sessions.pop(session_id, None)
        stream = self.streams.get(session.camera_id) if session is not None else None
        if stream is not None:   # a session fed by the node's relay has no packager stream
            stream.last_activity = self.clock()
        return session

    def expires_in(self, session: LiveSession) -> float:
        return max(0.0, session.last_seen + self.config.session_ttl_seconds - self.clock())

    def file(self, session: LiveSession, name: str) -> Path | None:
        if not FILE_NAME.match(name):
            return None
        stream = self.streams.get(session.camera_id)
        if stream is None:
            return None
        path = stream.directory / name
        return path if path.is_file() else None

    async def fragments(self, session: LiveSession, allowed: Callable[[], Awaitable[bool]] | None = None,
                        profile: str = "hd"):
        """The session's low-latency stream: the initial segment, then fragments from a keyframe on.
        The first item is produced before this returns it, so a camera that cannot be read raises
        LiveUnavailable instead of an empty answer. The session is renewed while the viewer plays.
        When `allowed` is given, it is awaited every REAUTH_SECONDS; a false answer ends the live
        session and the stream, so a revoked grant, a disabled account or a closed browser
        session stops an open stream within that time."""
        try:
            feed, sub = await self.feeds.subscribe(session.camera_id, profile)
        except FeedUnavailable as exc:
            raise LiveUnavailable(str(exc)) from None
        try:
            yield feed.init
            last_touch = last_check = self.clock()
            while not sub.closed or not sub.queue.empty():
                fragment = None
                try:
                    fragment = await asyncio.wait_for(sub.queue.get(), 10)
                except asyncio.TimeoutError:
                    if feed.ended:
                        return
                if fragment:
                    yield fragment
                now = self.clock()
                if now - last_touch >= TOUCH_SECONDS:
                    if self.touch(session.id) is None:
                        return
                    last_touch = now
                if allowed is not None and now - last_check >= REAUTH_SECONDS:
                    last_check = now
                    if not await allowed():
                        self.end(session.id)
                        return
        finally:
            await self.feeds.unsubscribe(feed, sub)

    # -- supervision -------------------------------------------------------------------------
    async def _reap_forever(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.reap()
            except Exception:   # the loop must outlive one bad pass
                log.exception("live reaper pass failed")

    async def reap(self) -> None:
        now = self.clock()
        for key in [k for k, s in self.sessions.items() if now - s.last_seen > self.config.session_ttl_seconds]:
            self.sessions.pop(key, None)
        for camera_id, stream in list(self.streams.items()):
            viewers = any(s.camera_id == camera_id for s in self.sessions.values())
            if stream.lock.locked():
                continue
            if stream.running and not viewers and now - stream.last_activity >= self.config.idle_stop_seconds:
                async with stream.lock:
                    await self._stop(stream)
                shutil.rmtree(stream.directory, ignore_errors=True)
            elif not stream.running and viewers and now - stream.last_start >= RESTART_BACKOFF:
                async with stream.lock:
                    await self._stop(stream)
                    with contextlib.suppress(LiveUnavailable):
                        await self._spawn(stream)

    # -- stills ------------------------------------------------------------------------------
    async def still(self, camera: CameraConfig, width: int) -> bytes:
        key = (camera.id, width)
        cached = self._stills.get(key)
        if cached and self.clock() - cached[0] < STILL_TTL:
            return cached[1]
        async with self._still_gate:
            cached = self._stills.get(key)   # a request that waited here reuses the frame just made
            if cached and self.clock() - cached[0] < STILL_TTL:
                return cached[1]
            source = await self.open_source(camera, 8_000_000, "sd")
            command = [self.config.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", *source.args,
                       "-frames:v", "1", "-an", "-vf", f"scale='min({width},iw)':-2", "-q:v", "5", "-f", "image2",
                       "-c:v", "mjpeg", "pipe:1"]
            pump = None
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    *command, stdin=asyncio.subprocess.PIPE if source.response is not None else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                if source.response is not None:
                    pump = asyncio.create_task(self._pump(source.response, process))
                try:
                    assert process.stdout is not None
                    data = await asyncio.wait_for(process.stdout.read(), 15)
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
                    raise LiveUnavailable("no frame in time") from None
            except OSError as exc:
                raise LiveUnavailable("ffmpeg could not start") from exc
            finally:
                if process is not None and process.returncode is None:   # cancelled mid-read
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                if pump is None and source.response is not None:
                    with contextlib.suppress(Exception):
                        await source.response.aclose()
                if pump is not None:
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await pump
                    with contextlib.suppress(Exception):
                        await source.response.aclose()
        if process.returncode != 0 or not data.startswith(b"\xff\xd8"):
            raise LiveUnavailable("no frame from the camera")
        self.remember_still(key, data)
        return data

    def remember_still(self, key: tuple[str, int], data: bytes) -> None:
        """Cache one frame and drop the expired ones, so a sweep over widths cannot grow the cache."""
        now = self.clock()
        for old in [k for k, (at, _) in self._stills.items() if now - at >= STILL_TTL]:
            del self._stills[old]
        self._stills[key] = (now, data)


def new_session_id() -> str:
    return str(uuid.uuid4())
