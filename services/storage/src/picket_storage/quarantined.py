"""The quarantine directory: listing, size, and a bound on how much evidence is kept.

Quarantined items are evidence of an interrupted or damaged publication. They are
never deleted by the recorder. This module gives the operator a way to see and clear
them, and gives the node service a ceiling so evidence cannot fill the media disk.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_BYTES = 1 << 30   # 1 GiB


@dataclass(frozen=True)
class Item:
    path: Path
    reason: Path | None
    size: int
    modified: float


def folder(root: Path) -> Path:
    return root / ".quarantine"


def items(root: Path) -> list[Item]:
    """Quarantined files with their reason file, oldest first."""
    base = folder(root)
    if not base.is_dir():
        return []
    found = []
    for path in sorted(p for p in base.iterdir() if p.is_file() and not p.name.endswith(".reason.txt")):
        reason = path.with_name(path.name + ".reason.txt")
        size = path.stat().st_size + (reason.stat().st_size if reason.exists() else 0)
        found.append(Item(path, reason if reason.exists() else None, size, path.stat().st_mtime))
    return sorted(found, key=lambda item: (item.modified, item.path.name))


def total_bytes(root: Path) -> int:
    return sum(item.size for item in items(root))


def _remove(item: Item) -> None:
    item.path.unlink(missing_ok=True)
    if item.reason is not None:
        item.reason.unlink(missing_ok=True)


def enforce_bound(root: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> list[Path]:
    """Remove the oldest items until the folder fits max_bytes. Returns what was removed."""
    removed: list[Path] = []
    remaining = total_bytes(root)
    for item in items(root):
        if remaining <= max_bytes:
            break
        _remove(item)
        remaining -= item.size
        removed.append(item.path)
    return removed


def purge(root: Path, older_than_days: float | None = None, now: float | None = None) -> list[Path]:
    """Remove every item, or only those older than the given number of days."""
    moment = time.time() if now is None else now
    removed = []
    for item in items(root):
        if older_than_days is None or moment - item.modified >= older_than_days * 86400:
            _remove(item)
            removed.append(item.path)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and clear quarantined evidence.")
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show each item, its size and its reason")
    clear = commands.add_parser("purge", help="remove quarantined items")
    clear.add_argument("--older-than-days", type=float, default=None)
    clear.add_argument("--yes", action="store_true", help="required: purge deletes evidence")
    args = parser.parse_args(argv)
    if args.command == "list":
        for item in items(args.root):
            reason = item.reason.read_text(encoding="utf-8").strip() if item.reason else "(no reason file)"
            print(f"{item.size:>12}  {item.path.name}  {reason}")
        print(f"total={total_bytes(args.root)} items={len(items(args.root))}")
        return 0
    if not args.yes:
        print("refusing to purge without --yes", file=sys.stderr)
        return 2
    removed = purge(args.root, args.older_than_days)
    print(f"removed={len(removed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
