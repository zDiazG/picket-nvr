#!/usr/bin/env python3
"""Restore drill: check that one backup archive restores into a clean node.

Given an archive made by ``picket_storage.backup create``, the drill:

1. checks the archive with ``backup.verify`` (manifest and every SHA-256);
2. reads the segment IDs of the media sidecars inside the archive. That set is the
   snapshot of the media at backup time;
3. restores the archive with ``backup.restore`` into a temporary directory of its own.
   The media root there is new and carries the archive's instance marker (``root.init``);
4. rebuilds the media index in that directory with ``Index.rebuild``. The index is not
   part of an archive; a restored node rebuilds it, as ``reindex`` does;
5. compares the rebuilt row count and segment IDs with the snapshot.

The drill passes only when every step succeeds and the row count and the ID set equal
the snapshot. It takes no state or media path: it writes only inside its temporary
directory, which is removed at the end, and it opens the archive read-only.

Limit: the manifest records no index snapshot, and the index is excluded from archives.
The reference set is therefore the archived sidecars. The drill shows that the archived
media restores and indexes completely. It cannot see index rows that never reached a
sidecar.

Exit codes: 0 pass, 1 fail (the reason is printed), 2 usage (archive not found).

  python3 tools/drills/restore.py ARCHIVE
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "storage" / "src"))

from picket_storage import backup, recovery  # noqa: E402
from picket_storage import root as media_root  # noqa: E402
from picket_storage.index import Index  # noqa: E402

EXIT_PASS, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
REASON_LIMIT = 5


@dataclass
class Outcome:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)


def archived_segment_ids(archive: Path) -> list[str]:
    """Segment IDs of every media sidecar in the archive, in archive order."""
    ids = []
    with tarfile.open(archive, "r:") as tar:
        for info in tar.getmembers():
            if info.name.startswith("media/") and info.name.endswith(".json"):
                stream = tar.extractfile(info)
                try:
                    ids.append(json.loads(stream.read().decode("utf-8"))["segment_id"])
                finally:
                    stream.close()
    return ids


def compare_segment_sets(expected: list[str], actual: list[str]) -> list[str]:
    """Reasons the rebuilt index differs from the snapshot. Empty when they match."""
    reasons = []
    if len(expected) != len(actual):
        reasons.append(f"index row count {len(actual)} differs from the snapshot count {len(expected)}")
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing:
        reasons.append(f"{len(missing)} snapshot segment(s) missing from the restored index: "
                       + ", ".join(missing[:REASON_LIMIT]))
    if extra:
        reasons.append(f"{len(extra)} segment(s) in the restored index not in the snapshot: "
                       + ", ".join(extra[:REASON_LIMIT]))
    return reasons


def run_drill(archive: Path) -> Outcome:
    try:
        manifest = backup.verify(archive)
    except backup.BackupError as exc:
        return Outcome(False, [f"archive check failed: {exc}"])
    facts = {"backup_id": manifest["backup_id"], "created_utc": manifest["created_utc"],
             "archive_files": len(manifest["files"])}
    try:
        snapshot = archived_segment_ids(archive)
    except (tarfile.TarError, OSError, ValueError, KeyError) as exc:
        return Outcome(False, [f"archived sidecars unreadable: {type(exc).__name__}"], facts)
    facts["snapshot_segments"] = len(snapshot)
    if not snapshot:
        return Outcome(False, ["archive holds no media, so there is no index snapshot to compare with; "
                               "back up clips or segments with --clip or --segment-id"], facts)

    instance = manifest["instance_id"]
    with tempfile.TemporaryDirectory(prefix="picket-restore-drill-") as name:
        scratch = Path(name)
        state, config, media = scratch / "state", scratch / "etc", scratch / "media"
        media.mkdir()
        try:
            media_root.init(media, instance)   # a new root with this instance's marker, in scratch only
            report = backup.restore(archive, state_dir=state, config_dir=config, media_root=media)
        except (backup.BackupError, media_root.RootRefused, OSError, ValueError) as exc:
            return Outcome(False, [f"restore refused: {exc}"], facts)

        counts = report["restored"]
        restored = counts["clips_restored"] + counts["continuous_restored"]
        facts["restored_media"] = restored
        not_restored = counts["clips_not_restored"] + counts["continuous_not_restored"]
        skipped = counts["clips_skipped_existing"] + counts["continuous_skipped_existing"]
        if report["media"]["state"] != "intact" or not_restored or skipped:
            return Outcome(False, ["media was not restored intact: "
                                   + "; ".join(report["warnings"] or [report["media"]["detail"]])], facts)
        if restored != len(snapshot):
            return Outcome(False, [f"restored {restored} media items, "
                                   f"the snapshot has {len(snapshot)}"], facts)

        index = Index(state / "index.sqlite3")
        try:
            index.rebuild(media, instance, deep=True)
            rows = [row[0] for row in index.snapshot()]
        except (OSError, sqlite3.Error, recovery.InstanceMismatch, KeyError, ValueError) as exc:
            return Outcome(False, [f"index rebuild failed: {type(exc).__name__}: {exc}"], facts)
        finally:
            index.close()
        facts["index_rows"] = len(rows)
        reasons = compare_segment_sets(snapshot, rows)
        return Outcome(not reasons, reasons, facts)


def render(archive: Path, outcome: Outcome) -> str:
    lines = [f"restore drill  {archive}"]
    labels = {"backup_id": "backup", "created_utc": "created", "archive_files": "archive files",
              "snapshot_segments": "snapshot segments", "restored_media": "restored media",
              "index_rows": "index rows"}
    for key, label in labels.items():
        if key in outcome.facts:
            lines.append(f"{label:<18} {outcome.facts[key]}")
    for reason in outcome.reasons:
        lines.append(f"reason             {reason}")
    lines.append(f"result             {'PASS' if outcome.passed else 'FAIL'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 tools/drills/restore.py",
                                     description="Restore a backup archive into a scratch node and compare the index.")
    parser.add_argument("archive", type=Path, help="archive written by picket_storage.backup create")
    args = parser.parse_args(argv)
    if not args.archive.is_file():
        print(f"refused: archive not found: {args.archive}", file=sys.stderr)
        return EXIT_USAGE
    outcome = run_drill(args.archive)
    print(render(args.archive, outcome))
    return EXIT_PASS if outcome.passed else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
