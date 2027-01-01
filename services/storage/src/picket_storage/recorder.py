"""Recording one camera from a restreamer into published, verified segments.

One FFmpeg child per camera copies the stream into fragmented MP4 segments in a
private staging directory. FFmpeg lists each segment in a CSV file when it closes
the segment, so a segment is published only after it is final. Each publication
follows publish.py. If FFmpeg exits before the requested run length ends, the
recorder waits with a bounded backoff and starts again.

The source URL is a restreamer address. Camera credentials never reach this
process's arguments: the restreamer holds them.

Run as a module for tests and for the M1.4 acceptance:

    python3 -m picket_storage.recorder --root ROOT --camera cam01 \\
        --source rtsp://127.0.0.1:8554/cam01_sub --instance ID --run-seconds 20
"""

from __future__ import annotations

import argparse
import collections
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import fmp4, media, recovery, root as root_checks
from .ids import valid_camera_id
from .publish import FAILPOINTS, publish_segment

SEGMENT_MOVFLAGS = "empty_moov+default_base_moof+frag_keyframe"
AUDIO_BITRATE = "48k"
# A camera profile that sat idle can open with one frame left over from its previous session, and
# the next frame is then ahead by the whole idle time. Copied as is, the first segment claims that
# time and every later keyframe closes a segment until the segment count catches up. A jump of more
# than one second within the first frames is replaced by one short frame step. Only the decoding
# time is used to find it, because the first packet may carry no presentation time. Jumps later in
# a run are left alone: there they are real gaps. The vision recorder uses the same filter.
_JUMP = r"gt(N\,0)*lt(N\,30)*gt(abs(DTS-PREV_INDTS)*TB\,1)"
_STEP = rf"if(eq(N\,0)\,DTS\,PREV_OUTDTS+if({_JUMP}\,0.05/TB\,DTS-PREV_INDTS))"
VIDEO_START_FILTER = rf"setts=dts={_STEP}:pts={_STEP}+if(eq(PTS\,NOPTS)\,0\,PTS-DTS)"
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 30.0
RTSP_TIMEOUT_US = 15_000_000   # FFmpeg's rtsp demuxer "timeout": socket I/O timeout in microseconds
STALL_MARGIN_S = 30.0          # added to two segment lengths before a silent child counts as stalled
STDERR_LINES = 20              # FFmpeg's last stderr lines kept for the status
STDERR_LINE_CHARS = 300
MAX_EVENTS = 50
TERMINATE_GRACE_S = 30.0       # SIGINT lets FFmpeg close the open segment; SIGKILL follows
AUDIO_SILENT_SEGMENTS = 2      # this many segments without sound from an audio source restart the child
AUDIO_RECHECK_S = 300.0        # a run without audio asks again this often whether the main stream has it
AUDIO_PROBE_S = 20             # how long the audio probe may take
# The joined stream is read this long before it is recorded. A main stream nobody reads takes about
# 8 s to open. A reader that joins while its tracks are still starting keeps the difference between
# their first packets as an offset between sound and picture for as long as it stays.
AUDIO_WARM_S = 20.0
# A joined run whose segments hold fewer pictures per second than this share of the last
# picture-only segment is losing them: it ends and the next run goes without sound.
MIN_PICTURE_RATE_SHARE = 0.5
MIN_RATE_SEGMENT_S = 5.0       # shorter segments say too little about the rate


# The picture of the segment being written must advance within this time, or the child is
# restarted. A camera's keyframes come every few tens of seconds and the picture advances on each,
# so this is about twice the longest interval seen. Sound that keeps arriving does not count.
VIDEO_STALL_S = 90.0
VIDEO_STALLS_BEFORE_VIDEO_ONLY = 2   # restarts in a row, with sound, before the next run goes without it

SILENT_RETRY_START_S = 5.0   # first wait after a camera that gave no answer; doubles up to the maximum
SILENT_RETRY_MAX_S = 60.0

