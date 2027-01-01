"""Hub backup and restore, with the command line of the storage node's backup.

``create`` writes one tar archive holding:

  * an online SQLite backup of every ``*.sqlite3`` in the data directory (accounts,
    sessions, grants, settings, audit, notification settings)
  * the one-time ``setup-token`` while it exists
  * the access journal (``access-journal.jsonl``), when there is one
  * the configuration file and its drop-ins
  * ``manifest.json``: every file with SHA-256 and size, the creation time, the format
    version and the NAMES of credential files that existed

``live/`` holds sockets and buffers of open live sessions and is left out. Credential
contents are never read. The database is copied with the online backup API, so a running hub
can be backed up; the copy is a checkpoint, not a snapshot shared with any other role.

``verify`` checks the manifest and every checksum. ``restore`` refuses before it writes
anything when the archive is damaged or the target is not empty and ``--replace`` was not
given. Old state is moved aside with a timestamp, never deleted. Exit codes: 0 ok, 3
restored with warnings, 2 refused.

A restore never overwrites the host's access journal. It merges the journal in the archive with
the host's copy and replays the result on the restored database, so revoked grants, roles and
accounts stay revoked, and a password changed after the backup keeps its new hash. Only the last password
entry of each account is replayed, and a deleted account's password entries are dropped. A grant made
after the backup is not restored: the journal records revocations and password changes only. It
also ends every session, and the live state is not carried over, so each browser signs in again.
See access_journal.py.

The manifest and its checksums detect damage and partial copies. They are not a signature.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .access_journal import FILE_NAME as JOURNAL_FILE
from .access_journal import JournalError, dump, merge, parse, prune, replay

COMPONENT = "hub"
FORMAT = 1
MANIFEST = "manifest.json"
EXIT_OK, EXIT_REFUSED, EXIT_WARNINGS = 0, 2, 3
EXTRA_STATE_FILES = ("setup-token", "FORMAT", JOURNAL_FILE)
EXCLUDED = ["state/live/", "state/exports/"]
_MAX_MANIFEST = 16 * 1024 * 1024
_KINDS = {"state": "database", "config": "config"}


class BackupError(RuntimeError):
    """The operation is refused or the archive is not trustworthy. Exit code 2."""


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


def _plain_name(value, what: str) -> str:
    """One file name from the manifest: an absolute path or a separator would leave the target."""
    if not isinstance(value, str) or not 1 <= len(value) <= 255:
        raise BackupError(f"unsafe {what}: {value!r}")
    if value in (".", "..") or "/" in value or "\\" in value or "\x00" in value:
        raise BackupError(f"unsafe {what}: {value!r}")
    return value


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _flush_copy(source, target: Path, mode: int) -> tuple[str, int]:
    with target.open("wb") as sink:
        result = _sha256_stream(source, sink)
        sink.flush()
        os.fsync(sink.fileno())
    os.chmod(target, mode)
    return result


def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%S%fZ")


def _utc(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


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


def create(*, config_path: Path, state_dir: Path, output: Path, dropin_dir: Path | None = None,
           credentials_dir: Path | None = None, now: datetime | None = None) -> dict:
    """Write the archive and return its manifest."""
    now = now or datetime.now(timezone.utc)
    try:
        tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise BackupError(f"the configuration file cannot be read as TOML ({type(exc).__name__})") from exc
    if not state_dir.is_dir():
        raise BackupError("the state directory does not exist")
    if output.exists():
        raise BackupError("the output file already exists")
    output.parent.mkdir(parents=True, exist_ok=True)

    backup_id = f"backup-{_stamp(now)}-{uuid.uuid4().hex[:8]}"
    staging = Path(tempfile.mkdtemp(prefix=".backup-staging-", dir=output.parent))
    temporary = output.parent / f".{output.name}.tmp-{os.getpid()}"
    try:
        (staging / "state").mkdir()
        for database in sorted(state_dir.glob("*.sqlite3")):
            if database.is_file():
                _backup_database(database, staging / "state" / database.name)
        for name in EXTRA_STATE_FILES:
            extra = state_dir / name
            if extra.is_file() and not extra.is_symlink():
                shutil.copyfile(extra, staging / "state" / name)
                os.chmod(staging / "state" / name, 0o600)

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

        files = []
        for path in sorted(p for p in staging.rglob("*") if p.is_file()):
            arc = path.relative_to(staging).as_posix()
            digest, size = _file_digest(path)
            kind = _KINDS[arc.split("/", 1)[0]]
            if kind == "database" and not arc.endswith(".sqlite3"):
                kind = "state"
            files.append({"path": arc, "kind": kind, "sha256": digest, "size": size})
        manifest = {
            "format": FORMAT,
            "component": COMPONENT,
            "created_utc": _utc(now),
            "backup_id": backup_id,
            "config": {"main": main_name, "dropin_dir": dropins.name if dropins.is_dir() else None},
            "excluded": EXCLUDED,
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
        _fsync_dir(output.parent)
        return manifest
    finally:
        temporary.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)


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
    if manifest.get("component") != COMPONENT:
        raise BackupError(f"the archive is not a {COMPONENT} backup")
    if not isinstance(manifest.get("files"), list) or not isinstance(manifest.get("credentials"), list):
        raise BackupError("the manifest is incomplete")
    config = manifest.get("config")
    if not isinstance(config, dict):
        raise BackupError("the manifest has no configuration section")
    _plain_name(config.get("main"), "configuration file name")
    if config.get("dropin_dir") is not None:
        _plain_name(config["dropin_dir"], "drop-in directory name")
    return manifest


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


def _aside(path: Path, stamp: str) -> Path:
    target = path.with_name(f"{path.name}.replaced-{stamp}")
    os.rename(path, target)
    _fsync_dir(path.parent)
    return target


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def _read_journal(path: Path) -> str:
    """The journal text, or "" when there is no such file. A file that cannot be read stops the restore."""
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BackupError(f"the access journal cannot be read ({type(exc).__name__})") from None


def _apply_journal(database: Path, entries: list[dict]) -> int:
    """Replay the access journal on the restored database and end its sessions. Refusing here leaves
    the host's state untouched, because the restore has not yet moved anything into place."""
    try:
        with contextlib.closing(sqlite3.connect(database, timeout=30)) as db, db:
            return replay(db, entries)
    except sqlite3.Error as exc:
        raise BackupError(f"the access journal cannot be applied to the restored database ({type(exc).__name__})") from None


