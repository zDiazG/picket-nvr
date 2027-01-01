"""Recording on the vision node: the segment cache, the spool, activity windows and the local
mode fallback.

ADR-0025: storage is the only long-term store and applies the recording mode (all, motion,
events) to what it holds. This node therefore uploads everything it captured for the main
profile and tells storage where activity was. It holds two things, both bounded:

* the **cache**: closed main-profile segments (keyframe-aligned fragmented MP4) that wait for a
  local keep or drop decision. While detection is not built nothing enters it: at start,
  ``_adopt_cache`` moves what an earlier run left into the spool. Anything else in it is removed, and
* the **spool**: closed segments waiting for upload as continuous segments, and kept clips.

Normal operation. Every closing segment goes to the spool and drains oldest first through the
``Uploader`` (``PUT /v1/segments/{id}``, idempotent by id and checksum). An item leaves the spool
only after a receipt that matches its checksum and size; a lost answer is repeated safely. Storage
unreachable for ``fallback_after`` seconds raises ``storage-unreachable``; the spool keeps filling.

Activity windows. ``mark_active(camera, start, end, kind)`` records a window of motion, object or
event activity with a window id and a revision, in an on-disk outbox beside the spool. The outbox
drains to ``POST /v1/activity``; a window that grows is sent again with a higher revision. Storage
decides what to keep from these windows. A permanent refusal drops the report's windows and counts
them; an unknown camera is retried.

Local mode fallback. When storage has been unreachable for so long that the spool is nearly
full (bytes or age), ``local-mode-fallback`` is raised until storage answers again. The spool
keeps taking segments meanwhile, and its own bounds still drop the oldest footage when it is full.
Nothing in the running service creates activity windows, so no mode can judge a segment yet: every
mode spools every segment, in fallback too, as mode ``all`` does. The mode decision that keeps or
drops a segment by activity window (widened by the camera's pre and post capture) is kept for
when detection exists.

Headroom. When free space on the cache filesystem falls under ``headroom_seconds`` of the
measured write rate, each tick deletes at most the oldest hour of footage, from the cache, and
raises a condition. The spool is touched only when the cache is empty, it shares the
filesystem, and ``spool-at-risk`` has stood for the grace period without space recovering.

The spool survives restarts: an item exists once its ``.json`` is written (after its media),
and a scan on start removes partial files and picks the rest up.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import shutil
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import media
from .config import RecordingPolicy
from .ids import uuid7, valid_camera_id, valid_uuid
from .timeutil import format_utc, parse_utc
from .uploader import Receipt, SpoolFileMissing, UploadError, UploadRejected, Uploader

log = logging.getLogger(__name__)

KINDS = ("motion", "object", "event")
MODE_KINDS = {"motion": ("motion",), "events": ("event", "object")}
LABEL_OK = re.compile(r"^[a-z][a-z0-9_ ]{0,39}$")
BATCH = 500

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
WRITE_RATE_WINDOW_S = 600.0
PING_INTERVAL_S = 10.0
ALERT_WINDOW_S = 3600.0
MERGE_GAP = timedelta(seconds=1)
COVERAGE_TOLERANCE = timedelta(seconds=2)
HOUR = timedelta(hours=1)
SPOOL_RISK_GRACE_S = 900.0
LOCAL_MODE_FULL_RATIO = 0.9
OUTBOX_MAX_BYTES = 50 * 1024**2
OUTBOX_MAX_AGE_S = 7 * 86400
REJECTED_MAX_ITEMS = 100
REJECTED_MAX_BYTES = 256 * 1024**2


def to_ms(moment: datetime) -> int:
    return round((moment - EPOCH).total_seconds() * 1000)


def from_ms(value: int) -> datetime:
    return EPOCH + timedelta(milliseconds=value)


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    _fsync_file(temporary)
    os.replace(temporary, path)


def _move(source: Path, target: Path) -> None:
    """Rename, or copy across filesystems and then remove the source."""
    try:
        os.replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copyfile(source, target)
        _fsync_file(target)
        source.unlink()


# -- the spool -----------------------------------------------------------------------------


@dataclass(frozen=True)
class SpoolItem:
    id: str
    kind: str                 # "segment" (fallback, continuous) or "clip"
    camera_id: str
    start: datetime
    end: datetime
    path: Path
    size: int
    metadata: dict


class Spool:
    """A bounded on-disk queue of media with metadata, ordered by recording time."""

    def __init__(self, path: Path, max_bytes: int, max_age_seconds: int,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 rejected_max_items: int = REJECTED_MAX_ITEMS, rejected_max_bytes: int = REJECTED_MAX_BYTES) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.max_age = timedelta(seconds=max_age_seconds)
        self.clock = clock
        self.lock = threading.RLock()
        self.dropped_bytes = 0
        self.dropped_age = 0
        self.rejected = 0
        self.rejected_pruned = 0
        self.rejected_max_items = rejected_max_items
        self.rejected_max_bytes = rejected_max_bytes
        self.last_drop: datetime | None = None
        self._items: dict[str, SpoolItem] = {}
        self.tmp = path / ".tmp"
        self.rejected_dir = path / "rejected"
        self.scan()

    def scan(self) -> None:
        """Remove partial writes and load every complete item. Safe to call at any time."""
        with self.lock:
            self.path.mkdir(parents=True, exist_ok=True, mode=0o750)
            self.tmp.mkdir(exist_ok=True)
            self.rejected_dir.mkdir(exist_ok=True)
            self._prune_rejected()
            for leftover in self.tmp.iterdir():
                leftover.unlink(missing_ok=True)
            self._items.clear()
            known: set[str] = set()
            for meta_path in sorted(self.path.glob("*.json")):
                try:
                    record = json.loads(meta_path.read_text("utf-8"))
                    media_path = meta_path.with_suffix(".mp4")
                    item = SpoolItem(meta_path.stem, record["kind"], record["camera_id"],
                                     parse_utc(record["start_utc"]), parse_utc(record["end_utc"]),
                                     media_path, media_path.stat().st_size, record["metadata"])
                except (OSError, ValueError, KeyError):
                    meta_path.unlink(missing_ok=True)   # unreadable record: the media is orphaned below
                    continue
                self._items[item.id] = item
                known.add(item.id)
            for orphan in self.path.glob("*.mp4"):
                if orphan.stem not in known:
                    orphan.unlink(missing_ok=True)   # media whose record was never written

    def add(self, kind: str, camera_id: str, start: datetime, end: datetime, source: Path, item_id: str,
            metadata: dict) -> SpoolItem:
        """Move ``source`` into the spool. The record is written last, so a crash leaves either
        nothing or a complete item."""
        with self.lock:
            staged = self.tmp / f"{item_id}.mp4"
            _move(source, staged)
            _fsync_file(staged)
            target = self.path / f"{item_id}.mp4"
            os.replace(staged, target)
            record = {"kind": kind, "camera_id": camera_id, "start_utc": format_utc(start),
                      "end_utc": format_utc(end), "metadata": metadata}
            _write_json(self.path / f"{item_id}.json", record)
            item = SpoolItem(item_id, kind, camera_id, start, end, target, target.stat().st_size, metadata)
            self._items[item_id] = item
            self.enforce()
            return item

    def items(self) -> list[SpoolItem]:
        with self.lock:
            return sorted(self._items.values(), key=lambda i: (i.start, i.id))

    def total_bytes(self) -> int:
        with self.lock:
            return sum(i.size for i in self._items.values())

    def remove(self, item: SpoolItem) -> None:
        """The record goes first: after a crash the media is an orphan, never a record without media."""
        with self.lock:
            self._items.pop(item.id, None)
            item.path.with_suffix(".json").unlink(missing_ok=True)
            item.path.unlink(missing_ok=True)

    def reject(self, item: SpoolItem) -> None:
        """Set aside an item storage refused for good. It is kept for the operator, not retried."""
        with self.lock:
            self._items.pop(item.id, None)
            self.rejected += 1
            for suffix in (".mp4", ".json"):
                source = item.path.with_suffix(suffix)
                if source.exists():
                    target = self.rejected_dir / source.name
                    os.replace(source, target)
                    os.utime(target)   # the age that counts is the time of refusal
            self._prune_rejected()

    def rejected_held(self) -> tuple[int, int]:
        """Items and bytes currently set aside in ``rejected/``."""
        with self.lock:
            files = [f for f in self.rejected_dir.glob("*.mp4")]
            return len(files), sum(f.stat().st_size for f in files)

    def _prune_rejected(self) -> None:
        """Keep ``rejected/`` within its count and byte bounds, oldest refusal first. It holds
        evidence for the operator, not footage that matters more than the live spool."""
        with self.lock:
            entries = []
            for media_file in self.rejected_dir.glob("*.mp4"):
                try:
                    info = media_file.stat()
                except OSError:
                    continue
                entries.append((info.st_mtime, media_file.name, media_file, info.st_size))
            entries.sort()
            total = sum(e[3] for e in entries)
            while entries and (len(entries) > self.rejected_max_items or total > self.rejected_max_bytes):
                _, _, victim, size = entries.pop(0)
                victim.unlink(missing_ok=True)
                victim.with_suffix(".json").unlink(missing_ok=True)
                total -= size
                self.rejected_pruned += 1

    def enforce(self, now: datetime | None = None) -> list[SpoolItem]:
        """Drop the oldest items past the age bound, then past the byte bound."""
        now = now or self.clock()
        dropped: list[SpoolItem] = []
        with self.lock:
            for item in self.items():
                if now - item.end > self.max_age:
                    self.remove(item)
                    self.dropped_age += 1
                    dropped.append(item)
            for item in self.items():
                if self.total_bytes() <= self.max_bytes:
                    break
                self.remove(item)
                self.dropped_bytes += 1
                dropped.append(item)
            if dropped:
                self.last_drop = now
        return dropped


# -- the activity outbox -------------------------------------------------------------------


class Outbox:
    """Activity windows waiting for storage, one small file each, under ``<spool>/activity``. A window
    is dirty while its revision is above the revision storage last acknowledged. Bounded by age and
    bytes, oldest window first."""

    def __init__(self, path: Path, max_bytes: int = OUTBOX_MAX_BYTES, max_age_seconds: int = OUTBOX_MAX_AGE_S,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.max_age = timedelta(seconds=max_age_seconds)
        self.clock = clock
        self.lock = threading.RLock()
        self.dropped = 0
        self._windows: dict[str, dict] = {}
        self.path.mkdir(parents=True, exist_ok=True, mode=0o750)
        for record in sorted(self.path.glob("*.json")):
            try:
                data = json.loads(record.read_text("utf-8"))
                parse_utc(data["start_utc"]), parse_utc(data["end_utc"])
                data["camera_id"], data["window_id"], data["revision"], data["kind"]
            except (OSError, ValueError, KeyError, TypeError):
                record.unlink(missing_ok=True)
                continue
            data.setdefault("sent_revision", 0)
            self._windows[data["window_id"]] = data
        for leftover in self.path.glob("*.tmp"):
            leftover.unlink(missing_ok=True)

    def put(self, camera_id: str, active: Active) -> None:
        window = {"window_id": active.window_id, "camera_id": camera_id, "revision": active.revision,
                  "kind": active.kind, "start_utc": format_utc(active.start), "end_utc": format_utc(active.end)}
        objects = active.detail.get("objects") or []
        first = objects[0].get("label") if objects and isinstance(objects[0], dict) else (objects[0] if objects else None)
        if isinstance(first, str) and LABEL_OK.match(first):
            window["label"] = first
        events = active.detail.get("event_ids") or []
        if events and valid_uuid(events[0]):
            window["event_id"] = events[0]
        with self.lock:
            window["sent_revision"] = self._windows.get(active.window_id, {}).get("sent_revision", 0)
            self._windows[active.window_id] = window
            _write_json(self.path / f"{active.window_id}.json", window)
            self.enforce()

    def dirty(self) -> dict[str, list[dict]]:
        """Dirty windows per camera, oldest first, in the shape of the contract's ActivityWindow."""
        with self.lock:
            found: dict[str, list[dict]] = {}
            for window in sorted(self._windows.values(), key=lambda w: (w["start_utc"], w["window_id"])):
                if window["revision"] > window["sent_revision"]:
                    found.setdefault(window["camera_id"], []).append(
                        {k: v for k, v in window.items() if k not in ("camera_id", "sent_revision")})
            return found

    def pending(self) -> int:
        with self.lock:
            return sum(1 for w in self._windows.values() if w["revision"] > w["sent_revision"])

    def acknowledge(self, windows: list[dict]) -> None:
        with self.lock:
            for sent in windows:
                current = self._windows.get(sent["window_id"])
                if current is None:
                    continue
                current["sent_revision"] = max(current["sent_revision"], sent["revision"])
                _write_json(self.path / f"{current['window_id']}.json", current)

    def discard(self, windows: list[dict]) -> int:
        """Drop windows storage refused for good, so they are not resent forever."""
        with self.lock:
            count = 0
            for sent in windows:
                if self._windows.pop(sent["window_id"], None) is not None:
                    (self.path / f"{sent['window_id']}.json").unlink(missing_ok=True)
                    count += 1
            return count

    def enforce(self, now: datetime | None = None) -> None:
        """Forget acknowledged windows once their end is older than the age bound, and drop the
        oldest windows (acknowledged first) when the files exceed the byte bound."""
        now = now or self.clock()
        with self.lock:
            def remove(window: dict) -> None:
                self._windows.pop(window["window_id"], None)
                (self.path / f"{window['window_id']}.json").unlink(missing_ok=True)
            for window in list(self._windows.values()):
                if now - parse_utc(window["end_utc"]) > self.max_age:
                    remove(window)
                    if window["revision"] > window["sent_revision"]:
                        self.dropped += 1
            ordered = sorted(self._windows.values(),
                             key=lambda w: (w["revision"] > w["sent_revision"], w["start_utc"]))
            size = sum(len(json.dumps(w)) for w in ordered)
            for window in ordered:
                if size <= self.max_bytes:
                    break
                size -= len(json.dumps(window))
                remove(window)
                if window["revision"] > window["sent_revision"]:
                    self.dropped += 1


