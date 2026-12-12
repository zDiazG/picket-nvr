"""Storage node backup and restore (M1.8, ADR-0014).

``create`` writes one tar archive holding:

  * an online SQLite backup of every ``*.sqlite3`` in the state directory except the
    media index, which is derived and rebuilt by ``reindex``
  * the configuration file and its drop-ins
  * optionally selected clips, copied under durable pins (pins.py), outside any lock,
    and verified against their sidecar checksums
  * optionally the continuous media of one camera for a time range. These files are copied
    without pins, because pins are written into the live media root; a selected file that
    is missing or changes size refuses the archive
  * ``manifest.json``: every file with SHA-256 and size, the instance ID, the creation
    time, the format version and the NAMES of credential files that existed

Credential contents are never read. Recording and retention keep running: SQLite is
copied with the online backup API, and clips are protected by pins, not by stopping
anything. The archive is written under a temporary name, flushed and renamed, and the
pins are released only after that. A backup is a checkpoint of this node, not an atomic
snapshot across roles.

``verify`` checks the manifest and every checksum. ``restore`` refuses before it writes
anything when the archive is damaged, when no media root is given, when the media root is
the live root named in the archive, when its instance differs from the media marker,
or when the target is not empty and ``--replace`` was not given. Old state is moved
aside with a timestamp, never deleted. Exit codes: 0 ok, 3 restored with warnings,
2 refused.

The manifest and its checksums detect damage and partial copies. They are not a
signature: someone who can rewrite the archive can rewrite the manifest too.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable

from . import config as config_module, media, pins
from . import root as root_checks
from .ids import valid_camera_id
from .timeutil import format_utc, parse_utc

FORMAT = 1
INDEX_NAME = "index.sqlite3"
MANIFEST = "manifest.json"
EXIT_OK, EXIT_REFUSED, EXIT_WARNINGS = 0, 2, 3
_MAX_MANIFEST = 16 * 1024 * 1024
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_KINDS = {"state": "database", "config": "config", "media": "clip"}


class BackupError(RuntimeError):
    """The operation is refused or the archive is not trustworthy. Exit code 2."""


# ---------------------------------------------------------------- helpers

def _sha256_stream(stream, sink=None) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    while True:
        block = stream.read(1024 * 1024)
        if not block:
            return digest.hexdigest(), size
        digest.update(block)
        size += len(block)
        if sink is not None:
            sink.write(block)


def _file_digest(path: Path) -> tuple[str, int]:
    with path.open("rb") as stream:
        return _sha256_stream(stream)


def _safe_relative(text: str, what: str) -> PurePosixPath:
    path = PurePosixPath(text)
    if not text or path.is_absolute() or ".." in path.parts or "\x00" in text:
        raise BackupError(f"unsafe {what}: {text!r}")
    return path


def _under(root: Path, relative: str, what: str) -> Path:
    """root / relative, refused when it leaves root (symlinks included)."""
    _safe_relative(relative, what)
    target = (root / relative).resolve()
    if root.resolve() not in target.parents:
        raise BackupError(f"{what} leaves the media root: {relative!r}")
    return target


def _flush_copy(source, target: Path, mode: int) -> tuple[str, int]:
    with target.open("wb") as sink:
        result = _sha256_stream(source, sink)
        sink.flush()
        os.fsync(sink.fileno())
    os.chmod(target, mode)
    return result


def _stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%S%fZ")


# ---------------------------------------------------------------- create

def _backup_database(source: Path, target: Path) -> None:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)) as src, \
                contextlib.closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError(f"{source.name}: the copy failed its integrity check")
    except sqlite3.Error as exc:
        raise BackupError(f"{source.name}: online backup failed ({type(exc).__name__})") from exc
    with target.open("rb") as stream:
        os.fsync(stream.fileno())
    os.chmod(target, 0o600)


def _select_clips(root: Path, instance_id: str, clips: list[str], segment_ids: list[str]) -> list[dict]:
    """Resolve the selection to committed items. Each is checked against its sidecar."""
    sidecars: list[Path] = []
    for relative in clips:
        path = _under(root, relative, "clip path")
        if not relative.startswith("clips/") or path.suffix != ".json":
            raise BackupError(f"a clip must be a sidecar path under clips/: {relative!r}")
        sidecars.append(path)
    for segment_id in segment_ids:
        _safe_relative(segment_id, "segment id")
        found = [p for base in ("clips", "continuous") for p in (root / base).rglob(f"{segment_id}.json")]
        if len(found) != 1:
            raise BackupError(f"segment {segment_id} is not a unique committed item")
        sidecars.append(found[0].resolve())
    items, seen = [], set()
    for sidecar in sidecars:
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BackupError(f"sidecar unreadable: {sidecar.name}") from exc
        ok = False
        if isinstance(data, dict):
            try:
                # A clip is named by its clip ID. Clips written before the writer used that ID as
                # segment_id still carry a clip_id that names the file, so they are selected by it.
                segment_id = str(data["segment_id"])
                name = data["clip_id"] if data.get("kind") == "clip" else segment_id
                ok = (data["instance_id"] == instance_id and name == sidecar.stem
                      and str(data["relative_path"]).endswith(".mp4"))
                size, digest, relative = int(data["byte_length"]), str(data["sha256"]), str(data["relative_path"])
            except (KeyError, TypeError, ValueError):
                ok = False
        if not ok:
            raise BackupError(f"sidecar is not a committed item of this instance: {sidecar.name}")
        media_path = _under(root, relative, "media path")
        if media_path.with_suffix(".json") != sidecar:
            raise BackupError(f"sidecar and media path disagree: {sidecar.name}")
        if not media_path.is_file() or media_path.stat().st_size != size:
            raise BackupError(f"media is missing or has the wrong size: {relative}")
        if segment_id in seen:
            continue
        seen.add(segment_id)
        items.append({"segment_id": segment_id, "relative": relative, "size": size, "sha256": digest,
                      "media": media_path, "sidecar": sidecar})
    return items


def _select_range(root: Path, instance_id: str, camera: str, start: datetime, end: datetime) -> list[dict]:
    """The committed continuous segments of one camera that overlap [start, end), oldest first.
    A selected segment whose media is missing or has another size refuses the backup."""
    if not valid_camera_id(camera):
        raise BackupError(f"not a camera ID: {camera!r}")
    if end <= start:
        raise BackupError("the media range is empty: the end must be after the start")
    items = []
    for sidecar in sorted((root / "continuous" / camera).rglob("*.json")):
        # Only the sidecars that overlap the range are checked in full; a segment outside it may be
        # damaged without refusing this backup. Its times decide whether it overlaps, so they must parse.
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            seg_start, seg_end = parse_utc(data["start_utc"]), parse_utc(data["end_utc"])
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            raise BackupError(f"sidecar is not a committed item of this instance: {sidecar.name}") from None
        if seg_end <= start or seg_start >= end:
            continue
        try:
            ok = (data["instance_id"] == instance_id and data["kind"] == "continuous"
                  and data["camera_id"] == camera and data["segment_id"] == sidecar.stem
                  and str(data["relative_path"]).endswith(".mp4"))
            size, digest, relative = int(data["byte_length"]), str(data["sha256"]), str(data["relative_path"])
        except (KeyError, TypeError, ValueError):
            ok = False
        if not ok:
            raise BackupError(f"sidecar is not a committed item of this instance: {sidecar.name}")
        # The root may be a symlink: both sides are compared as resolved paths.
        sidecar = sidecar.resolve()
        media_path = _under(root, relative, "media path")
        if media_path.with_suffix(".json") != sidecar:
            raise BackupError(f"sidecar and media path disagree: {sidecar.name}")
        if not media_path.is_file() or media_path.stat().st_size != size:
            raise BackupError(f"media is missing or has the wrong size: {relative}")
        items.append({"segment_id": data["segment_id"], "relative": relative, "size": size, "sha256": digest,
                      "media": media_path, "sidecar": sidecar})
    if not items:
        raise BackupError(f"no committed media of camera {camera} overlaps the range")
    return items


def create(*, config_path: Path, state_dir: Path, output: Path, dropin_dir: Path | None = None,
           credentials_dir: Path | None = None, clips: list[str] | None = None,
           segment_ids: list[str] | None = None, media_range: tuple[str, datetime, datetime] | None = None,
           pin_max_bytes: int = pins.DEFAULT_MAX_BYTES,
           pin_max_age_seconds: int = pins.DEFAULT_MAX_AGE_SECONDS, now: datetime | None = None,
           on_pinned: Callable[[], None] | None = None) -> dict:
    """Write the archive and return its manifest. ``media_range`` is (camera, start, end): the
    continuous media of that camera overlapping the range, copied without pins. ``on_pinned``
    runs once the selection is fixed and before the copy; tests use it to run retention and
    recording in that window."""
    now = now or datetime.now(timezone.utc)
    cfg = config_module.load(config_path, dropin_dir)
    if not state_dir.is_dir():
        raise BackupError("the state directory does not exist")
    if output.exists():
        raise BackupError("the output file already exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    if media_range is not None and (clips or segment_ids):
        raise BackupError("a media range cannot be combined with clips or segment IDs: back them up separately")
    wanted = bool(clips or segment_ids or media_range)
    if wanted:
        try:
            root_checks.verify(cfg.media_root, cfg.instance_id)
        except root_checks.RootRefused as exc:
            raise BackupError(f"media needs a verified media root: {exc}") from exc

    backup_id = f"backup-{_stamp(now)}-{uuid.uuid4().hex[:8]}"
    staging = Path(tempfile.mkdtemp(prefix=".backup-staging-", dir=output.parent))
    pinned = False
    temporary = output.parent / f".{output.name}.tmp-{os.getpid()}"
    try:
        (staging / "state").mkdir()
        for database in sorted(state_dir.glob("*.sqlite3")):
            if database.name != INDEX_NAME and database.is_file():
                _backup_database(database, staging / "state" / database.name)
        managed = state_dir / "config.d"
        if managed.is_dir():
            (staging / "state" / "config.d").mkdir()
            for extra in sorted(managed.glob("*.toml")):
                shutil.copyfile(extra, staging / "state" / "config.d" / extra.name)

        (staging / "config").mkdir()
        main_name = config_path.name
        shutil.copyfile(config_path, staging / "config" / main_name)
        dropins = dropin_dir if dropin_dir is not None else config_path.with_suffix(".d")
        if dropins.is_dir():
            (staging / "config" / dropins.name).mkdir()
            for extra in sorted(dropins.glob("*.toml")):
                shutil.copyfile(extra, staging / "config" / dropins.name / extra.name)

        credentials = []
        if credentials_dir is not None and credentials_dir.is_dir():
            credentials = sorted(p.name for p in credentials_dir.iterdir() if p.is_file())
        # Logins added through the hub: names only, like the operator's credentials.
        managed_credentials = state_dir / "credentials"
        if managed_credentials.is_dir():
            credentials += sorted(f"state/credentials/{p.name}" for p in managed_credentials.iterdir() if p.is_file())

        if media_range is not None:
            # No pins: they would be written into the live media root, which a backup must not touch.
            items = _select_range(cfg.media_root, cfg.instance_id, *media_range)
            if on_pinned is not None:
                on_pinned()
        elif clips or segment_ids:
            items = _select_clips(cfg.media_root, cfg.instance_id, list(clips or []), list(segment_ids or []))
            pins.add(cfg.media_root, backup_id, [(i["segment_id"], i["relative"], i["size"]) for i in items],
                     max_bytes=pin_max_bytes, max_age_seconds=pin_max_age_seconds, now=now)
            pinned = True
            # A removal that won the race before the pin shows here as a missing file.
            for item in items:
                if not item["media"].is_file() or not item["sidecar"].is_file():
                    raise BackupError(f"{item['relative']} was removed before it could be pinned")
            if on_pinned is not None:
                on_pinned()
        else:
            items = []
        for item in items:
            target = staging / "media" / item["relative"]
            target.parent.mkdir(parents=True, exist_ok=True)
            # A file removed after it was selected refuses the archive; it is never copied short.
            try:
                with item["media"].open("rb") as source:
                    digest, size = _flush_copy(source, target, 0o600)
            except FileNotFoundError:
                raise BackupError(f"{item['relative']} was removed during the backup") from None
            if digest != item["sha256"] or size != item["size"]:
                raise BackupError(f"copy of {item['relative']} does not match its sidecar")
            try:
                shutil.copyfile(item["sidecar"], target.with_suffix(".json"))
            except FileNotFoundError:
                raise BackupError(f"{item['relative']} lost its sidecar during the backup") from None

        files = []
        for path in sorted(p for p in staging.rglob("*") if p.is_file()):
            arc = path.relative_to(staging).as_posix()
            digest, size = _file_digest(path)
            if arc.startswith("state/config.d/"):
                kind = "config"
            elif arc.startswith("media/continuous/"):
                kind = "continuous-sidecar" if arc.endswith(".json") else "continuous-media"
            else:
                kind = _KINDS[arc.split("/", 1)[0]]
                if kind == "clip" and arc.endswith(".json"):
                    kind = "clip-sidecar"
                elif kind == "clip":
                    kind = "clip-media"
            files.append({"path": arc, "kind": kind, "sha256": digest, "size": size})
        manifest = {
            "format": FORMAT,
            "instance_id": cfg.instance_id,
            "created_utc": format_utc(now),
            "backup_id": backup_id,
            "media_root": str(cfg.media_root),
            "config": {"main": main_name, "dropin_dir": dropins.name if dropins.is_dir() else None},
            "excluded": [f"state/{INDEX_NAME}"],
            "credentials": credentials,
            "files": files,
        }
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        with tarfile.open(temporary, "w:") as archive:
            for name in [MANIFEST] + [f["path"] for f in files]:
                info = archive.gettarinfo(str(staging / name), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o600
                with (staging / name).open("rb") as stream:
                    archive.addfile(info, stream)
        os.chmod(temporary, 0o600)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, output)
        media.fsync_dir(output.parent)
        return manifest
    finally:
        temporary.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
        if pinned:
            # After the durable archive, or on failure: never before.
            pins.release(cfg.media_root, backup_id)


# ---------------------------------------------------------------- verify

def _members(archive: tarfile.TarFile) -> dict[str, tarfile.TarInfo]:
    members: dict[str, tarfile.TarInfo] = {}
    for info in archive.getmembers():
        if not info.isreg():
            raise BackupError(f"member is not a regular file: {info.name!r}")
        _safe_relative(info.name, "member name")
        if info.name in members:
            raise BackupError(f"duplicate member: {info.name!r}")
        members[info.name] = info
    return members


def _read_manifest(archive: tarfile.TarFile, members: dict[str, tarfile.TarInfo]) -> dict:
    info = members.get(MANIFEST)
    if info is None:
        raise BackupError("the archive has no manifest")
    if info.size > _MAX_MANIFEST:
        raise BackupError("the manifest is too large")
    stream = archive.extractfile(info)
    try:
        manifest = json.loads(stream.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupError("the manifest is not valid JSON") from exc
    finally:
        stream.close()
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("unknown archive format")
    if not isinstance(manifest.get("instance_id"), str) or not _UUID.match(manifest["instance_id"]):
        raise BackupError("the manifest has no valid instance ID")
    if not isinstance(manifest.get("files"), list) or not isinstance(manifest.get("credentials"), list):
        raise BackupError("the manifest is incomplete")
    config = manifest.get("config")
    if not isinstance(config, dict):
        raise BackupError("the manifest has no configuration section")
    _plain_name(config.get("main"), "configuration file name")
    if config.get("dropin_dir") is not None:
        _plain_name(config["dropin_dir"], "drop-in directory name")
    return manifest


def _plain_name(value, what: str) -> str:
    """A name taken from the manifest, joined to a restore directory. It must be one file name:
    an absolute path or a separator would move the target outside that directory."""
    if not isinstance(value, str) or not 1 <= len(value) <= 255:
        raise BackupError(f"unsafe {what}: {value!r}")
    if value in (".", "..") or "/" in value or "\\" in value or "\x00" in value:
        raise BackupError(f"unsafe {what}: {value!r}")
    return value


def verify(archive_path: Path) -> dict:
    """Check the manifest and every checksum. Returns the manifest or raises BackupError."""
    try:
        archive = tarfile.open(archive_path, "r:")
    except (OSError, tarfile.TarError) as exc:
        raise BackupError(f"the archive cannot be read ({type(exc).__name__})") from exc
    with contextlib.closing(archive):
        try:
            members = _members(archive)
            manifest = _read_manifest(archive, members)
            listed: dict[str, dict] = {}
            for entry in manifest["files"]:
                if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                    raise BackupError("a manifest entry is malformed")
                _safe_relative(entry["path"], "manifest path")
                if entry["path"].split("/", 1)[0] not in _KINDS or entry["path"] in listed:
                    raise BackupError(f"unexpected manifest path: {entry['path']!r}")
                listed[entry["path"]] = entry
            if set(listed) != set(members) - {MANIFEST}:
                raise BackupError("the archive members and the manifest do not match")
            for name, entry in listed.items():
                stream = archive.extractfile(members[name])
                try:
                    digest, size = _sha256_stream(stream)
                finally:
                    stream.close()
                if digest != entry.get("sha256") or size != entry.get("size"):
                    raise BackupError(f"checksum mismatch: {name}")
        except tarfile.TarError as exc:
            raise BackupError(f"the archive is damaged ({type(exc).__name__})") from exc
    return manifest


# ---------------------------------------------------------------- restore

def _fsync_path(path: Path) -> None:
    media.fsync_dir(path)


def _aside(path: Path, stamp: str) -> Path:
    target = path.with_name(f"{path.name}.replaced-{stamp}")
    os.rename(path, target)
    _fsync_path(path.parent)
    return target


def _extract(archive: tarfile.TarFile, info: tarfile.TarInfo, target: Path, entry: dict, mode: int) -> None:
    stream = archive.extractfile(info)
    try:
        digest, size = _flush_copy(stream, target, mode)
    finally:
        stream.close()
    if digest != entry["sha256"] or size != entry["size"]:
        target.unlink(missing_ok=True)
        raise BackupError(f"checksum mismatch while restoring {entry['path']}")


def _link_new(temporary: Path, target: Path) -> bool:
    """Publish temporary at target without ever overwriting. False when target exists."""
    try:
        os.link(temporary, target)
    except FileExistsError:
        return False
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _is_live_root(root: Path, live: Path) -> bool:
    """True when root is the live root, by path or by the same device and inode, or lies inside it."""
    resolved, resolved_live = root.resolve(), live.resolve()
    # A target inside the live root, the live root itself, or a parent that contains it: all three would
    # write into or over live media.
    if resolved == resolved_live or resolved.is_relative_to(resolved_live) or resolved_live.is_relative_to(resolved):
        return True
    try:
        a, b = os.stat(root), os.stat(live)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _media_group(arc: str) -> str:
    """The count group of an archived media file: clips for clips/, continuous for a media range."""
    return "clips" if arc.startswith("media/clips/") else "continuous"


def restore(archive_path: Path, *, state_dir: Path, config_dir: Path, media_root: Path | None = None,
            credentials_dir: Path | None = None, replace: bool = False, now: datetime | None = None) -> dict:
    manifest = verify(archive_path)
    instance_id = manifest["instance_id"]
    # Restore never picks a destination for the operator. The media root is the one the caller names,
    # and it is never the live root the archive was taken from.
    if media_root is None:
        raise BackupError("restore needs --media-root: name a scratch media root")
    root = media_root
    archived = manifest.get("media_root")
    if isinstance(archived, str) and archived and _is_live_root(root, Path(archived)):
        raise BackupError("the media root is the live root named in the archive; restore into a scratch root")
    stamp = _stamp(now)

    # Everything that can refuse runs before the first write.
    media_state, detail = "missing", "media root is not a directory"
    if root.is_dir():
        try:
            marker = root_checks.read_marker(root)
        except root_checks.RootRefused as exc:
            detail = str(exc)
        else:
            if marker.instance_id != instance_id:
                raise BackupError("the archive belongs to another instance than the media root")
            media_state, detail = "intact", "marker matches the archive instance"

    main_name = manifest["config"]["main"]
    drop_name = manifest["config"].get("dropin_dir")
    main_target = config_dir / main_name
    drop_target = config_dir / drop_name if drop_name else None
    state_busy = state_dir.exists() and (not state_dir.is_dir() or any(state_dir.iterdir()))
    config_busy = main_target.exists() or (drop_target is not None and drop_target.exists())
    if (state_busy or config_busy) and not replace:
        raise BackupError("the target is not empty; use --replace to move it aside")

    entries = {e["path"]: e for e in manifest["files"]}
    replaced: list[str] = []
    # Media is counted per group: clips/ and continuous/ (a media range), never mixed.
    counts = {"databases": 0, "config_files": 0}
    for group in ("clips", "continuous"):
        counts.update({f"{group}_restored": 0, f"{group}_skipped_existing": 0, f"{group}_not_restored": 0})
    with contextlib.closing(tarfile.open(archive_path, "r:")) as archive:
        members = _members(archive)

        # 1. clips: additive and idempotent, only into a verified root, never overwriting.
        pairs = [p for p in entries if p.startswith("media/") and p.endswith(".mp4")]
        if media_state != "intact":
            for arc in pairs:
                counts[f"{_media_group(arc)}_not_restored"] += 1
        else:
            for arc in pairs:
                group = _media_group(arc)
                relative = arc[len("media/"):]
                target = _under(root, relative, "media path")
                sidecar_arc = arc[:-4] + ".json"
                if sidecar_arc not in entries:
                    raise BackupError(f"media without a sidecar in the archive: {relative}")
                sidecar_target = target.with_suffix(".json")
                if target.exists() or sidecar_target.exists():
                    counts[f"{group}_skipped_existing"] += 1
                    continue
                media.make_writable_directory(target.parent)
                temp_media = target.parent / f".restore-{os.getpid()}-{target.name}"
                temp_sidecar = target.parent / f".restore-{os.getpid()}-{sidecar_target.name}"
                try:
                    _extract(archive, members[arc], temp_media, entries[arc], 0o640)
                    _extract(archive, members[sidecar_arc], temp_sidecar, entries[sidecar_arc], 0o640)
                    # Sidecar first: a clip is never left without its sidecar.
                    if not _link_new(temp_sidecar, sidecar_target):
                        counts[f"{group}_skipped_existing"] += 1
                        continue
                    if not _link_new(temp_media, target):
                        sidecar_target.unlink(missing_ok=True)
                        counts[f"{group}_skipped_existing"] += 1
                        continue
                finally:
                    temp_media.unlink(missing_ok=True)
                    temp_sidecar.unlink(missing_ok=True)
                media.fsync_dir(target.parent)
                counts[f"{group}_restored"] += 1

        # 2. databases: staged in a sibling directory, then swapped in as one step.
        state_dir.parent.mkdir(parents=True, exist_ok=True)
        staged_state = Path(tempfile.mkdtemp(prefix=f".{state_dir.name}.restore-", dir=state_dir.parent))
        try:
            for arc, entry in entries.items():
                if arc.startswith("state/"):
                    target = staged_state / arc[len("state/"):]
                    target.parent.mkdir(mode=0o700, exist_ok=True)
                    _extract(archive, members[arc], target, entry, 0o600)
                    counts["config_files" if arc.startswith("state/config.d/") else "databases"] += 1
            _fsync_path(staged_state)
            if state_dir.exists():
                if state_busy:
                    replaced.append(str(_aside(state_dir, stamp)))
                else:
                    state_dir.rmdir()
            os.rename(staged_state, state_dir)
            _fsync_path(state_dir.parent)
        except BaseException:
            shutil.rmtree(staged_state, ignore_errors=True)
            raise

        # 3. configuration last: each file is written beside its target and renamed.
        config_dir.mkdir(parents=True, exist_ok=True)
        main_entry = entries.get(f"config/{main_name}")
        if main_entry is None:
            raise BackupError("the archive has no main configuration file")
        staged_drop = None
        if drop_target is not None:
            staged_drop = Path(tempfile.mkdtemp(prefix=f".{drop_target.name}.restore-", dir=config_dir))
            for arc, entry in entries.items():
                if arc.startswith(f"config/{drop_name}/"):
                    _extract(archive, members[arc], staged_drop / arc.rsplit("/", 1)[1], entry, 0o640)
                    counts["config_files"] += 1
            _fsync_path(staged_drop)
        temp_main = config_dir / f".{main_name}.restore-{os.getpid()}"
        _extract(archive, members[main_entry["path"]], temp_main, main_entry, 0o640)
        counts["config_files"] += 1
        if main_target.exists():
            replaced.append(str(_aside(main_target, stamp)))
        os.replace(temp_main, main_target)
        if drop_target is not None and staged_drop is not None:
            if drop_target.exists():
                replaced.append(str(_aside(drop_target, stamp)))
            os.rename(staged_drop, drop_target)
        _fsync_path(config_dir)

    present = set()
    if credentials_dir is not None and credentials_dir.is_dir():
        present = {p.name for p in credentials_dir.iterdir()}
    missing_credentials = sorted(set(manifest["credentials"]) - present)
    warnings = []
    has_media = any(p.startswith("media/") and p.endswith(".mp4") for p in entries)
    if media_state != "intact" and has_media:
        warnings.append(f"media root {media_state}: clips were not restored; initialize media, then reindex")
    if missing_credentials:
        warnings.append("credentials missing: " + ", ".join(missing_credentials))
    return {
        "instance_id": instance_id,
        "created_utc": manifest.get("created_utc"),
        "media": {"state": media_state, "root": str(root), "detail": detail},
        "restored": counts,
        "replaced": replaced,
        "credentials_missing": missing_credentials,
        "reindex": "needed" if media_state == "intact" else "after media is initialized",
        "warnings": warnings,
    }


# ---------------------------------------------------------------- command line

def _media_range(camera: str | None, start: str | None, end: str | None) -> tuple[str, datetime, datetime] | None:
    given = [camera is not None, start is not None, end is not None]
    if not any(given):
        return None
    if not all(given):
        raise BackupError("--camera, --start and --end go together")
    try:
        return camera, parse_utc(start), parse_utc(end)
    except ValueError:
        raise BackupError("--start and --end must be ISO 8601 times with a zone, such as 2026-12-05T10:00:00Z") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m picket_storage.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("create", help="write one backup archive")
    make.add_argument("--config", type=Path, required=True)
    make.add_argument("--dropin-dir", type=Path)
    make.add_argument("--state-dir", type=Path, required=True)
    make.add_argument("--output", type=Path, required=True)
    make.add_argument("--credentials-dir", type=Path, help="read for file names only")
    make.add_argument("--clip", action="append", default=[], metavar="CLIPS/...JSON",
                      help="sidecar path relative to the media root, under clips/")
    make.add_argument("--segment-id", action="append", default=[])
    make.add_argument("--camera", help="with --start and --end: the continuous media of this camera for the range")
    make.add_argument("--start", metavar="ISO8601Z", help="range start, with a zone, e.g. 2026-12-05T10:00:00Z")
    make.add_argument("--end", metavar="ISO8601Z", help="range end, exclusive, with a zone")
    make.add_argument("--pin-max-bytes", type=int, default=pins.DEFAULT_MAX_BYTES)
    make.add_argument("--pin-max-age", type=int, default=pins.DEFAULT_MAX_AGE_SECONDS, metavar="SECONDS")
    check = sub.add_parser("verify", help="check the manifest and every checksum")
    check.add_argument("archive", type=Path)
    back = sub.add_parser("restore", help="restore state, configuration and clips")
    back.add_argument("archive", type=Path)
    back.add_argument("--state-dir", type=Path, required=True)
    back.add_argument("--config-dir", type=Path, required=True)
    back.add_argument("--media-root", type=Path,
                      help="required: a scratch media root; the live root named in the archive is refused")
    back.add_argument("--credentials-dir", type=Path)
    back.add_argument("--replace", action="store_true", help="move existing state and configuration aside")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            manifest = create(config_path=args.config, state_dir=args.state_dir, output=args.output,
                              dropin_dir=args.dropin_dir, credentials_dir=args.credentials_dir, clips=args.clip,
                              segment_ids=args.segment_id, media_range=_media_range(args.camera, args.start, args.end),
                              pin_max_bytes=args.pin_max_bytes, pin_max_age_seconds=args.pin_max_age)
            print(json.dumps({"archive": str(args.output), "files": len(manifest["files"]),
                              "backup_id": manifest["backup_id"]}))
            return EXIT_OK
        if args.command == "verify":
            manifest = verify(args.archive)
            print(json.dumps({"ok": True, "files": len(manifest["files"]), "instance_id": manifest["instance_id"]}))
            return EXIT_OK
        report = restore(args.archive, state_dir=args.state_dir, config_dir=args.config_dir,
                         media_root=args.media_root, credentials_dir=args.credentials_dir, replace=args.replace)
        print(json.dumps(report, indent=2, sort_keys=True))
        return EXIT_WARNINGS if report["warnings"] else EXIT_OK
    except (BackupError, config_module.ConfigError, pins.PinRefused) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
