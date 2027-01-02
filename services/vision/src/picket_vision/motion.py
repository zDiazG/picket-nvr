"""Motion detection on closed segments.

FFmpeg reduces each segment to a 40x22 gray picture five times a second. Every block is compared with
its own slow average. Motion is a part of the picture that differs for three pictures in a row.

Closed segments are used instead of the live stream: the camera serves one reader less, and the same
code runs again over recorded files. The price is delay: a window is known when its segment closes.

* A change that all blocks share is a change of light, and is subtracted.
* When more than half the blocks change, and not all alike, the camera moved or switched between day and
  night. It is not motion, and the average starts over from the new picture.
* The average carries over to the next segment when that one follows within a few seconds. Otherwise
  the first two seconds only build it, and motion in them is missed.

``MotionWorker`` runs this on one thread with a short queue. Recording never waits for it: when the
queue is full, the segment is skipped and counted.

Try settings on files: ``python3 -m picket_vision.motion --sensitivity 50 FILE...``
"""

from __future__ import annotations

import argparse
import logging
import queue
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import IO

log = logging.getLogger("picket_vision.motion")

COLUMNS, ROWS, RATE = 40, 22, 5
BLOCKS = COLUMNS * ROWS
LEARN_FRAMES = 2 * RATE            # pictures that only build the average
PERSIST_FRAMES = 3                 # pictures in a row before a change counts
AVERAGE_WEIGHT = 0.05              # of a new picture: a parked car fades into the average in about 20 s
WHOLE_PICTURE, UNEVEN = 0.5, 0.15  # parts of the picture: changed at all, and changed unlike the rest
JOIN_GAP_S = 10.0                  # windows closer than this are one
CARRY_GAP_S = 5.0                  # the average is kept for a segment that follows within this time
DEFAULT_SENSITIVITY, DEFAULT_MIN_AREA = 50, 0.005
QUEUE_SEGMENTS = 32
FFMPEG_TIMEOUT_S = 120.0

Point = Sequence[float]


@dataclass(frozen=True)
class MotionSettings:
    sensitivity: int = DEFAULT_SENSITIVITY
    min_area: float = DEFAULT_MIN_AREA
    masks: tuple[tuple[Point, ...], ...] = ()

    @property
    def threshold(self) -> float:
        """Gray levels (of 255) a block must differ by: 22 at the lowest sensitivity, 2 at the highest."""
        return 2 + 20 * (100 - self.sensitivity) / 100


@dataclass(frozen=True)
class Window:
    start_s: float
    end_s: float
    score: float       # the largest part of the picture that changed, 0 to 1


def settings_of(raw: dict) -> MotionSettings | None:
    """The settings of one camera's ``[camera.motion]`` table, or None while it is not enabled."""
    if not raw.get("enabled", False):
        return None
    return MotionSettings(raw.get("sensitivity", DEFAULT_SENSITIVITY), raw.get("min_area", DEFAULT_MIN_AREA),
                          tuple(tuple(tuple(point) for point in mask) for mask in raw.get("masks", [])))


def inside(x: float, y: float, polygon: Sequence[Point]) -> bool:
    hit = False
    for (x1, y1), (x2, y2) in zip(polygon, (*polygon[1:], polygon[0])):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