def _extract(archive: tarfile.TarFile, info: tarfile.TarInfo, target: Path, entry: dict, mode: int) -> None:
    stream = archive.extractfile(info)
    try:
        digest, size = _flush_copy(stream, target, mode)
    finally:
        stream.close()
    if digest != entry["sha256"] or size != entry["size"]:
        target.unlink(missing_ok=True)
        raise BackupError(f"checksum mismatch while restoring {entry['path']}")


def restore(archive_path: Path, *, state_dir: Path, config_dir: Path, credentials_dir: Path | None = None,
            replace: bool = False, now: datetime | None = None) -> dict:
    manifest = verify(archive_path)
    stamp = _stamp(now or datetime.now(timezone.utc))
    main_name = manifest["config"]["main"]
    drop_name = manifest["config"].get("dropin_dir")
    main_target = config_dir / main_name
    drop_target = config_dir / drop_name if drop_name else None
    state_busy = state_dir.exists() and (not state_dir.is_dir() or any(state_dir.iterdir()))
    config_busy = main_target.exists() or (drop_target is not None and drop_target.exists())
    if (state_busy or config_busy) and not replace:
        raise BackupError("the target is not empty; use --replace to move it aside")

    entries = {e["path"]: e for e in manifest["files"]}
    if f"config/{main_name}" not in entries:
        raise BackupError("the archive has no main configuration file")
    replaced: list[str] = []
    counts = {"databases": 0, "state_files": 0, "config_files": 0, "journal_entries": 0}
    # Read before the old state moves aside: the host's journal is never overwritten by the archive.
    host_journal = _read_journal(state_dir / JOURNAL_FILE)
    with contextlib.closing(tarfile.open(archive_path, "r:")) as archive:
        members = _members(archive)
        state_dir.parent.mkdir(parents=True, exist_ok=True)
        staged_state = Path(tempfile.mkdtemp(prefix=f".{state_dir.name}.restore-", dir=state_dir.parent))
        try:
            for arc, entry in entries.items():
                if arc.startswith("state/"):
                    name = _plain_name(arc[len("state/"):], "state file name")
                    _extract(archive, members[arc], staged_state / name, entry, 0o600)
                    counts["databases" if name.endswith(".sqlite3") else "state_files"] += 1
            # The restored state gets the union of both journals, then the journal is replayed on the database.
            archived = staged_state / JOURNAL_FILE
            archive_journal = _read_journal(archived)
            try:
                journal_entries = prune(parse(merge(archive_journal, host_journal)))
            except JournalError as exc:
                raise BackupError(f"the access journal cannot be read: {exc}") from None
            _write_private(archived, dump(journal_entries))
            database = staged_state / "hub.sqlite3"
            if journal_entries and not database.is_file():
                raise BackupError("the archive has access changes but no hub database to apply them to")
            if database.is_file():
                counts["journal_entries"] = _apply_journal(database, journal_entries)
            _fsync_dir(staged_state)
            if state_dir.exists():
                if state_busy:
                    replaced.append(str(_aside(state_dir, stamp)))
                else:
                    state_dir.rmdir()
            os.rename(staged_state, state_dir)
            _fsync_dir(state_dir.parent)
        except BaseException:
            shutil.rmtree(staged_state, ignore_errors=True)
            raise

        config_dir.mkdir(parents=True, exist_ok=True)
        staged_drop = None
        if drop_target is not None:
            staged_drop = Path(tempfile.mkdtemp(prefix=f".{drop_target.name}.restore-", dir=config_dir))
            for arc, entry in entries.items():
                if arc.startswith(f"config/{drop_name}/"):
                    name = _plain_name(arc.rsplit("/", 1)[1], "drop-in file name")
                    _extract(archive, members[arc], staged_drop / name, entry, 0o640)
                    counts["config_files"] += 1
            _fsync_dir(staged_drop)
        main_entry = entries[f"config/{main_name}"]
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
        _fsync_dir(config_dir)

    present = set()
    if credentials_dir is not None and credentials_dir.is_dir():
        present = {p.name for p in credentials_dir.iterdir()}
    missing = sorted(set(manifest["credentials"]) - present)
    warnings = ["credentials missing: " + ", ".join(missing)] if missing else []
    return {"component": COMPONENT, "created_utc": manifest.get("created_utc"), "restored": counts,
            "replaced": replaced, "credentials_missing": missing, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m picket_hub.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("create", help="write one backup archive")
    make.add_argument("--config", type=Path, required=True)
    make.add_argument("--dropin-dir", type=Path)
    make.add_argument("--state-dir", type=Path, required=True)
    make.add_argument("--output", type=Path, required=True)
    make.add_argument("--credentials-dir", type=Path, help="read for file names only")
    check = sub.add_parser("verify", help="check the manifest and every checksum")
    check.add_argument("archive", type=Path)
    back = sub.add_parser("restore", help="restore state and configuration")
    back.add_argument("archive", type=Path)
    back.add_argument("--state-dir", type=Path, required=True)
    back.add_argument("--config-dir", type=Path, required=True)
    back.add_argument("--credentials-dir", type=Path)
    back.add_argument("--replace", action="store_true", help="move existing state and configuration aside")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            manifest = create(config_path=args.config, state_dir=args.state_dir, output=args.output,
                              dropin_dir=args.dropin_dir, credentials_dir=args.credentials_dir)
            print(json.dumps({"archive": str(args.output), "files": len(manifest["files"]),
                              "backup_id": manifest["backup_id"]}))
            return EXIT_OK
        if args.command == "verify":
            manifest = verify(args.archive)
            print(json.dumps({"ok": True, "files": len(manifest["files"]), "component": manifest["component"]}))
            return EXIT_OK
        report = restore(args.archive, state_dir=args.state_dir, config_dir=args.config_dir,
                         credentials_dir=args.credentials_dir, replace=args.replace)
        print(json.dumps(report, indent=2, sort_keys=True))
        return EXIT_WARNINGS if report["warnings"] else EXIT_OK
    except BackupError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
