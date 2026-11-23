"""Checking the media root before anything writes to it.

A root must carry the media marker written at initialization, name the instance
that owns it, and sit on the filesystem that was configured for it. Any mismatch
refuses the write. The service never creates a marker. ``init`` does, once, on an
empty directory; adopting a directory that already holds files is not offered.

  python3 -m watchpost_storage.root init --root PATH --instance-id UUID [--release R]
  python3 -m watchpost_storage.root show --root PATH
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .ids import valid_uuid
from .release import RELEASE

RELEASE_PATTERN = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$")

MARKER = ".watchpost-media.toml"


class RootRefused(RuntimeError):
    """The root is not the one this instance owns. Nothing may be written."""


@dataclass(frozen=True)
class Marker:
    instance_id: str
    creation_release: str


def read_marker(root: Path) -> Marker:
    path = root / MARKER
    if not path.is_file():
        raise RootRefused("media marker is missing")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RootRefused(f"media marker is unreadable: {type(exc).__name__}") from exc
    if data.get("version") != 1 or data.get("component") != "storage":
        raise RootRefused("media marker has an unknown layout or component")
    return Marker(instance_id=str(data.get("instance_id", "")), creation_release=str(data.get("creation_release", "")))


def verify(root: Path, expected_instance: str, expected_device: int | None = None) -> Marker:
    """Refuse unless the marker names expected_instance and, when given, the root sits
    on expected_device (an st_dev value recorded at initialization)."""
    if not root.is_dir():
        raise RootRefused("media root is not a directory")
    marker = read_marker(root)
    if marker.instance_id != expected_instance:
        raise RootRefused("media root belongs to another instance")
    if expected_device is not None and os.stat(root).st_dev != expected_device:
        raise RootRefused("media root is not on the configured filesystem")
    return marker


def init(root: Path, instance_id: str, release: str = RELEASE) -> Marker:
    """Write the media marker on an empty directory. Refuses a missing or non-empty
    directory, an existing marker, a malformed instance ID or release string.

    The marker appears whole or not at all: it is written to a temporary name, flushed,
    then linked into place (link fails if the name exists), so two racing callers cannot
    both win and a crash leaves no partial marker. Mode 0640 regardless of the umask."""
    if not valid_uuid(instance_id):
        raise RootRefused("instance ID must be a lowercase UUID")
    if not RELEASE_PATTERN.match(release):
        raise RootRefused("release must look like 1.2.3 or 1.2.3-rc.1")
    if not root.is_dir() or root.is_symlink():
        raise RootRefused("media root is not a directory")
    if (root / MARKER).exists() or (root / MARKER).is_symlink():
        raise RootRefused("media marker already exists")
    if any(root.iterdir()):
        raise RootRefused("media root is not empty")
    content = (f'version = 1\ncomponent = "storage"\ninstance_id = "{instance_id}"\n'
               f'creation_release = "{release}"\n')
    temporary = root / f"{MARKER}.tmp-{os.getpid()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        try:
            os.fchmod(fd, 0o640)
            os.write(fd, content.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(temporary, root / MARKER)
        except FileExistsError as exc:
            raise RootRefused("media marker already exists") from exc
    finally:
        temporary.unlink(missing_ok=True)
    directory = os.open(root, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return read_marker(root)


def main(argv: list[str] | None = None, stdout=None) -> int:
    stdout = stdout or sys.stdout
    parser = argparse.ArgumentParser(prog="python3 -m watchpost_storage.root",
                                     description="Create or show the media root marker.", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("init", allow_abbrev=False, help="write the marker on an empty directory")
    create.add_argument("--root", required=True, type=Path)
    create.add_argument("--instance-id", required=True)
    create.add_argument("--release", default=RELEASE)
    show = sub.add_parser("show", allow_abbrev=False, help="print the marker")
    show.add_argument("--root", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        marker = init(args.root, args.instance_id, args.release) if args.command == "init" \
            else read_marker(args.root)
    except RootRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {type(exc).__name__}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(f"instance_id={marker.instance_id}\ncreation_release={marker.creation_release}", file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
