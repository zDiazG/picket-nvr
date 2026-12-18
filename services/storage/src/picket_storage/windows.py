"""Repair of continuous-segment windows recorded with the container length.

Before the picture clock, publication took a continuous segment's window from the container:
the longer of its tracks. A segment whose picture stopped while the sound went on therefore
carries an end and a duration that run past its picture. This module finds such sidecars and
sets end_utc and duration_ms to the picture length. Nothing else in a sidecar changes, and the
media file is never touched.

  check  reads every continuous sidecar and its media, and lists the windows that run longer
         than the picture by more than the tolerance. It writes nothing.
  apply  rewrites those sidecars, one atomic replacement each. Running it again changes nothing.

The index is derived from the sidecars and is not changed here. See the help text for the rebuild.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

from . import media
from .timeutil import format_utc, parse_utc

DEFAULT_TOLERANCE_S = 1.0

EPILOG = """\
Index: <state-dir>/index.sqlite3 is derived from the sidecars. This tool does not change it, and
the index is stale after apply until it is rebuilt. The service rebuilds it at every start from
the sidecars it finds, so restart the storage service after apply. The rebuild is that start;
no separate command runs it.

Run apply with the storage service stopped. Retention removes old continuous segments, and a
rewrite that races with a removal could leave a sidecar without its media. check is read only and
can run while the service runs.

Clips (clips/) are not scanned: their window is set from their own timing and this repair does not
apply to them. Sidecars whose media is missing, unreadable or not valid JSON are reported and left
unchanged.
"""


@dataclass(frozen=True)
class Finding:
    sidecar: Path
    status: str                  # long, ok, missing, unreadable, rewritten
    window_s: float = 0.0        # end_utc - start_utc as recorded
    picture_s: float = 0.0       # the video track's length, read from the media
    excess_s: float = 0.0        # window_s - picture_s


def sidecars(root: Path) -> list[Path]:
    """Every continuous sidecar under the media root, in a stable order."""
    base = root / "continuous"
    if not base.is_dir():
        return []
    return sorted(base.rglob("*.json"))


def examine(root: Path, tolerance_s: float = DEFAULT_TOLERANCE_S) -> list[Finding]:
    """Compare each continuous sidecar's window with the picture length of its media. Read only."""
    findings: list[Finding] = []
    for sidecar in sidecars(root):
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            if data.get("kind") != "continuous":
                continue
            start = parse_utc(data["start_utc"])
            end = parse_utc(data["end_utc"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            findings.append(Finding(sidecar, "unreadable"))
            continue
        media_path = sidecar.with_suffix(".mp4")
        if not media_path.is_file():
            findings.append(Finding(sidecar, "missing"))
            continue
        try:
            picture = media.probe(media_path).video_duration_s
        except media.MediaError:
            findings.append(Finding(sidecar, "unreadable"))
            continue
        window = (end - start).total_seconds()
        excess = window - picture
        status = "long" if excess > tolerance_s else "ok"
        findings.append(Finding(sidecar, status, window, picture, excess))
    return findings


def rewrite(sidecar: Path, picture_s: float) -> None:
    """Replace the sidecar with one whose end_utc and duration_ms follow the picture.

    The new file is written beside the old one, flushed, given the old mode and owner, and renamed
    over it. A reader sees either the old sidecar or the new one, never a partial file."""
    before = sidecar.stat()
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    start = parse_utc(data["start_utc"])
    data["end_utc"] = format_utc(start + timedelta(seconds=picture_s))
    data["duration_ms"] = max(1, round(picture_s * 1000))
    text = json.dumps(data, sort_keys=True, indent=2) + "\n"

    temporary = sidecar.with_name(f".{sidecar.name}.tmp")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchown(fd, before.st_uid, before.st_gid)
        os.fchmod(fd, stat.S_IMODE(before.st_mode))
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = -1
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, sidecar)
    except BaseException:
        if fd != -1:
            os.close(fd)
        temporary.unlink(missing_ok=True)
        raise
    media.fsync_dir(sidecar.parent)


def apply(root: Path, tolerance_s: float = DEFAULT_TOLERANCE_S) -> list[Finding]:
    """Rewrite each sidecar whose window runs past its picture. Returns the findings, with the
    status of each rewritten sidecar set to rewritten."""
    results: list[Finding] = []
    for finding in examine(root, tolerance_s):
        if finding.status == "long":
            rewrite(finding.sidecar, finding.picture_s)
            finding = replace(finding, status="rewritten")
        results.append(finding)
    return results


def _label(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _summary(findings: list[Finding]) -> str:
    def count(status: str) -> int:
        return sum(1 for f in findings if f.status == status)

    excess = sum(f.excess_s for f in findings if f.status in ("long", "rewritten"))
    return (f"sidecars={len(findings)} ok={count('ok')} long={count('long')} "
            f"rewritten={count('rewritten')} total_excess_s={excess:.3f} "
            f"missing={count('missing')} unreadable={count('unreadable')}")


def _print(root: Path, findings: list[Finding]) -> None:
    for finding in findings:
        if finding.status in ("long", "rewritten"):
            print(f"{finding.status:<9} {_label(root, finding.sidecar)} window={finding.window_s:.3f}s "
                  f"picture={finding.picture_s:.3f}s excess={finding.excess_s:.3f}s")
        elif finding.status in ("missing", "unreadable"):
            print(f"{finding.status:<9} {_label(root, finding.sidecar)}")
    print(_summary(findings))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m picket_storage.windows",
        description="Find and repair continuous sidecars whose window runs past the picture.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", type=Path, required=True,
                        help="media root: the directory that holds continuous/")
    parser.add_argument("--tolerance-s", type=float, default=DEFAULT_TOLERANCE_S,
                        help="a window longer than its picture by more than this is repaired "
                             f"(default {DEFAULT_TOLERANCE_S:.1f})")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="list the windows that run past the picture; read only")
    repair = commands.add_parser("apply", help="set end_utc and duration_ms to the picture length")
    repair.add_argument("--yes", action="store_true", help="required: apply rewrites sidecars")
    args = parser.parse_args(argv)

    if args.tolerance_s < 0:
        print("--tolerance-s must not be negative", file=sys.stderr)
        return 2
    if args.command == "check":
        _print(args.root, examine(args.root, args.tolerance_s))
        return 0
    if not args.yes:
        print("refusing to apply without --yes", file=sys.stderr)
        return 2
    findings = apply(args.root, args.tolerance_s)
    _print(args.root, findings)
    if any(f.status == "rewritten" for f in findings):
        print("index not changed: restart the storage service to rebuild it from the sidecars")
    return 0


if __name__ == "__main__":
    sys.exit(main())