SUPERVISE_RESET_S = 60.0   # a recorder that ran this long before failing starts its backoff over
AUDIO_STALL_RESTARTS = 3   # restarts in a row for sound that does not arrive; a segment with sound resets the count

LOG = logging.getLogger("picket_storage.recorder")


@dataclass
class Stats:
    published: int = 0
    quarantined: int = 0
    restarts: int = 0
    failures: int = 0   # exceptions that ended a run and were restarted by run_supervised
    last_error: str = ""
    last_published_utc: str = ""
    events: collections.deque = field(default_factory=lambda: collections.deque(maxlen=MAX_EVENTS))


def _has_audio(url: str) -> bool:
    """True when the stream at `url` has an audio track right now (a short ffprobe)."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-timeout", str(RTSP_TIMEOUT_US),
         # The default analysis reads 5 s of the stream, which doubles the time of a cold open.
         "-analyzeduration", "1000000", "-probesize", "100000",
         "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", url],
        capture_output=True, text=True, timeout=AUDIO_PROBE_S, check=False)
    return proc.returncode == 0 and "audio" in proc.stdout


class CameraRecorder:
    def __init__(
        self,
        *,
        root: Path,
        camera_id: str,
        source_url: str,
        instance_id: str,
        node_id: str = "storage-node",
        segment_seconds: int = 300,
        ffmpeg: str = "ffmpeg",
        profile: str = "secondary",
        failpoint: str | None = None,
        on_publish: Callable[[dict], None] | None = None,
        stall_seconds: float | None = None,
        joined_source_url: str | None = None,
        probe_audio: Callable[[str], bool] | None = None,
        camera_answers: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not valid_camera_id(camera_id):
            raise ValueError("camera id must be lowercase letters, digits and dashes")
        if failpoint is not None and failpoint not in FAILPOINTS:
            raise ValueError(f"unknown failpoint {failpoint}")
        loopback = source_url.startswith(("rtsp://127.0.0.1:", "rtsp://localhost:"))
        if not loopback and not source_url.startswith("file:"):
            raise ValueError("the source must be a loopback restreamer, never a camera address")
        if joined_source_url is not None and not joined_source_url.startswith(("rtsp://127.0.0.1:", "rtsp://localhost:")):
            raise ValueError("the joined source must be a loopback restreamer, never a camera address")
        self.root = root
        self.camera_id = camera_id
        self.source_url = source_url
        # The sub stream of a camera often carries no sound; the main stream does. The joined stream is
        # the restreamer's: the video of the source and the sound of main in one session. A run starts
        # with the picture alone, a second reader warms the joined stream, and a run with sound follows.
        self.joined_source_url = joined_source_url
        self.probe_audio = probe_audio or _has_audio
        self.camera_answers = camera_answers
        self.clock = clock
        self.audio_on_run = False
        self.sound_ready = False                      # the joined stream is warm: the next run records it
        self.sound_check_at = 0.0                     # a run without sound asks for it from this time on
        self.warmer: subprocess.Popen | None = None   # the reader that keeps the joined stream open
        self.warm_since = 0.0
        self.picture_rate: float | None = None        # pictures per second of the last picture-only segment
        self.pictures_lost = False
        self.silent_segments = 0
        # Sound that does not arrive (a track the published segments declare but do not fill, or sound
        # that stops from the sound source): the child is restarted so the input reconnects. The count
        # bounds those restarts. At the bound the sound source is held off for AUDIO_RECHECK_S.
        self.audio_stalled = False
        self.audio_restarts = 0
        self.audio_hold_until = 0.0
        self.instance_id = instance_id
        self.node_id = node_id
        self.profile = profile
        self.segment_seconds = segment_seconds
        self.ffmpeg = ffmpeg
        self.failpoint = failpoint
        self.on_publish = on_publish
        self.stats = Stats()
        # No new segment bytes for this long: the child is alive but the source is dead.
        self.stall_seconds = stall_seconds if stall_seconds is not None else 2 * segment_seconds + STALL_MARGIN_S
        self.video_stall_seconds = VIDEO_STALL_S
        self.video_stalls = 0       # picture stalls in a row that ended a run
        self.terminate_grace = TERMINATE_GRACE_S
        # Per-camera staging, so one camera's reconcile never touches another's work.
        self.staging = root / ".staging" / camera_id

    def _command(self, run_id: str, listing: Path, audio: bool = False) -> list[str]:
        pattern = self.staging / f"{run_id}_%08d.mp4"
        if self.source_url.startswith("file:"):
            # Test source only: a local file read at real-time speed and looped,
            # standing in for a live stream. The restreamer path never uses it.
            inputs = ["-re", "-stream_loop", "-1", "-i", self.source_url[len("file:"):]]
        else:
            # One input either way. Two inputs in one FFmpeg have no common clock: their sound and
            # picture start wherever each session happens to start.
            url = self.joined_source_url if audio and self.joined_source_url else self.source_url
            inputs = ["-rtsp_transport", "tcp", "-timeout", str(RTSP_TIMEOUT_US), "-i", url]
        return [
            self.ffmpeg, "-nostdin", "-v", "error",
            *inputs,
            # Video is copied. Audio is optional: a camera without it still records, and
            # a camera with G.711 gets AAC, which browsers play from MP4.
            "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-bsf:v", VIDEO_START_FILTER,
            "-c:a", "aac", "-b:a", AUDIO_BITRATE,
            "-f", "segment", "-segment_time", str(self.segment_seconds),
            "-segment_format", "mp4",
            "-segment_format_options", f"movflags={SEGMENT_MOVFLAGS}",
            "-reset_timestamps", "1",
            "-segment_list", str(listing), "-segment_list_type", "csv", "-segment_list_flags", "live",
            str(pattern),
        ]

    def _publish_listed(self, listing: Path, offset: int) -> int:
        """Publish every segment listed since `offset` bytes. Returns the new offset."""
        if not listing.exists():
            return offset
        with listing.open("rb") as stream:
            stream.seek(offset)
            chunk = stream.read()
        complete = chunk.rfind(b"\n")
        if complete < 0:
            return offset
        for raw in chunk[: complete + 1].decode("utf-8", "replace").splitlines():
            name = raw.split(",")[0]
            staged = self.staging / name
            if not staged.exists():
                self.stats.events.append(f"listed segment missing: {name}")
                continue
            try:
                sidecar = publish_segment(
                    root=self.root, staged=staged, camera_id=self.camera_id,
                    instance_id=self.instance_id, node_id=self.node_id,
                    profile=self.profile,
                    closed_utc=datetime.fromtimestamp(staged.stat().st_mtime, timezone.utc),
                    failpoint_at=self.failpoint,
                )
                self.stats.published += 1
                self.stats.last_published_utc = sidecar["end_utc"]
                if self.audio_on_run:
                    self.silent_segments = 0 if sidecar.get("audio_codec") else self.silent_segments + 1
                self._check_audio(sidecar)
                self._check_picture_rate(sidecar)
                if self.on_publish is not None:
                    self.on_publish(sidecar)
            except media.MediaError as exc:
                self.stats.quarantined += 1
                self.stats.last_error = str(exc)
        return offset + complete + 1

    def _check_picture_rate(self, sidecar: dict) -> None:
        """Compare the pictures of a segment with sound to those of the last segment without it. A
        picture that loses most of its frames still advances, so the stall check does not see it."""
        seconds = sidecar.get("duration_ms", 0) / 1000
        if not self.joined_source_url or seconds < MIN_RATE_SEGMENT_S or "relative_path" not in sidecar:
            return
        try:
            rate = fmp4.scan(self.root / sidecar["relative_path"]).sample_count("video") / seconds
        except media.MediaError:
            return
        if not self.audio_on_run:
            self.picture_rate = rate
        elif self.picture_rate and rate < MIN_PICTURE_RATE_SHARE * self.picture_rate:
            self.pictures_lost = True
            self.audio_hold_until = self.clock() + AUDIO_RECHECK_S
            reason = f"segment {sidecar['segment_id']} has {rate:.1f} pictures per second instead of {self.picture_rate:.1f}"
            LOG.warning("camera %s: %s; video only for %d s", self.camera_id, reason, AUDIO_RECHECK_S)
            self.stats.events.append(f"{reason}; video only for a while")

    def _check_audio(self, sidecar: dict) -> None:
        """A published segment whose audio does not cover its picture (`audio_complete` false): the audio
        input stalled or dropped out while FFmpeg kept declaring the track. The child is restarted so the
        input reconnects (run_child ends it, run() restarts it with its backoff). Restarts in a row are
        bounded, so a dead input does not cost a picture gap every few minutes. A complete segment resets
        the count. A segment without an audio track carries no verdict."""
        complete = sidecar.get("audio_complete")
        if complete is None:
            return   # no audio track in this segment
        if complete:
            self.audio_restarts = 0
            return
        if not self._audio_restart(f"segment {sidecar['segment_id']} has audio that does not cover its picture"):
            return
        self.audio_stalled = True

    def _audio_restart(self, reason: str) -> bool:
        """Whether a child whose sound failed restarts. The first AUDIO_STALL_RESTARTS restarts in a row
        are allowed. At the bound, a child that took its sound from the sound source restarts once more
        into a video-only run and holds the source off for AUDIO_RECHECK_S, so the next probe waits that
        long: at most one restart per interval while the source stays dead. A child that took its sound
        from the main stream does not restart at the bound, since a restart brings the same stream back.
        """
        if self.audio_restarts < AUDIO_STALL_RESTARTS:
            self.audio_restarts += 1
            LOG.warning("camera %s: %s; restarting the recorder", self.camera_id, reason)
            self.stats.events.append(f"{reason}; restart {self.audio_restarts}")
            return True
        if not self.audio_on_run:
            LOG.warning("camera %s: %s after %d restarts; not restarting for it again",
                        self.camera_id, reason, self.audio_restarts)
            return False
        self.audio_hold_until = self.clock() + AUDIO_RECHECK_S
        LOG.warning("camera %s: %s after %d restarts; video only until the sound source is asked again in %d s",
                    self.camera_id, reason, self.audio_restarts, AUDIO_RECHECK_S)
        self.stats.events.append(f"{reason} after {self.audio_restarts} restarts; video only for a while")
        return True

    def _progress(self, run_id: str) -> int:
        """A value that changes whenever this run's child writes: total bytes of its segment
        files and listing. A fragmented segment grows with every keyframe."""
        total = 0
        try:
            with os.scandir(self.staging) as entries:
                for entry in entries:
                    if entry.name.startswith(run_id):
                        try:
                            total += entry.stat().st_size
                        except OSError:
                            pass
        except OSError:
            pass
        return total

    @staticmethod
    def _drain(stream, lines: collections.deque) -> None:
        """Read the child's stderr to its end so FFmpeg never blocks on a full pipe."""
        try:
            for raw in stream:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    lines.append(text[:STDERR_LINE_CHARS])
        except (OSError, ValueError):
            return

    def _terminate(self, proc: subprocess.Popen) -> None:
        """End the child's whole process group and reap it: SIGINT first so the open segment
        closes, then SIGKILL. Always returns with the child waited for."""
        for sig, wait in ((signal.SIGINT, self.terminate_grace), (signal.SIGKILL, 10.0)):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    proc.send_signal(sig)
                try:
                    proc.wait(timeout=wait)
                except subprocess.TimeoutExpired:
                    continue
        proc.wait()   # reaps the child; a no-op when it is already reaped

    def _run_child(self, run_id: str, listing: Path, halted: Callable[[], bool]) -> tuple[int | None, str]:
        """One FFmpeg child from start to reaped. Returns (exit code, why): why is "exited",
        "stalled" or "stopped". Whatever happens, the child's group is gone on return."""
        self.audio_on_run = self.sound_ready
        self.sound_ready = False
        self.silent_segments = 0
        self.audio_stalled = False
        self.pictures_lost = False
        proc = subprocess.Popen(
            self._command(run_id, listing, audio=self.audio_on_run),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            start_new_session=True,
        )
        began = self.clock()
        errors: collections.deque = collections.deque(maxlen=STDERR_LINES)
        reader = threading.Thread(target=self._drain, args=(proc.stderr, errors), daemon=True,
                                  name=f"stderr-{self.camera_id}")
        reader.start()
        why = "exited"
        offset = 0
        try:
            last_progress, last_change = self._progress(run_id), time.monotonic()
            last_picture = self._picture(run_id)
            last_picture_change = last_change
            while proc.poll() is None and not halted():
                offset = self._publish_listed(listing, offset)
                time.sleep(0.2)
                current = self._progress(run_id)
                now = time.monotonic()
                if current != last_progress:
                    last_progress, last_change = current, now
                elif now - last_change > self.stall_seconds:
                    why = "stalled"
                    break
                # Bytes grow with the sound too, so a picture that stopped while the sound went on
                # passes the check above. The picture has its own clock.
                picture = self._picture(run_id)
                if picture is not None and picture != last_picture:
                    last_picture, last_picture_change = picture, now
                    if self.audio_on_run and picture[1] is not None:
                        self._stop_warming()   # this run holds the joined stream open now
                elif picture is not None and now - last_picture_change > self.video_stall_seconds:
                    why = "video stalled"
                    break
                if self._sound_changed():
                    why = "sound changed"
                    break
                if self.audio_stalled:
                    why = "audio stalled"
                    break
                if self.pictures_lost:
                    why = "pictures lost"
                    break
                if self.joined_source_url and not self.audio_on_run and self._sound_arrived():
                    why = "sound ready"
                    break
            if proc.poll() is None and why == "exited":   # the loop ended on the deadline or a stop
                why = "stopped"
            self._terminate(proc)
            offset = self._publish_listed(listing, offset)
            self._note_picture_stall(why)
            if self.audio_on_run:
                # The next run warms the joined stream again. One that ended by itself soon after it
                # started waits longer, so a broken joined stream does not cut the picture every time.
                failed = why == "exited" and self.clock() - began < SUPERVISE_RESET_S
                self.sound_check_at = self.clock() + (AUDIO_RECHECK_S if failed else 0.0)
        finally:
            self._terminate(proc)   # any exit path, including an exception from publication
            if not self.sound_ready:
                self._stop_warming()
            reader.join(timeout=5)
            if proc.stderr is not None:
                proc.stderr.close()
            if errors:
                self.stats.last_error = errors[-1][:200]
        return proc.returncode, why

    def _picture(self, run_id: str) -> tuple[str, float | None] | None:
        """The newest segment file of this run and how far its picture reaches, in seconds. None when
        there is no file yet or its boxes cannot be read right now (no verdict on this poll)."""
        newest = None
        try:
            with os.scandir(self.staging) as entries:
                for entry in entries:
                    if entry.name.startswith(run_id) and entry.name.endswith(".mp4"):
                        if newest is None or entry.name > newest:
                            newest = entry.name
        except OSError:
            return None
        if newest is None:
            return None
        try:
            reached = fmp4.written_seconds(self.staging / newest).get("video")
        except media.MediaError:
            return None
        return newest, None if reached is None else round(reached, 3)

    def _note_picture_stall(self, why: str) -> None:
        """A picture stall with sound running is retried without sound after a few in a row: the
        picture never waits for the sound source."""
        if why != "video stalled":
            self.video_stalls = 0
            return
        self.video_stalls += 1
        self.stats.events.append(f"picture stalled while recording; restart {self.video_stalls}")
        if self.audio_on_run and self.video_stalls >= VIDEO_STALLS_BEFORE_VIDEO_ONLY:
            self.audio_hold_until = self.clock() + AUDIO_RECHECK_S
            self.video_stalls = 0
            self.stats.events.append("picture stalled with sound; next run without sound")

    def _open_warmer(self) -> subprocess.Popen:
        """A reader of the joined stream that keeps nothing: it holds the restreamer's sources open."""
        return subprocess.Popen(
            [self.ffmpeg, "-nostdin", "-v", "quiet", "-rtsp_transport", "tcp", "-timeout", str(RTSP_TIMEOUT_US),
             "-i", self.joined_source_url, "-map", "0", "-c", "copy", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def _stop_warming(self) -> None:
        warmer, self.warmer = self.warmer, None
        if warmer is None:
            return
        if warmer.poll() is None:
            warmer.kill()   # it writes nothing, so there is nothing to close
        warmer.wait()

    def _sound_arrived(self) -> bool:
        """Asked on every poll of a run without sound. Opens the warming reader when the time has come,
        and AUDIO_WARM_S later says whether the joined stream has sound. The picture is recorded
        meanwhile. On True the reader stays open until the next run has read its first pictures."""
        now = self.clock()
        if self.warmer is None:
            if now >= max(self.sound_check_at, self.audio_hold_until):
                self.warmer, self.warm_since = self._open_warmer(), now
            return False
        running = self.warmer.poll() is None
        if running and now - self.warm_since < AUDIO_WARM_S:
            return False
        if running and self._want_audio():
            self.sound_ready = True
            return True
        self._stop_warming()
        self.sound_check_at = self.clock() + AUDIO_RECHECK_S
        return False

    def _want_audio(self) -> bool:
        """Whether the joined stream has sound right now."""
        if not self.joined_source_url or self.clock() < self.audio_hold_until:
            return False
        try:
            return bool(self.probe_audio(self.joined_source_url))
        except Exception:   # a probe that cannot run means no sound this time, never no picture
            return False

    def _sound_changed(self) -> bool:
        """True when a run with sound has gone silent for several segments: it ends and the next
        run asks for the sound again. (A run without sound asks on its own recheck interval.)"""
        if self.joined_source_url and self.audio_on_run and self.silent_segments >= AUDIO_SILENT_SEGMENTS:
            return self._audio_restart("sound stopped from the sound source")
        return False

    def _salvage(self) -> None:
        """After a failed run no child is alive: publish what it left in staging that plays."""
        try:
            recovery.salvage_staging(self.root, self.staging, self.camera_id, self.instance_id,
                                     node_id=self.node_id, profile=self.profile, on_publish=self.on_publish)
        except Exception as exc:  # salvage is best effort; the next start reconciles the rest
            self.stats.events.append(f"salvage failed: {type(exc).__name__}")

    def run_supervised(self, stop: threading.Event, backoff_start: float = BACKOFF_START_S,
                       backoff_max: float = BACKOFF_MAX_S) -> Stats:
        """Run until `stop` is set, restarting after any exception with a bounded backoff.

        run() ends its child's process group on every exit path, so a restart never leaves
        an orphan FFmpeg writing into staging."""
        backoff = backoff_start
        while not stop.is_set():
            began = self.clock()
            try:
                self.run(run_seconds=10**9, stop=stop)
                break
            except Exception as exc:  # publication, index or disk fault: record it, then restart
                self.stats.failures += 1
                self.stats.last_error = f"recorder failed: {type(exc).__name__}"
                self.stats.events.append(f"{self.stats.last_error}; restart in {backoff:.0f}s")
            self._salvage()
            if self.clock() - began >= SUPERVISE_RESET_S:
                backoff = backoff_start
            stop.wait(backoff)
            backoff = min(backoff * 2, backoff_max)
        return self.stats

    def run(self, run_seconds: float, stop: threading.Event | None = None) -> Stats:
        """Record for about run_seconds, restarting FFmpeg if it exits or stalls.

        When `stop` is given, setting it ends the run at once after the open segment is
        closed and published, the way a service shutdown should. An exception from
        publication ends the child first, then propagates (see run_supervised)."""
        self.staging.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + run_seconds
        backoff = BACKOFF_START_S

        def halted() -> bool:
            return time.monotonic() >= deadline or (stop is not None and stop.is_set())

        try:
            return self._run_until(halted, deadline, stop, backoff)
        finally:
            self._stop_warming()

    def _run_until(self, halted: Callable[[], bool], deadline: float, stop: threading.Event | None,
                   backoff: float) -> Stats:
        why = ""
        while not halted():
            # A planned change to the joined stream follows a child that was recording: no need to ask.
            if why != "sound ready" and not self._wait_for_camera(halted, deadline, stop):
                break
            run_id = uuid.uuid4().hex[:12]
            listing = self.staging / f"{run_id}.csv"
            began = self.clock()
            try:
                code, why = self._run_child(run_id, listing, halted)
            finally:
                # The listing is ours, not evidence: once every listed segment is published
                # it goes. A listing left by a crash is quarantined by the next reconcile.
                listing.unlink(missing_ok=True)
            if halted():
                break
            if self.clock() - began >= SUPERVISE_RESET_S:
                # A child that recorded a healthy period was not failing: the next wait starts
                # over. Consecutive short-lived children keep doubling up to BACKOFF_MAX_S.
                backoff = BACKOFF_START_S
            self.stats.restarts += 1
            if why == "sound ready":   # a planned change of source, not a failure: nothing to wait for
                self.stats.events.append("the joined stream has sound; recording it")
                continue
            self.stats.events.append(f"ffmpeg {why} (code {code}); restart in {backoff:.0f}s")
            self._pause(backoff, deadline, stop)
            backoff = min(backoff * 2, BACKOFF_MAX_S)
        return self.stats

    @staticmethod
    def _pause(seconds: float, deadline: float, stop: threading.Event | None) -> None:
        wait = min(seconds, max(0.0, deadline - time.monotonic()))
        if stop is not None:
            stop.wait(wait)
        else:
            time.sleep(wait)

    def _wait_for_camera(self, halted: Callable[[], bool], deadline: float, stop: threading.Event | None) -> bool:
        """Return once the camera answers. Until then no stream is requested, so the restreamer opens
        no connection to it. False when the run ended meanwhile."""
        if self.camera_answers is None:
            return True
        delay, since = SILENT_RETRY_START_S, None
        while not self.camera_answers():
            if halted():
                return False
            if since is None:
                since = self.clock()
                self.stats.last_error = "camera gave no answer"
                self.stats.events.append("camera gave no answer; waiting for it")
                LOG.warning("camera %s gives no answer; recording waits for it", self.camera_id)
            self._pause(delay, deadline, stop)
            if halted():
                return False
            delay = min(delay * 2, SILENT_RETRY_MAX_S)
        if since is not None:
            self.stats.last_error = ""
            self.stats.events.append("camera answers again")
            LOG.warning("camera %s answers again after %d s", self.camera_id, self.clock() - since)
        return not halted()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record one camera into published segments.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--camera", required=True)
    parser.add_argument("--source", required=True, help="loopback restreamer URL")
    parser.add_argument("--instance", required=True)
    parser.add_argument("--node", default="storage-node")
    parser.add_argument("--segment-seconds", type=int, default=300)
    parser.add_argument("--run-seconds", type=float, required=True)
    parser.add_argument("--device", type=int, default=None,
                        help="st_dev of the configured media filesystem; the root must be on it")
    parser.add_argument("--failpoint", choices=FAILPOINTS, default=None, help="tests only")
    args = parser.parse_args(argv)
    root = args.root.expanduser()
    # A wrong root or instance refuses to write; nothing is reconciled or moved.
    root_checks.verify(root, args.instance, expected_device=args.device)
    report = recovery.reconcile(root, args.instance, camera_id=args.camera)
    print(f"reconcile: valid={len(report.valid)} quarantined={len(report.quarantined)} missing={len(report.missing)}",
          flush=True)
    recorder = CameraRecorder(
        root=root, camera_id=args.camera, source_url=args.source, instance_id=args.instance,
        node_id=args.node, segment_seconds=args.segment_seconds, failpoint=args.failpoint,
    )
    stats = recorder.run(args.run_seconds)
    print(f"published={stats.published} quarantined={stats.quarantined} restarts={stats.restarts}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