# -- the manager ---------------------------------------------------------------------------


@dataclass
class CachedSegment:
    id: str
    camera_id: str
    start: datetime
    end: datetime
    path: Path
    size: int


@dataclass
class Active:
    start: datetime
    end: datetime
    kind: str                       # "motion", "object" or "event"
    detail: dict = field(default_factory=dict)
    window_id: str = ""
    revision: int = 1


@dataclass
class Stats:
    ingested: int = 0
    refused: int = 0
    kept: int = 0
    dropped_by_mode: int = 0
    cache_dropped_age: int = 0
    cache_dropped_bytes: int = 0
    spooled_segments: int = 0
    activity_sent: int = 0
    activity_rejected: int = 0
    activity_dropped: int = 0
    uploaded: int = 0
    spool_missing: int = 0
    headroom_events: int = 0
    headroom_deleted: int = 0
    headroom_spool_deleted: int = 0
    last_headroom: datetime | None = None
    last_error: str = ""


class RecordingManager:
    def __init__(
        self,
        *,
        node_id: str,
        producer_id: str,
        policies: dict[str, RecordingPolicy],
        profiles: dict[str, str] | None = None,
        cache_dir: Path,
        spool: Spool,
        uploader: Uploader,
        cache_max_bytes: int,
        cache_max_age_seconds: int,
        headroom_seconds: int,
        fallback_after_seconds: int,
        decision_grace: float = 2.0,
        spool_grace_seconds: float = SPOOL_RISK_GRACE_S,
        outbox_max_bytes: int = OUTBOX_MAX_BYTES,
        outbox_max_age_seconds: int = OUTBOX_MAX_AGE_S,
        ping_interval: float = PING_INTERVAL_S,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        free_bytes: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free,
        probe: Callable[[Path], media.Probe] = media.probe,
    ) -> None:
        self.node_id = node_id
        self.producer_id = producer_id
        self.policies = policies
        self.profiles = profiles or {}
        self.cache_dir = cache_dir
        self.spool = spool
        self.uploader = uploader
        self.cache_max_bytes = cache_max_bytes
        self.cache_max_age = timedelta(seconds=cache_max_age_seconds)
        self.headroom_seconds = headroom_seconds
        self.fallback_after = timedelta(seconds=fallback_after_seconds)
        self.decision_grace = timedelta(seconds=decision_grace)
        self.spool_grace = timedelta(seconds=spool_grace_seconds)
        self.spool_risk_since: datetime | None = None
        self.ping_interval = ping_interval
        self.clock = clock
        self.free_bytes = free_bytes
        self.probe = probe
        self.lock = threading.RLock()
        self.stats = Stats()
        self.pending: dict[str, list[CachedSegment]] = {}
        self.active: dict[str, list[Active]] = {}
        self.writes: deque[tuple[datetime, int]] = deque()
        self.down_since: datetime | None = None
        self.fallback_active = False       # storage unreachable past the threshold (alert)
        self.local_mode_active = False     # unreachable past what the spool holds: decide by mode here
        self.outbox = Outbox(spool.path / "activity", outbox_max_bytes, outbox_max_age_seconds, clock)
        self._last_ping: datetime | None = None
        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o750)
        self._adopt_cache()

    # -- cache ----------------------------------------------------------------------------

    def _camera_dir(self, camera_id: str) -> Path:
        directory = self.cache_dir / camera_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        return directory

    def segment_dir(self, camera_id: str) -> Path:
        """Where capture writes this camera's segments: a private directory beside the cache."""
        directory = self.cache_dir / ".incoming" / camera_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        return directory

    def _accepts(self, camera_id: str, start: datetime, end: datetime) -> bool:
        """The gate every segment passes on its way in: a configured camera and a window that ends
        after it starts. Adding and restarting use the same rule."""
        return valid_camera_id(camera_id) and camera_id in self.policies and end > start

    def _adopt_cache(self) -> None:
        """After a restart, segments an earlier run left in the cache go to the spool, which keeps
        every segment while detection is not built. A leftover that would not be accepted now, such as
        one for a camera no longer configured, is removed: a spool item the storage node refuses for an
        unknown camera would hold back every later upload. Files without a complete record are removed."""
        known: set[Path] = set()
        for record in sorted(self.cache_dir.glob("*/*.json")):
            try:
                data = json.loads(record.read_text("utf-8"))
                path = record.with_suffix(".mp4")
                segment = CachedSegment(record.stem, data["camera_id"], parse_utc(data["start_utc"]),
                                        parse_utc(data["end_utc"]), path, path.stat().st_size)
            except (OSError, ValueError, KeyError):
                continue
            if not self._accepts(segment.camera_id, segment.start, segment.end):
                record.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
                with self.lock:
                    self.stats.refused += 1
                continue
            known.update({record, path})
            with self.lock:
                self._to_spool_segment(segment)
        for leftover in self.cache_dir.rglob("*"):
            if leftover.is_file() and leftover not in known:
                leftover.unlink(missing_ok=True)

    def ingest(self, camera_id: str, path: Path, closed_utc: datetime) -> CachedSegment | None:
        """Capture's hand-over: probe the closed file and register it. The window is the close
        time minus the measured duration."""
        try:
            info = self.probe(path)
        except media.MediaError as exc:
            with self.lock:
                self.stats.refused += 1
                self.stats.last_error = f"segment refused: {exc}"[:200]
            path.unlink(missing_ok=True)
            return None
        end = from_ms(to_ms(closed_utc))
        return self.add_segment(camera_id, path, end - timedelta(milliseconds=round(info.duration_s * 1000)), end)

    def add_segment(self, camera_id: str, path: Path, start: datetime, end: datetime) -> CachedSegment | None:
        if not self._accepts(camera_id, start, end):
            with self.lock:
                self.stats.refused += 1
            path.unlink(missing_ok=True)
            return None
        start, end = from_ms(to_ms(start)), from_ms(to_ms(end))
        segment_id = uuid7(to_ms(end))
        target = self._camera_dir(camera_id) / f"{segment_id}.mp4"
        _move(path, target)
        segment = CachedSegment(segment_id, camera_id, start, end, target, target.stat().st_size)
        _write_json(target.with_suffix(".json"), {"camera_id": camera_id, "start_utc": format_utc(start),
                                                  "end_utc": format_utc(end)})
        with self.lock:
            self.stats.ingested += 1
            self.writes.append((self.clock(), segment.size))
            # Detection is not built, so no mode can judge a segment yet: every mode spools every
            # closed segment, the same as mode all.
            self._to_spool_segment(segment)
        return segment

    # -- triggers -------------------------------------------------------------------------

    def mark_active(self, camera_id: str, start: datetime, end: datetime, kind: str = "motion",
                    detail: dict | None = None) -> None:
        """Report that ``kind`` ("motion", "object" or "event") was active from start to end. Call again
        with a later end while it continues: the window keeps its id and its revision rises. ``detail``
        may carry motion_score, event_ids, objects and model for the clip's trigger and the window's
        label. Every change is queued for storage in the outbox."""
        if kind not in KINDS:
            raise ValueError("kind must be motion, object or event")
        if end < start:
            raise ValueError("end before start")
        detail = detail or {}
        with self.lock:
            entries = self.active.setdefault(camera_id, [])
            for entry in entries:
                if entry.kind == kind and start <= entry.end + MERGE_GAP and end >= entry.start - MERGE_GAP:
                    before = (entry.start, entry.end, json.dumps(entry.detail, sort_keys=True))
                    entry.start, entry.end = min(entry.start, start), max(entry.end, end)
                    self._merge_detail(entry.detail, detail)
                    if (entry.start, entry.end, json.dumps(entry.detail, sort_keys=True)) != before:
                        entry.revision += 1
                        self.outbox.put(camera_id, entry)
                    return
            entry = Active(start, end, kind, dict(detail), window_id=uuid7(to_ms(start)))
            entries.append(entry)
            self.outbox.put(camera_id, entry)

    @staticmethod
    def _merge_detail(into: dict, extra: dict) -> None:
        if "motion_score" in extra:
            into["motion_score"] = max(into.get("motion_score", 0.0), extra["motion_score"])
        for key in ("event_ids", "objects"):
            for value in extra.get(key, []):
                if value not in into.setdefault(key, []):
                    into[key].append(value)
        if "model" in extra:
            into["model"] = extra["model"]

    # -- deciding -------------------------------------------------------------------------

    def _decide(self, now: datetime) -> None:
        for camera_id, segments in list(self.pending.items()):
            policy = self.policies[camera_id]
            want = MODE_KINDS.get(policy.mode, ())
            pre, post = timedelta(seconds=policy.pre_capture_seconds), timedelta(seconds=policy.post_capture_seconds)
            remaining: list[CachedSegment] = []
            for segment in sorted(segments, key=lambda s: s.start):
                hits = [a for a in self.active.get(camera_id, [])
                        if a.kind in want and a.start - pre < segment.end and a.end + post > segment.start]
                if hits:
                    self._keep(segment, hits)
                elif now >= segment.end + pre + self.decision_grace:
                    segment.path.with_suffix(".json").unlink(missing_ok=True)
                    segment.path.unlink(missing_ok=True)
                    self.stats.dropped_by_mode += 1
                else:
                    remaining.append(segment)
            self.pending[camera_id] = remaining
            horizon = now - self.cache_max_age - HOUR
            self.active[camera_id] = [a for a in self.active.get(camera_id, []) if a.end > horizon]

    def _clip_metadata(self, segment: CachedSegment, hits: list[Active], file_info: tuple[str, int, int]) -> dict:
        sha256, size, init = file_info
        info = self.probe(segment.path)
        policy = self.policies[segment.camera_id]
        start_ms, end_ms = to_ms(segment.start), to_ms(segment.end)
        if hits:
            first = min(a.start for a in hits) - timedelta(seconds=policy.pre_capture_seconds)
            last = max(a.end for a in hits) + timedelta(seconds=policy.post_capture_seconds)
            req_start, req_end = max(to_ms(first), start_ms), min(to_ms(last), end_ms)
            detail: dict = {}
            for hit in hits:
                self._merge_detail(detail, hit.detail)
            objects = detail.get("objects", [])
            if any(h.kind in ("event", "object") for h in hits) and objects and detail.get("model"):
                trigger: dict = {"kind": "object", "objects": objects, "model": detail["model"]}
            else:
                trigger = {"kind": "motion"}
            if "motion_score" in detail:
                trigger["motion_score"] = detail["motion_score"]
            if detail.get("event_ids"):
                trigger["event_ids"] = detail["event_ids"]
        else:
            req_start, req_end, trigger = start_ms, end_ms, {"kind": "segment"}
        metadata = {
            "version": 1, "producer_id": self.producer_id, "node_id": self.node_id, "clip_id": uuid7(end_ms),
            "camera_id": segment.camera_id, "start_utc": format_utc(segment.start), "end_utc": format_utc(segment.end),
            "precision": "millisecond", "duration_ms": end_ms - start_ms, "byte_length": size,
            "init_byte_length": init, "sha256": sha256, "container": "mp4", "video_codec": info.video_codec,
            "created_utc": format_utc(self.clock()),
            "source": {"profile": self.profiles.get(segment.camera_id, "main")}, "trigger": trigger,
            "alignment": {"requested_start_utc": format_utc(from_ms(req_start)),
                          "requested_end_utc": format_utc(from_ms(req_end)),
                          "start_shift_ms": req_start - start_ms, "end_shift_ms": end_ms - req_end,
                          "first_keyframe_offset_ms": 0},
        }
        if info.audio_codec:
            metadata["audio_codec"] = info.audio_codec
        return metadata

    def _file_facts(self, segment: CachedSegment) -> tuple[str, int, int]:
        digest, size = media.sha256_and_size(segment.path)
        return digest, size, media.init_length(segment.path)

    def _keep(self, segment: CachedSegment, hits: list[Active]) -> None:
        try:
            metadata = self._clip_metadata(segment, hits, self._file_facts(segment))
            self.spool.add("clip", segment.camera_id, segment.start, segment.end, segment.path, metadata["clip_id"],
                           metadata)
            segment.path.with_suffix(".json").unlink(missing_ok=True)
            self.stats.kept += 1
        except (media.MediaError, OSError) as exc:
            self.stats.refused += 1
            self.stats.last_error = f"segment refused: {type(exc).__name__}"
            segment.path.with_suffix(".json").unlink(missing_ok=True)
            segment.path.unlink(missing_ok=True)

    def _to_spool_segment(self, segment: CachedSegment) -> None:
        try:
            digest, size, init = self._file_facts(segment)
            metadata = {"segment_id": segment.id, "camera_id": segment.camera_id, "node_id": self.node_id,
                        "start_utc": format_utc(segment.start), "end_utc": format_utc(segment.end),
                        "profile": self.profiles.get(segment.camera_id, "main"), "init_byte_length": init,
                        "sha256": digest, "byte_length": size}
            self.spool.add("segment", segment.camera_id, segment.start, segment.end, segment.path, segment.id,
                           metadata)
            segment.path.with_suffix(".json").unlink(missing_ok=True)
            self.stats.spooled_segments += 1
        except (media.MediaError, OSError) as exc:
            self.stats.refused += 1
            self.stats.last_error = f"segment refused: {type(exc).__name__}"
            segment.path.with_suffix(".json").unlink(missing_ok=True)
            segment.path.unlink(missing_ok=True)

    # -- link and fallback ----------------------------------------------------------------

    def report_link(self, ok: bool, now: datetime | None = None) -> None:
        now = now or self.clock()
        with self.lock:
            if ok:
                self.down_since = None
                self.fallback_active = False
                self.local_mode_active = False
            elif self.down_since is None:
                self.down_since = now

    def _spool_nearly_full(self, now: datetime) -> bool:
        """True when the spool is close to dropping footage: bytes or the age of its oldest item."""
        if self.spool.total_bytes() >= LOCAL_MODE_FULL_RATIO * self.spool.max_bytes:
            return True
        items = self.spool.items()
        if not items:
            return False
        oldest = min(item.end for item in items)
        return now - oldest >= LOCAL_MODE_FULL_RATIO * self.spool.max_age

    def _update_fallback(self, now: datetime) -> None:
        down = self.down_since is not None and now - self.down_since >= self.fallback_after
        self.fallback_active = down
        self.local_mode_active = down and (self.local_mode_active or self._spool_nearly_full(now))

    # -- retention and headroom -----------------------------------------------------------

    def write_rate(self, now: datetime | None = None) -> float:
        """Bytes per second written to the cache over the last ten minutes."""
        now = now or self.clock()
        while self.writes and (now - self.writes[0][0]).total_seconds() > WRITE_RATE_WINDOW_S:
            self.writes.popleft()
        if not self.writes:
            return 0.0
        span = max(10.0, min(WRITE_RATE_WINDOW_S, (now - self.writes[0][0]).total_seconds()))
        return sum(size for _, size in self.writes) / span

    def _drop_pending(self, segment: CachedSegment) -> None:
        segment.path.with_suffix(".json").unlink(missing_ok=True)
        segment.path.unlink(missing_ok=True)

    def _cache_retention(self, now: datetime) -> None:
        for camera_id, segments in list(self.pending.items()):
            kept = []
            for segment in segments:
                if now - segment.end > self.cache_max_age:
                    self._drop_pending(segment)
                    self.stats.cache_dropped_age += 1
                else:
                    kept.append(segment)
            self.pending[camera_id] = kept
        everything = sorted((s for v in self.pending.values() for s in v), key=lambda s: s.start)
        total = sum(s.size for s in everything)
        for segment in everything:
            if total <= self.cache_max_bytes:
                break
            self._drop_pending(segment)
            self.pending[segment.camera_id].remove(segment)
            total -= segment.size
            self.stats.cache_dropped_bytes += 1

    def _headroom(self, now: datetime) -> None:
        """Free space under ``headroom_seconds`` of write rate: delete, at most the oldest hour of
        footage per tick, cache first. The spool holds the only copy of footage storage has not
        received, and the filesystem may be short for reasons unrelated to Picket (a large download), so it is
        touched last: once the cache has nothing left, the node raises ``spool-at-risk`` and
        deletes from the spool only after the condition has stood for ``spool_grace`` seconds."""
        rate = self.write_rate(now)
        if rate <= 0 or self.free_bytes(self.cache_dir) >= rate * self.headroom_seconds:
            self.spool_risk_since = None
            return
        self.stats.headroom_events += 1
        self.stats.last_headroom = now
        cached = [s for v in self.pending.values() for s in v]
        if cached:
            cutoff = min(s.start for s in cached) + HOUR
            for segment in [s for s in cached if s.start < cutoff]:
                self._drop_pending(segment)
                self.pending[segment.camera_id].remove(segment)
                self.stats.headroom_deleted += 1
            return
        same_device = self.spool.path.exists() and os.stat(self.spool.path).st_dev == os.stat(self.cache_dir).st_dev
        spooled = self.spool.items() if same_device else []
        if not spooled:
            return
        if self.spool_risk_since is None:
            self.spool_risk_since = now
        if now - self.spool_risk_since < self.spool_grace:
            return
        cutoff = spooled[0].start + HOUR
        for item in [i for i in spooled if i.start < cutoff]:
            self.spool.remove(item)
            self.stats.headroom_deleted += 1
            self.stats.headroom_spool_deleted += 1

    # -- periodic work --------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> None:
        """Decisions, retention, headroom, the reachability probe and the fallback state."""
        now = now or self.clock()
        with self.lock:
            self._update_fallback(now)
            self._decide(now)
            self._cache_retention(now)
            self._headroom(now)
            self.spool.enforce(now)
            probe_due = self._last_ping is None or (now - self._last_ping).total_seconds() >= self.ping_interval
        if probe_due:
            ok = self.uploader.ping()
            with self.lock:
                self._last_ping = now
            self.report_link(ok, now)
            with self.lock:
                self._update_fallback(now)

    def drain(self, max_items: int | None = None) -> int:
        """Upload the spool oldest first. Stops at the first transient failure so order holds."""
        self.drain_activity()
        sent = 0
        # Take one ordered snapshot. Re-sorting the entire spool after every receipt makes a
        # long outage drain quadratic in the number of segments.
        queue = self.spool.items()
        for item in queue:
            if max_items is not None and sent >= max_items:
                break
            try:
                upload = self.uploader.put_segment if item.kind == "segment" else self.uploader.put_clip
                receipt = upload(item.path, item.metadata)
                self._check_receipt(receipt, item)
            except UploadRejected as exc:
                self.spool.reject(item)
                with self.lock:
                    self.stats.last_error = f"upload refused: {exc}"[:200]
                continue
            except SpoolFileMissing:
                # Nothing was sent and the link is fine: count the loss, drop the record, go on.
                log.warning("spooled file missing: item %s, camera %s; dropped from the spool",
                            item.id, item.camera_id)
                self.spool.remove(item)
                with self.lock:
                    self.stats.spool_missing += 1
                    self.stats.last_error = "spooled file missing"
                continue
            except (UploadError, OSError) as exc:
                with self.lock:
                    self.stats.last_error = f"upload failed: {type(exc).__name__}"
                break
            self.spool.remove(item)
            with self.lock:
                self.stats.uploaded += 1
            self.report_link(True)
            sent += 1
        return sent

    def drain_activity(self) -> int:
        """Send dirty activity windows, per camera in batches. Stops at the first transient failure."""
        sent = 0
        for camera_id, windows in self.outbox.dirty().items():
            for offset in range(0, len(windows), BATCH):
                batch = windows[offset:offset + BATCH]
                try:
                    self.uploader.post_activity(uuid7(), camera_id, batch)
                except UploadRejected as exc:
                    dropped = self.outbox.discard(batch)
                    with self.lock:
                        self.stats.activity_rejected += dropped
                        self.stats.last_error = f"activity refused: {exc}"[:200]
                    continue
                except (UploadError, OSError) as exc:
                    with self.lock:
                        self.stats.last_error = f"activity upload failed: {type(exc).__name__}"
                    return sent
                self.outbox.acknowledge(batch)
                sent += len(batch)
                with self.lock:
                    self.stats.activity_sent += len(batch)
        self.outbox.enforce()
        with self.lock:
            self.stats.activity_dropped = self.outbox.dropped
        return sent

    @staticmethod
    def _check_receipt(receipt: Receipt, item: SpoolItem) -> None:
        wanted = item.metadata
        if receipt.sha256 != wanted["sha256"] or receipt.byte_length != wanted["byte_length"]:
            raise UploadError("the receipt does not match the item")

    # -- reporting ------------------------------------------------------------------------

    def coverage(self, camera_id: str, since: datetime | None = None, until: datetime | None = None,
                 tolerance: timedelta = COVERAGE_TOLERANCE) -> tuple[list[tuple[datetime, datetime]],
                                                                       list[tuple[datetime, datetime]]]:
        """What this node itself still holds for a camera (cache and spool): merged intervals and
        the gaps between them. Time before the first or after the last interval is not a gap."""
        with self.lock:
            spans = [(s.start, s.end) for s in self.pending.get(camera_id, [])]
            spans += [(i.start, i.end) for i in self.spool.items() if i.camera_id == camera_id]
        spans = [(a, b) for a, b in spans if (until is None or a < until) and (since is None or b > since)]
        merged: list[tuple[datetime, datetime]] = []
        for start, end in sorted(spans):
            if merged and start - merged[-1][1] <= tolerance:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged, [(a[1], b[0]) for a, b in zip(merged, merged[1:])]

    def conditions(self, now: datetime | None = None) -> list[tuple[str, str]]:
        now = now or self.clock()
        found: list[tuple[str, str]] = []
        with self.lock:
            if self.fallback_active:
                found.append(("storage-unreachable", "Storage is unreachable; segments wait in the spool."))
            if self.local_mode_active:
                found.append(("local-mode-fallback", "Storage has been unreachable longer than the spool can hold; "
                                                     "new segments still go to the spool until it answers."))
            recent = timedelta(seconds=ALERT_WINDOW_S)
            if self.spool.last_drop is not None and now - self.spool.last_drop < recent:
                found.append(("spool-dropping", "The spool is full or expired; the oldest footage was dropped."))
            if self.stats.last_headroom is not None and now - self.stats.last_headroom < recent:
                found.append(("cache-headroom-low", "Free space on the cache filesystem is low; the oldest footage was deleted."))
            if self.spool_risk_since is not None:
                found.append(("spool-at-risk", "Free space is low and only spooled footage is left to delete; "
                                               "free space on the spool filesystem or the oldest spooled footage goes."))
            if self.spool.rejected:
                found.append(("spool-rejected", "Storage refused spooled items; they are set aside for the operator."))
        return found

    def state(self, now: datetime | None = None) -> dict:
        now = now or self.clock()
        with self.lock:
            cached = [s for v in self.pending.values() for s in v]
            stats = self.stats
            return {
                "fallback_active": self.fallback_active,
                "local_mode_active": self.local_mode_active,
                "activity": {"pending": self.outbox.pending(), "sent": stats.activity_sent,
                             "rejected": stats.activity_rejected, "dropped": stats.activity_dropped},
                "storage_down_since_utc": self.down_since.isoformat() if self.down_since else "",
                "write_bytes_per_second": round(self.write_rate(now), 1),
                "cache": {"segments": len(cached), "bytes": sum(s.size for s in cached),
                          "dropped_age": stats.cache_dropped_age, "dropped_bytes": stats.cache_dropped_bytes},
                "spool": {"items": len(self.spool.items()), "bytes": self.spool.total_bytes(),
                          "dropped_age": self.spool.dropped_age, "dropped_bytes": self.spool.dropped_bytes,
                          "rejected": self.spool.rejected, "rejected_pruned": self.spool.rejected_pruned,
                          "missing": stats.spool_missing,
                          "rejected_held": self.spool.rejected_held()[0],
                          "rejected_held_bytes": self.spool.rejected_held()[1]},
                "ingested": stats.ingested, "kept": stats.kept, "dropped_by_mode": stats.dropped_by_mode,
                "spooled_segments": stats.spooled_segments, "uploaded": stats.uploaded,
                "refused": stats.refused, "headroom_events": stats.headroom_events,
                "headroom_deleted": stats.headroom_deleted,
                "headroom_spool_deleted": stats.headroom_spool_deleted, "last_error": stats.last_error,
            }