class Detector:
    """The state of one camera. Feed it the pictures of its segments in time order."""

    def __init__(self, settings: MotionSettings) -> None:
        self.settings = settings
        self.watched = [i for i in range(BLOCKS) if not any(
            inside((i % COLUMNS + 0.5) / COLUMNS, (i // COLUMNS + 0.5) / ROWS, mask) for mask in settings.masks)]
        self.reset()

    def reset(self) -> None:
        self.average: list[float] = []
        self.seen = 0

    def feed(self, pictures: bytes) -> list[Window]:
        """Windows of motion in seconds from the first picture. ``pictures`` holds whole pictures."""
        threshold, watched = self.settings.threshold, self.watched
        runs: list[list[float]] = []          # [first picture, last picture, score]
        streak: list[float] = []
        for number in range(len(pictures) // BLOCKS):
            picture = pictures[number * BLOCKS:(number + 1) * BLOCKS]
            if not self.average:
                self.average, self.seen = [float(v) for v in picture], 0
            average = self.average
            change = [value - mean for value, mean in zip(picture, average)]
            light = median(change)
            if (sum(abs(value) > threshold for value in change) > WHOLE_PICTURE * BLOCKS
                    and sum(abs(value - light) > threshold for value in change) > UNEVEN * BLOCKS):
                self.average, self.seen, streak = [float(v) for v in picture], 0, []
                continue
            area = sum(abs(change[i] - light) > threshold for i in watched) / BLOCKS
            self.average = [mean + AVERAGE_WEIGHT * delta for mean, delta in zip(average, change)]
            self.seen += 1
            if self.seen <= LEARN_FRAMES or area < self.settings.min_area:
                streak = []
                continue
            streak.append(area)
            if len(streak) < PERSIST_FRAMES:
                continue
            first = number - len(streak) + 1
            if runs and first - runs[-1][1] <= JOIN_GAP_S * RATE:
                runs[-1][1], runs[-1][2] = number, max(runs[-1][2], *streak)
            else:
                runs.append([first, number, max(streak)])
        return [Window(first / RATE, (last + 1) / RATE, round(score, 4)) for first, last, score in runs]


def pictures_of(source: str, ffmpeg: str = "ffmpeg", pass_fds: tuple[int, ...] = ()) -> bytes:
    """The reduced pictures of a media file. Raises OSError or subprocess.SubprocessError."""
    return subprocess.run(
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "1", "-i", source, "-an",
         "-vf", f"fps={RATE},scale={COLUMNS}:{ROWS}:flags=area,format=gray", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=FFMPEG_TIMEOUT_S,
        pass_fds=pass_fds).stdout


@dataclass
class Counters:
    analysed: int = 0
    skipped: int = 0      # the queue was full
    failed: int = 0
    last_motion_utc: str = ""


@dataclass
class Job:
    camera_id: str
    media: IO[bytes]      # open, so the file stays readable after its upload removed it
    start: datetime
    end: datetime


@dataclass
class CameraState:
    detector: Detector
    counters: Counters = field(default_factory=Counters)
    last_end: datetime | None = None
    motion_end: datetime | None = None


class MotionWorker:
    def __init__(self, cameras: dict[str, MotionSettings], report: Callable[[str, datetime, datetime, float], None],
                 ffmpeg: str = "ffmpeg") -> None:
        self.cameras = {camera_id: CameraState(Detector(settings)) for camera_id, settings in cameras.items()}
        self.report, self.ffmpeg = report, ffmpeg
        self.jobs: queue.Queue[Job | None] = queue.Queue(QUEUE_SEGMENTS)
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="motion", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def submit(self, camera_id: str, media: IO[bytes], start: datetime, end: datetime) -> None:
        """Takes over ``media``. Never blocks and never raises for a full queue."""
        try:
            if self.stopping.is_set():
                raise queue.Full
            self.jobs.put_nowait(Job(camera_id, media, start, end))
        except queue.Full:
            media.close()
            self.cameras[camera_id].counters.skipped += 1

    def stop(self, timeout: float = 20.0) -> None:
        """Ends after the segment in work; the waiting ones are skipped."""
        self.stopping.set()
        try:
            self.jobs.put_nowait(None)
        except queue.Full:
            pass        # the thread sees `stopping` at the next job
        if self.thread.ident is not None:
            self.thread.join(timeout)

    def _run(self) -> None:
        while (job := self.jobs.get()) is not None:
            state = self.cameras[job.camera_id]
            with job.media:
                if self.stopping.is_set():
                    state.counters.skipped += 1
                    if self.jobs.empty():
                        return
                    continue
                try:
                    self._analyse(job, state)
                    state.counters.analysed += 1
                except Exception as exc:      # a fault here must never reach the recorder
                    state.counters.failed += 1
                    state.detector.reset()
                    log.warning("motion analysis of a segment of %s failed: %s", job.camera_id, type(exc).__name__)

    def _analyse(self, job: Job, state: CameraState) -> None:
        if state.last_end is None or abs((job.start - state.last_end).total_seconds()) > CARRY_GAP_S:
            state.detector.reset()
        state.last_end = job.end
        descriptor = job.media.fileno()
        pictures = pictures_of(f"/proc/self/fd/{descriptor}", self.ffmpeg, (descriptor,))
        if len(pictures) < BLOCKS:
            raise ValueError("no picture")
        for window in state.detector.feed(pictures):
            start = job.start + timedelta(seconds=window.start_s)
            end = max(start, min(job.end, job.start + timedelta(seconds=window.end_s)))
            # Motion that goes on from the segment before extends the same window.
            if state.motion_end is not None and timedelta(0) <= start - state.motion_end <= timedelta(seconds=JOIN_GAP_S):
                start = state.motion_end
            self.report(job.camera_id, start, end, window.score)
            state.motion_end = end
            state.counters.last_motion_utc = end.isoformat()

    def state(self, camera_id: str) -> dict:
        found = self.cameras.get(camera_id)
        if found is None:
            return {"enabled": False}
        return {"enabled": True, "analysed": found.counters.analysed, "skipped": found.counters.skipped,
                "failed": found.counters.failed, "last_motion_utc": found.counters.last_motion_utc}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the motion windows of media files, each on its own.")
    parser.add_argument("--sensitivity", type=int, default=DEFAULT_SENSITIVITY, choices=range(1, 101), metavar="1-100")
    parser.add_argument("--min-area", type=float, default=DEFAULT_MIN_AREA)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv)
    failed = 0
    for path in args.files:
        try:
            pictures = pictures_of(f"file:{path}", args.ffmpeg)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"{path}: cannot be read ({type(exc).__name__})")
            failed += 1
            continue
        windows = Detector(MotionSettings(args.sensitivity, args.min_area)).feed(pictures)
        print(f"{path}: " + (", ".join(f"{w.start_s:.1f}-{w.end_s:.1f}s ({w.score:.1%})" for w in windows) or "no motion"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
