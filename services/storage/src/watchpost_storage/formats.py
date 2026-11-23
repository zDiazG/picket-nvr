"""Format versions the deploy tool and the service agree on.

``LAYOUT`` ships with the code (package data) and holds the media layout version this
code writes. ``<state-dir>/FORMAT`` records the state format version the state directory
was created with, in the marker schema of watchpost-contracts: its ``version`` is the
state format version. The service writes FORMAT on its first start and refuses a state
directory whose FORMAT is newer than this code understands or belongs to another instance.
Upgrading across formats is the job of ``watchpost_storage.migrate``.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .ids import valid_uuid
from .release import RELEASE

STATE_FORMAT = 1
FORMAT_FILE = "FORMAT"
LAYOUT_FILE = Path(__file__).with_name("LAYOUT")


class FormatRefused(RuntimeError):
    """The state directory cannot be used by this code. Nothing may be started or changed."""


@dataclass(frozen=True)
class StateFormat:
    version: int
    instance_id: str
    creation_release: str


def layout_version() -> int:
    try:
        return int(LAYOUT_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError) as exc:
        raise FormatRefused("the layout version file is missing or unreadable") from exc


def read_format(state_dir: Path) -> StateFormat | None:
    """None when FORMAT does not exist. Raises FormatRefused when it is unreadable or malformed."""
    path = state_dir / FORMAT_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FormatRefused(f"state FORMAT is unreadable: {type(exc).__name__}") from exc
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise FormatRefused("state FORMAT has no valid version")
    return StateFormat(version=version, instance_id=str(data.get("instance_id", "")),
                       creation_release=str(data.get("creation_release", "")))


def check_format(found: StateFormat, instance_id: str | None = None) -> None:
    """Refuse a format this code does not understand or another instance's state."""
    if found.version > STATE_FORMAT:
        raise FormatRefused(f"state format {found.version} is newer than this release understands "
                            f"(up to {STATE_FORMAT}); upgrade the software")
    if instance_id is not None and found.instance_id != instance_id:
        raise FormatRefused("state directory belongs to another instance")


def ensure_format(state_dir: Path, instance_id: str, release: str = RELEASE) -> StateFormat:
    """Write FORMAT when missing (first start); otherwise check it. Returns what is in force."""
    if not valid_uuid(instance_id):
        raise FormatRefused("instance ID must be a lowercase UUID")
    found = read_format(state_dir)
    if found is not None:
        check_format(found, instance_id)
        return found
    state_dir.mkdir(parents=True, exist_ok=True)
    content = (f'version = {STATE_FORMAT}\ncomponent = "storage"\ninstance_id = "{instance_id}"\n'
               f'creation_release = "{release}"\n')
    target = state_dir / FORMAT_FILE
    temporary = state_dir / f"{FORMAT_FILE}.tmp-{os.getpid()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
    try:
        try:
            os.fchmod(fd, 0o640)
            os.write(fd, content.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    directory = os.open(state_dir, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return StateFormat(STATE_FORMAT, instance_id, release)
