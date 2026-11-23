"""Retention: age, per-camera quota and the filesystem reserve, in that order.

  1. continuous segments older than max_age_days, oldest first
  2. continuous segments above each camera's byte limit, oldest first
  3. while free space is under the reserve, the oldest continuous segment anywhere

Clips follow their own limits, applied after the matching continuous step: clips older
than clips_max_age_days, then the oldest clips while all clips together exceed
clips_max_bytes (reasons "clip-age" and "clip-quota"). A policy without clip limits leaves
clips alone. The reserve step never removes a clip.

A segment or clip under a live backup pin (pins.py) is skipped by every step. When pins
leave the reserve unrestored, the outcome says so (pinned_blocked) next to pressure.

Every removal stays inside the media root: the resolved path must lie under the
root's resolved path, or the removal is refused. Retention runs only over an index
built from a verified root, so a partial view never decides what to delete.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
import json
from datetime import datetime, timedelta
from pathlib import Path

from . import pins
from .index import Index
from .timeutil import parse_utc


@dataclass(frozen=True)
class Policy:
    max_age_days: int
    max_bytes_per_camera: int
    reserve_bytes: int
    pin_max_age_seconds: int = pins.DEFAULT_MAX_AGE_SECONDS
    clips_max_age_days: int | None = None    # None: clips are not aged out
    clips_max_bytes: int | None = None       # None: clips have no byte limit


@dataclass
class Outcome:
    removed: list[tuple[str, str]] = field(default_factory=list)   # (segment_id, reason)
    pressure: bool = False                                         # reserve could not be restored
    pinned_blocked: bool = False                                   # ... and pinned segments were skipped
    pinned_skipped: list[str] = field(default_factory=list)        # segment IDs kept by a backup pin
    free_bytes_after: int = 0


def free_bytes(root: Path) -> int:
    st = os.statvfs(root)
    return st.f_bavail * st.f_frsize


def tombstone(root: Path, segment_id: str, relative: str, reason: str) -> Path:
    """Record the intent to remove a segment before anything is deleted (ADR-0014).
    A crash after this point is finished by replay_tombstones on the next start."""
    folder = root / ".tombstones"
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / f"{segment_id}.json"
    marker.write_text(json.dumps({"segment_id": segment_id, "relative_path": relative, "reason": reason},
                                 sort_keys=True) + "\n", encoding="utf-8")
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return marker


def replay_tombstones(root: Path) -> list[str]:
    """Finish removals that were recorded but may not have completed. Returns segment IDs."""
    folder = root / ".tombstones"
    done: list[str] = []
    if not folder.is_dir():
        return done
    for marker in sorted(folder.glob("*.json")):
        data = json.loads(marker.read_text(encoding="utf-8"))
        _remove(root, data["relative_path"])
        marker.unlink()
        done.append(data["segment_id"])
    return done


def _remove(root: Path, relative: str) -> None:
    target = (root / relative).resolve()
    base = root.resolve()
    if base not in target.parents:
        raise RuntimeError(f"refusing to remove a path outside the media root: {relative}")
    sidecar = target.with_suffix(".json")
    for path in (target, sidecar):
        if path.exists() or path.is_symlink():
            path.unlink()
    parent = target.parent
    fd = os.open(parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def apply(root: Path, index: Index, policy: Policy, now: datetime) -> Outcome:
    outcome = Outcome()

    pins.expire(root, now, policy.pin_max_age_seconds)

    def drop(segment_id: str, relative: str, reason: str) -> bool:
        """Remove one segment unless a live pin holds it. The pin check and the removal run
        under the pin lock, so a backup cannot pin it in between."""
        with pins.locked(root):
            if segment_id in pins.pinned_ids(root, now, policy.pin_max_age_seconds):
                if segment_id not in outcome.pinned_skipped:
                    outcome.pinned_skipped.append(segment_id)
                return False
            tombstone(root, segment_id, relative, reason)
            _remove(root, relative)
            (root / ".tombstones" / f"{segment_id}.json").unlink(missing_ok=True)
            index.forget(segment_id)
        outcome.removed.append((segment_id, reason))
        return True

    # 1. Age. Rows are ordered by start time, so the oldest come first.
    cutoff = now - timedelta(days=policy.max_age_days)
    for segment_id, relative, _size in index.continuous_oldest_first():
        start = index.db.execute("SELECT start_utc FROM segments WHERE segment_id=?", (segment_id,)).fetchone()[0]
        if parse_utc(start) < cutoff:
            drop(segment_id, relative, "age")

    # 1b. Clip age.
    if policy.clips_max_age_days is not None:
        clip_cutoff = now - timedelta(days=policy.clips_max_age_days)
        for segment_id, relative, _size, start in index.clips_oldest_first():
            if parse_utc(start) < clip_cutoff:
                drop(segment_id, relative, "clip-age")

    # 2. Per-camera byte limit.
    cameras = {row[0] for row in index.db.execute("SELECT DISTINCT camera_id FROM segments WHERE kind='continuous'")}
    for camera in sorted(cameras):
        rows = index.continuous_oldest_first(camera)
        total = sum(size for _segment, _path, size in rows)
        for segment_id, relative, size in rows:
            if total <= policy.max_bytes_per_camera:
                break
            drop(segment_id, relative, "camera-quota")
            total -= size

    # 2b. Clip byte limit, over all clips together. A pinned clip stays and still counts.
    if policy.clips_max_bytes is not None:
        clips = index.clips_oldest_first()
        total = sum(size for _segment, _path, size, _start in clips)
        for segment_id, relative, size, _start in clips:
            if total <= policy.clips_max_bytes:
                break
            if drop(segment_id, relative, "clip-quota"):
                total -= size

    # 3. Filesystem reserve, across cameras.
    free = free_bytes(root)
    held_in_reserve = False
    for segment_id, relative, size in index.continuous_oldest_first():
        if free >= policy.reserve_bytes:
            break
        if drop(segment_id, relative, "reserve"):
            free = free_bytes(root)
        else:
            held_in_reserve = True
    if free < policy.reserve_bytes:
        outcome.pressure = True
        outcome.pinned_blocked = held_in_reserve
    outcome.free_bytes_after = free
    return outcome
