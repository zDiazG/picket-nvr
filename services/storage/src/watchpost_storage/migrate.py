"""Bring the state directory to the format this release uses, before the service starts.

  python3 -m watchpost_storage.migrate --config PATH --state-dir DIR

The deploy tool runs it between installing a release and starting the service. State
format 1 is the only format there is, so for it (or for a directory the service has not
started in yet) the command changes nothing. A FORMAT newer than this release, one that
belongs to another instance or one that cannot be read is refused with exit status 2 and
nothing is touched. Exit 78 means the configuration was refused.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as config_module
from .formats import STATE_FORMAT, FormatRefused, check_format, layout_version, read_format


def migrate(state_dir: Path, instance_id: str) -> str:
    """Return what was done. Raises FormatRefused. There is no migration step yet."""
    layout = layout_version()
    found = read_format(state_dir)
    if found is None:
        return f"no state FORMAT yet; the service writes format {STATE_FORMAT} at its first start (layout {layout})"
    check_format(found, instance_id)
    # Future formats add their steps here, oldest first, each ending by rewriting FORMAT.
    return f"state format {found.version} is current; nothing to do (layout {layout})"


def main(argv: list[str] | None = None, stdout=None) -> int:
    stdout = stdout or sys.stdout
    parser = argparse.ArgumentParser(prog="python3 -m watchpost_storage.migrate", allow_abbrev=False,
                                     description="Migrate the state directory to this release's format.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        loaded = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(f"configuration refused: {exc}", file=sys.stderr)
        return 78
    try:
        print(migrate(args.state_dir, loaded.instance_id), file=stdout)
    except FormatRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
