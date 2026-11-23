"""Durable backup pins on immutable committed segments and clips (ADR-0014).

A pin is a small file ``<root>/.pins/<backup_id>/<segment_id>`` that names one
published item. Retention never removes a pinned item, so a backup can copy it
outside any lock. Two limits keep pins from starving the recorder:

  * a byte limit over all live pins: a pin that would exceed it is refused, and
    nothing of that request is kept
  * a maximum age: a pin older than that is ignored and then swept, so a backup
    that crashed or was forgotten cannot hold space forever

Pin changes and retention removals serialize on an advisory file lock, which also
works across processes (the backup command runs apart from the node service).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from . import media
from .timeutil import format_utc, parse_utc

DEFAULT_MAX_AGE_SECONDS = 6 * 3600
DEFAULT_MAX_BYTES = 1 << 30
FOLDER = ".pins"
LOCK = ".lock"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class PinRefused(RuntimeError):
    """The pin would exceed the byte limit, or its names are unsafe."""


@dataclass(frozen=True)
class Pin:
    backup_id: str
    segment_id: str
    relative_path: str
    byte_length: int
    created_utc: datetime


@contextlib.contextmanager
def locked(root: Path) -> Iterator[None]:
    """The publication/deletion lock for pins. Hold it only for short metadata work."""
    folder = root / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the lock


def _check_name(value: str, what: str) -> None:
    if not _NAME.match(value):
        raise PinRefused(f"unsafe {what}: {value!r}")


def _read(path: Path, backup_id: str) -> Pin:
    """An unreadable pin file still protects its item (the name is the segment ID); its
    age then comes from the file time, so it also expires."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Pin(backup_id, path.name, str(data["relative_path"]), int(data["byte_length"]),
                   parse_utc(data["created_utc"]))
    except (OSError, ValueError, KeyError, TypeError):
        try:
            created = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            created = datetime.fromtimestamp(0, timezone.utc)
        return Pin(backup_id, path.name, "", 0, created)


def _all(root: Path) -> list[Pin]:
    """Every pin file, expired or not."""
    pins: list[Pin] = []
    folder = root / FOLDER
    if not folder.is_dir():
        return pins
    for backup in sorted(p for p in folder.iterdir() if p.is_dir()):
        for entry in sorted(p for p in backup.iterdir() if p.is_file() and not p.name.startswith(".")):
            pins.append(_read(entry, backup.name))
    return pins


def list_pins(root: Path, now: datetime | None = None,
              max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> list[Pin]:
    """Live pins: those younger than the maximum age."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=max_age_seconds)
    return [pin for pin in _all(root) if pin.created_utc > cutoff]


def pinned_ids(root: Path, now: datetime | None = None,
               max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> set[str]:
    return {pin.segment_id for pin in list_pins(root, now, max_age_seconds)}


def pinned_bytes(root: Path, now: datetime | None = None,
                 max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> int:
    return sum(pin.byte_length for pin in list_pins(root, now, max_age_seconds))


def add(root: Path, backup_id: str, items: list[tuple[str, str, int]], *, max_bytes: int = DEFAULT_MAX_BYTES,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS, now: datetime | None = None) -> None:
    """Pin (segment_id, relative_path, byte_length) items for one backup, all or none.

    The caller holds locked(root) when it also has to check that the items still
    exist, so that retention cannot remove one between the check and the pin."""
    now = now or datetime.now(timezone.utc)
    _check_name(backup_id, "backup id")
    for segment_id, _relative, _size in items:
        _check_name(segment_id, "segment id")
    with locked(root):
        current = pinned_bytes(root, now, max_age_seconds)
        already = {(p.backup_id, p.segment_id) for p in list_pins(root, now, max_age_seconds)}
        extra = sum(size for segment_id, _r, size in items if (backup_id, segment_id) not in already)
        if current + extra > max_bytes:
            raise PinRefused(f"pins would hold {current + extra} bytes, over the limit of {max_bytes}")
        folder = root / FOLDER / backup_id
        folder.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        try:
            for segment_id, relative, size in items:
                target = folder / segment_id
                temporary = folder / f".{segment_id}.tmp"
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump({"relative_path": relative, "byte_length": size, "created_utc": format_utc(now)},
                              stream, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
                written.append(target)
            media.fsync_dir(folder)
            media.fsync_dir(root / FOLDER)
        except BaseException:
            for path in written:
                path.unlink(missing_ok=True)
            raise


def release(root: Path, backup_id: str) -> int:
    """Drop every pin of one backup. Returns how many pin files were removed."""
    _check_name(backup_id, "backup id")
    with locked(root):
        folder = root / FOLDER / backup_id
        if not folder.is_dir():
            return 0
        count = sum(1 for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
        shutil.rmtree(folder)
        media.fsync_dir(root / FOLDER)
        return count


def expire(root: Path, now: datetime | None = None, max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> list[str]:
    """Sweep pins older than the maximum age, and leftover temporary files. Returns backup IDs
    that lost at least one pin."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=max_age_seconds)
    folder = root / FOLDER
    touched: set[str] = set()
    if not folder.is_dir():
        return []
    with locked(root):
        for backup in sorted(p for p in folder.iterdir() if p.is_dir()):
            for entry in sorted(p for p in backup.iterdir() if p.is_file()):
                if entry.name.startswith(".") or _read(entry, backup.name).created_utc <= cutoff:
                    entry.unlink(missing_ok=True)
                    touched.add(backup.name)
            with contextlib.suppress(OSError):
                backup.rmdir()
    return sorted(touched)
