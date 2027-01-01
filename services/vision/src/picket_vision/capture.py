"""Capture: one FFmpeg child per camera that reads the loopback restreamer once.

Each child has two outputs from one input, so the camera stream is read a single time:

* the main stream is copied into keyframe-aligned fragmented MP4 segments, which the
  recording module takes over (``on_segment``), and
* when a consumer needs frames, a second output decodes the stream, scales it to the
  working size and writes one raw luma plane per sampled frame to a pipe.

A reader thread per camera takes the frames from the pipe into a bounded queue. The queue
is bounded by count and by age, favors recent frames and counts every drop. The supervisor
thread of each camera is its watchdog: it restarts only its own child when no output
progressed for ``stall_seconds`` or the child exited, with bounded backoff, and gives up
fast retries after ``max_consecutive_failures`` (state ``failed``, then one try per
``failed_retry``). A camera that cannot connect never touches another camera's child.

Before each start the optional ``camera_answers`` check asks the camera itself. While it gives no
answer the state is ``silent``: no child runs and no stream is requested, so the camera is left
alone except for one short question at most once a minute.

Decode presets: ``software`` decodes on the CPU. ``vaapi`` decodes and scales on the GPU
and is chosen only when it is configured and a device path is given; there is no silent
switch from one to the other, because CPU fallback is allowed only after measured capacity
(vision-and-ui-design.md). The vaapi command is written from the FFmpeg documentation and
has not been run on a GPU yet.

The FFmpeg progress output (``-progress``) shares stderr with error lines; both are read
here, so no extra pipe is needed and credentials never appear (the source is loopback).
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import media
from .ids import valid_camera_id

SEGMENT_MOVFLAGS = "empty_moov+default_base_moof+frag_keyframe"
AUDIO_BITRATE = "48k"
AUDIO_SAMPLE_RATE = "48000"
# Camera audio (G.711, 8 kHz) arrives with timestamps that need not share the video's origin: the
# RTP clocks of the two streams are tied together only once an RTCP report is seen, and over UDP
# packets are lost or reordered. Re-encoding such audio keeps its own timeline, so one segment ended
# up with 34 s of audio next to 4 s of video. The audio timeline is therefore rebuilt from the
# sample count, which starts at zero with the first audio frame and does not follow those jumps.
# Lost packets make the count fall behind real time. The segment muxer then sees sound far behind
# the picture and writes that distance into every segment, 107 s after an hour of a weak link. When
# the count is more than a second behind the clock of this host, the timeline moves forward to it
# and aresample fills the hole with silence. The rest of the trade-off is slow drift against the
# video clock (the two camera clocks differ by tens of ppm, well under a second per hour).
_ELAPSED = r"(RTCTIME-RTCSTART)/1000000"
AUDIO_FILTER = (rf"asetpts=(N/SR+st(0\,if(gt({_ELAPSED}-N/SR-ld(0)\,1)\,{_ELAPSED}-N/SR\,ld(0))))/TB,"
                "aresample=async=1:first_pts=0")
# A camera profile that sat idle can open with one frame left over from its previous session, and
# the next frame is then ahead by the whole idle time. Copied as is, the first segment claims that
# time and every later keyframe closes a segment until the segment count catches up. A jump of more
# than one second within the first frames is replaced by one short frame step. Only the decoding
# time is used to find it, because the first packet may carry no presentation time. Jumps later in
# a run are left alone: there they are real gaps.
_JUMP = r"gt(N\,0)*lt(N\,30)*gt(abs(DTS-PREV_INDTS)*TB\,1)"
_STEP = rf"if(eq(N\,0)\,DTS\,PREV_OUTDTS+if({_JUMP}\,0.05/TB\,DTS-PREV_INDTS))"
VIDEO_START_FILTER = rf"setts=dts={_STEP}:pts={_STEP}+if(eq(PTS\,NOPTS)\,0\,PTS-DTS)"
MAX_ERROR_CHARS = 200
SILENT_RETRY_START_S = 5.0      # first wait after a camera that gave no answer; doubles up to the maximum
SILENT_RETRY_MAX_S = 60.0

log = logging.getLogger(__name__)
HWACCELS = ("vaapi",)


@dataclass(frozen=True)
class Preset:
    name: str
    input_args: tuple[str, ...]
    filter_template: str   # {fps}, {w}, {h}


SOFTWARE = Preset("software", (), "fps={fps},scale={w}:{h}:flags=bilinear,format=gray")


def vaapi_preset(device: str) -> Preset:
    return Preset(
        "vaapi",
        ("-hwaccel", "vaapi", "-hwaccel_device", device, "-hwaccel_output_format", "vaapi"),
        "fps={fps},scale_vaapi=w={w}:h={h}:format=nv12,hwdownload,format=nv12,format=gray",
    )


def choose_preset(hwaccel: str | None, device: str | None) -> Preset:
    """vaapi when it is configured and a device path is given, software otherwise."""
    if hwaccel is not None and hwaccel not in HWACCELS:
        raise ValueError(f"unknown hardware acceleration {hwaccel!r}")
    if hwaccel == "vaapi" and device:
        if not device.startswith("/dev/") or ".." in device.split("/") or any(c.isspace() for c in device):
            raise ValueError("the vaapi device must be a path under /dev")
        return vaapi_preset(device)
    return SOFTWARE


@dataclass(frozen=True)
class CaptureSettings:
    width: int = 1280
    height: int = 720
    fps: float = 5.0
    segment_seconds: int = 10
    decode: bool = True                 # the frame output exists only when something consumes it
    require_audio: bool = False
    hwaccel: str | None = None
    device: str | None = None
    ffmpeg: str = "ffmpeg"
    queue_frames: int = 4
    max_frame_age: float = 2.0
    stall_seconds: float = 20.0
    backoff_start: float = 1.0
    backoff_max: float = 30.0
    stable_after: float = 30.0
    max_consecutive_failures: int = 8
    failed_retry: float = 300.0
    stop_grace: float = 15.0

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height


def check_source(source_url: str) -> None:
    loopback = source_url.startswith(("rtsp://127.0.0.1:", "rtsp://localhost:"))
    if not loopback and not source_url.startswith("file:"):
        raise ValueError("the source must be a loopback restreamer, never a camera address")


def build_command(source_url: str, settings: CaptureSettings, segment_dir: Path, run_id: str,
                  listing: Path) -> list[str]:
    """The FFmpeg command line for one run of one camera."""
    check_source(source_url)
    preset = choose_preset(settings.hwaccel, settings.device)
    if source_url.startswith("file:"):
        # Test source only: a local file read at real-time speed and looped, standing in
        # for a live stream. The restreamer path never uses it.
        inputs = [*preset.input_args, "-re", "-stream_loop", "-1", "-i", source_url[len("file:"):]]
    else:
        inputs = [*preset.input_args, "-rtsp_transport", "tcp", "-i", source_url]
    command = [
        settings.ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-progress", "pipe:2", "-stats_period", "1",
        *inputs,
        # Output 1: the main stream copied into segments. Audio is optional; G.711 becomes AAC.
        "-map", "0:v:0", "-map", "0:a:0" if settings.require_audio else "0:a:0?",
        "-c:v", "copy", "-bsf:v", VIDEO_START_FILTER, "-af", AUDIO_FILTER, "-c:a", "aac", "-b:a", AUDIO_BITRATE,
        "-ar", AUDIO_SAMPLE_RATE, "-ac", "1",
        "-f", "segment", "-segment_time", str(settings.segment_seconds), "-segment_format", "mp4",
        "-segment_format_options", f"movflags={SEGMENT_MOVFLAGS}", "-reset_timestamps", "1",
        "-segment_list", str(listing), "-segment_list_type", "csv", "-segment_list_flags", "live",
        str(segment_dir / f"{run_id}_%08d.mp4"),
    ]
    if settings.decode:
        # Output 2: sampled frames, scaled, luma only, to the pipe.
        command += [
            "-map", "0:v:0", "-an", "-vf",
            preset.filter_template.format(fps=f"{settings.fps:g}", w=settings.width, h=settings.height),
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
        ]
    return command


@dataclass(frozen=True)
class Frame:
    seq: int
    monotonic: float
    utc: datetime
    data: bytes


@dataclass(frozen=True)
class SegmentFile:
    camera_id: str
    path: Path
    closed_utc: datetime
    has_sound: bool | None = None


@dataclass
class Counters:
    frames: int = 0
    dropped: int = 0
    dropped_stale: int = 0
    segments: int = 0
    segment_errors: int = 0
    restarts: int = 0
    stalls: int = 0
    last_error: str = ""
    last_frame_utc: str = ""
    last_exit: str = ""
    events: list[str] = field(default_factory=list)


class CameraCapture:
    def __init__(
        self,
        camera_id: str,
        source_url: str,
        settings: CaptureSettings,
        segment_dir: Path,
        on_segment: Callable[[SegmentFile], None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        camera_answers: Callable[[], bool] | None = None,
    ) -> None:
        if not valid_camera_id(camera_id):
            raise ValueError("camera id must be lowercase letters, digits and dashes")
        check_source(source_url)
        self.preset = choose_preset(settings.hwaccel, settings.device)
        self.camera_id = camera_id
        self.source_url = source_url
        self.settings = settings
        self.segment_dir = segment_dir
        self.on_segment = on_segment
        self.clock = clock
        self.camera_answers = camera_answers
        self.counters = Counters()
        self._lock = threading.Lock()
        self._frames: deque[Frame] = deque()
        self._available = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = "stopped"
        self._consecutive = 0
        self._activity = time.monotonic()
        self._progress = -1
        self._proc: subprocess.Popen | None = None
        self._seq = 0

    # -- consumers ------------------------------------------------------------------------

    def get_frame(self, timeout: float = 1.0) -> Frame | None:
        """The oldest frame still fresh enough, waiting up to ``timeout``; None on timeout.
        Frames older than ``max_frame_age`` are discarded and counted."""
        end = time.monotonic() + timeout
        with self._available:
            while True:
                limit = time.monotonic() - self.settings.max_frame_age
                while self._frames and self._frames[0].monotonic < limit:
                    self._frames.popleft()
                    self.counters.dropped_stale += 1
                if self._frames:
                    return self._frames.popleft()
                remaining = end - time.monotonic()
                if remaining <= 0 or self._stop.is_set():
                    return None
                self._available.wait(remaining)

    def health(self) -> dict:
        with self._lock:
            c = self.counters
            return {
                "state": self._state,
                "preset": self.preset.name,
                "frames": c.frames,
                "dropped": c.dropped,
                "dropped_stale": c.dropped_stale,
                "queue_depth": len(self._frames),
                "segments": c.segments,
                "segment_errors": c.segment_errors,
                "restarts": c.restarts,
                "stalls": c.stalls,
                "consecutive_failures": self._consecutive,
                "last_frame_utc": c.last_frame_utc,
                "last_exit": c.last_exit,
                "last_error": c.last_error,
            }

    # -- lifecycle ------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("capture already started")
        self._stop.clear()
        self.segment_dir.mkdir(parents=True, exist_ok=True)
        self._set_state("starting")
        self._thread = threading.Thread(target=self._supervise, name=f"capture-{self.camera_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._available:
            self._available.notify_all()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=self.settings.stop_grace + 15)
        self._set_state("stopped")

    def _set_state(self, state: str) -> None:
        with self._lock:
            self._state = state

    # -- supervision ----------------------------------------------------------------------

    def _supervise(self) -> None:
        settings = self.settings
        while not self._stop.is_set():
            if not self._wait_for_camera():
                return
            run_id = os.urandom(5).hex()
            listing = self.segment_dir / f"{run_id}.csv"
            began = time.monotonic()
            self._activity = began
            self._progress = -1
            try:
                proc = subprocess.Popen(
                    build_command(self.source_url, settings, self.segment_dir, run_id, listing),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE if settings.decode else subprocess.DEVNULL,
                    stderr=subprocess.PIPE, start_new_session=True)
            except OSError as exc:
                self._record_failure(f"cannot start ffmpeg ({type(exc).__name__})", began, False)
                if not self._backoff():
                    return
                continue
            self._proc = proc
            self._set_state("running")
            readers = [threading.Thread(target=self._read_errors, args=(proc,), daemon=True)]
            if settings.decode:
                readers.append(threading.Thread(target=self._read_frames, args=(proc,), daemon=True))
            for reader in readers:
                reader.start()
            offset = 0
            reason = ""
            while not self._stop.is_set():
                code = proc.poll()
                if code is not None:
                    reason = f"exited with {code}"
                    break
                offset = self._publish_listed(listing, offset)
                if time.monotonic() - self._activity > settings.stall_seconds:
                    reason = "stalled"
                    with self._lock:
                        self.counters.stalls += 1
                    break
                self._stop.wait(0.2)
            self._terminate(proc)
            for reader in readers:
                reader.join(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            self._proc = None
            offset = self._publish_listed(listing, offset)
            self._salvage(run_id, listing)
            listing.unlink(missing_ok=True)
            if self._stop.is_set():
                return
            stable = time.monotonic() - began >= settings.stable_after and self._progress > 0
            self._record_failure(reason, began, stable)
            if not self._backoff():
                return

    def _wait_for_camera(self) -> bool:
        """Return once the camera answers. False when the capture was stopped meanwhile."""
        if self.camera_answers is None:
            return True
        delay, since = SILENT_RETRY_START_S, None
        while not self.camera_answers():
            if self._stop.is_set():
                return False
            if since is None:
                since = time.monotonic()
                with self._lock:
                    self.counters.last_exit = "camera gave no answer"
                log.warning("camera %s gives no answer; recording waits for it", self.camera_id)
            self._set_state("silent")
            if self._stop.wait(delay):
                return False
            delay = min(delay * 2, SILENT_RETRY_MAX_S)
        if since is not None:
            log.warning("camera %s answers again after %d s", self.camera_id, time.monotonic() - since)
        return not self._stop.is_set()

    def _record_failure(self, reason: str, began: float, stable: bool) -> None:
        with self._lock:
            self.counters.restarts += 1
            self.counters.last_exit = reason
            self._consecutive = 1 if stable else self._consecutive + 1
            self.counters.events.append(reason)
            del self.counters.events[:-20]
            failures, error = self._consecutive, self.counters.last_error
        if failures <= self.settings.max_consecutive_failures + 1:   # then one line says it keeps failing
            log.warning("capture of camera %s ended: %s (failure %d in a row)%s", self.camera_id, reason, failures,
                        f"; {error}" if error else "")

    def _backoff(self) -> bool:
        """Wait before the next start. False when the capture was stopped meanwhile."""
        settings = self.settings
        if self._consecutive > settings.max_consecutive_failures:
            self._set_state("failed")
            return not self._stop.wait(settings.failed_retry)
        self._set_state("stalled" if self.counters.last_exit == "stalled" else "backoff")
        delay = min(settings.backoff_start * 2 ** max(0, self._consecutive - 1), settings.backoff_max)
        return not self._stop.wait(delay)

    @staticmethod
    def _terminate(proc: subprocess.Popen, grace: float = 8.0) -> None:
        """Ask FFmpeg to finish (SIGINT closes the open segment), then force it."""
        for sig, wait in ((signal.SIGINT, grace), (signal.SIGKILL, 10.0)):
            if proc.poll() is not None:
                return
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue

    # -- output readers -------------------------------------------------------------------

    def _read_frames(self, proc: subprocess.Popen) -> None:
        size = self.settings.frame_bytes
        stream = proc.stdout
        assert stream is not None
        try:
            while True:
                data = stream.read(size)
                if len(data) < size:
                    return
                now = time.monotonic()
                self._activity = now
                with self._available:
                    self._seq += 1
                    frame = Frame(self._seq, now, self.clock(), data)
                    self.counters.frames += 1
                    self.counters.last_frame_utc = frame.utc.isoformat()
                    while len(self._frames) >= self.settings.queue_frames:
                        self._frames.popleft()
                        self.counters.dropped += 1
                    self._frames.append(frame)
                    self._available.notify()
        except (OSError, ValueError):
            return

    def _read_errors(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        try:
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                key, sep, value = line.partition("=")
                if sep and key == "out_time_us":
                    try:
                        moved = int(value)
                    except ValueError:
                        continue
                    if moved > self._progress:
                        self._progress = moved
                        self._activity = time.monotonic()
                elif sep and key in _PROGRESS_KEYS:
                    continue
                else:
                    with self._lock:
                        self.counters.last_error = line[:MAX_ERROR_CHARS]
        except (OSError, ValueError):
            return

    # -- segments -------------------------------------------------------------------------

    def _publish_listed(self, listing: Path, offset: int) -> int:
        """Hand over every segment FFmpeg listed since ``offset`` bytes. Returns the new offset."""
        if not listing.exists():
            return offset
        with listing.open("rb") as stream:
            stream.seek(offset)
            chunk = stream.read()
        complete = chunk.rfind(b"\n")
        if complete < 0:
            return offset
        for raw in chunk[: complete + 1].decode("utf-8", "replace").splitlines():
            self._hand_over(self.segment_dir / raw.split(",")[0])
        return offset + complete + 1

    def _salvage(self, run_id: str, listing: Path) -> None:
        """A killed child leaves its open segment unlisted. A fragmented MP4 plays up to its
        last complete fragment, so hand it over too; recording refuses it if it does not probe."""
        listed: set[str] = set()
        if listing.exists():
            listed = {line.split(",")[0] for line in listing.read_text("utf-8", "replace").splitlines()}
        for path in sorted(self.segment_dir.glob(f"{run_id}_*.mp4")):
            if path.name not in listed and path.exists():
                self._hand_over(path)

    def _hand_over(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            closed = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            try:
                has_sound = media.probe(path).has_sound
            except media.MediaError:
                has_sound = None
            if self.on_segment is not None:
                self.on_segment(SegmentFile(self.camera_id, path, closed, has_sound))
            with self._lock:
                self.counters.segments += 1
        except Exception as exc:  # a recording fault must not stop capture
            with self._lock:
                self.counters.segment_errors += 1
                self.counters.last_error = f"segment hand-over failed: {type(exc).__name__}"


_PROGRESS_KEYS = {
    "frame", "fps", "stream_0_0_q", "bitrate", "total_size", "out_time_ms", "out_time",
    "dup_frames", "drop_frames", "speed", "progress",
}
