"""Everything the tool learns about the machine goes through Host.

File reads are prefixed with `root`, so tests point a Host at a temporary tree. Probes
that cannot be prefixed (processes, sockets, mounts) are separate methods that tests
override. Nothing here writes.
"""

from __future__ import annotations

import errno
import grp
import hashlib
import os
import platform
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

TREE_LIMIT_FILES = 5000
TREE_SKIP_DIRS = {"__pycache__"}


RELEASE_MARKERS = frozenset({".tree-sha256", "requirements.lock", "venv"})   # keep in step with the root helper


def tree_digest(base: Path, skip_top: frozenset[str] = frozenset()) -> str:
    """Digest of a directory tree: relative names and file contents, no metadata.

    The root helper computes the same value when it installs a tree; both skip bytecode, and both skip
    the top-level names in skip_top (the markers the deploy adds after the tree is installed).
    """
    outer = hashlib.sha256()
    count = 0
    for current, dirs, files in os.walk(base):
        top = Path(current) == Path(base)
        for d in dirs:
            if Path(current, d).is_symlink():
                raise ValueError(f"unsupported entry in release tree: {Path(current, d).relative_to(base)}")
        dirs[:] = sorted(d for d in dirs if d not in TREE_SKIP_DIRS and not (top and d in skip_top))
        files = sorted(f for f in files if not (top and f in skip_top))
        for name in files:
            if name.endswith(".pyc"):
                continue
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"unsupported entry in release tree: {path.relative_to(base)}")
            count += 1
            if count > TREE_LIMIT_FILES:
                raise ValueError("release tree has too many files")
            inner = hashlib.sha256(path.read_bytes()).hexdigest()
            outer.update(f"{path.relative_to(base).as_posix()}\0{inner}\n".encode())
    return outer.hexdigest()


class HostAccessError(OSError):
    """The path exists, or may exist, and this user may not read it.

    Never reported as absent: a permission error must not look like an empty media root,
    or `apply` would initialize a marker over data it cannot see.
    """


class Host:
    def __init__(self, root: Path = Path("/")) -> None:
        self.root = Path(root)

    def real(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    # files, prefixed by root
    def read_text(self, path: str) -> str | None:
        try:
            return self.real(path).read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except PermissionError:
            raise HostAccessError(f"{path} is not readable by this user") from None

    def exists(self, path: str) -> bool:
        return os.path.lexists(self.real(path))

    def is_file(self, path: str) -> bool:
        return self.real(path).is_file()

    def file_seen(self, path: str) -> bool | None:
        """Whether the file is there, or None when this user may not look (a root-only directory)."""
        try:
            return stat.S_ISREG(os.stat(self.real(path)).st_mode)
        except PermissionError:
            return None
        except OSError:
            return False

    def is_dir(self, path: str) -> bool:
        return self.real(path).is_dir()

    def listdir(self, path: str) -> list[str]:
        try:
            return sorted(os.listdir(self.real(path)))
        except (FileNotFoundError, NotADirectoryError):
            return []
        except PermissionError:
            raise HostAccessError(f"{path} cannot be listed by this user") from None

    def readlink(self, path: str) -> str | None:
        try:
            return os.readlink(self.real(path))
        except OSError:
            return None

    def mtime(self, path: str) -> float | None:
        try:
            return os.stat(self.real(path)).st_mtime
        except OSError:
            return None

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def mode(self, path: str) -> int | None:
        try:
            return stat.S_IMODE(os.lstat(self.real(path)).st_mode)
        except OSError:
            return None

    def owner_group(self, path: str) -> tuple[str, str] | None:
        try:
            info = os.lstat(self.real(path))
        except OSError:
            return None
        try:
            user = pwd.getpwuid(info.st_uid).pw_name
        except KeyError:
            user = str(info.st_uid)
        try:
            group = grp.getgrgid(info.st_gid).gr_name
        except KeyError:
            group = str(info.st_gid)
        return user, group

    def sha256(self, path: str) -> str | None:
        try:
            return hashlib.sha256(self.real(path).read_bytes()).hexdigest()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return None

    def machine(self) -> str:
        return platform.machine()

    def tree_digest(self, path: str, skip_top: frozenset[str] = frozenset()) -> str:
        return tree_digest(self.real(path), skip_top)

    # system probes
    def os_release(self) -> dict[str, str]:
        text = self.read_text("/etc/os-release") or self.read_text("/usr/lib/os-release") or ""
        values = {}
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep and re.match(r"^[A-Z_]+$", key):
                values[key] = value.strip().strip('"')
        return values

    def python_version(self) -> tuple[int, int, int]:
        return tuple(sys.version_info[:3])  # type: ignore[return-value]

    def run(self, argv: list[str]) -> tuple[int, str]:
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return 127, ""
        return result.returncode, result.stdout

    def which(self, command: str) -> str | None:
        return shutil.which(command)

    def package_installed(self, name: str, fam: str | None) -> bool:
        if fam == "debian":
            code, out = self.run(["dpkg-query", "-W", "-f=${Status}", name])
            return code == 0 and out.strip().endswith("installed")
        if fam == "arch":
            return self.run(["pacman", "-Q", name])[0] == 0
        return False

    def pci_ids(self) -> set[str]:
        """vendor:device pairs of the display devices, from sysfs, for hardware-specific package sources."""
        found = set()
        for card in self.listdir("/sys/class/drm"):
            vendor = self.read_text(f"/sys/class/drm/{card}/device/vendor")
            device = self.read_text(f"/sys/class/drm/{card}/device/device")
            if vendor and device:
                found.add(f"{vendor.strip().removeprefix('0x')}:{device.strip().removeprefix('0x')}".lower())
        return found

    def systemd_version(self) -> int | None:
        code, out = self.run(["systemctl", "--version"])
        match = re.match(r"systemd (\d+)", out) if code == 0 else None
        return int(match.group(1)) if match else None

    def findmnt_uuid(self, path: str) -> str:
        code, out = self.run(["findmnt", "-n", "-o", "UUID", "--target", path])
        return out.strip().lower() if code == 0 else ""

    def free_bytes(self, path: str) -> int:
        info = os.statvfs(path)
        return info.f_bavail * info.f_frsize

    def bind_state(self, address: str, port: int) -> str:
        """free, in-use or unavailable (the address is not assigned to this host)."""
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((address, port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    return "in-use"
                return "unavailable"
        return "free"

    def user_exists(self, name: str) -> bool:
        try:
            pwd.getpwnam(name)
        except KeyError:
            return False
        return True

    def group_exists(self, name: str) -> bool:
        try:
            grp.getgrnam(name)
        except KeyError:
            return False
        return True

    def clock_synchronized(self) -> bool | None:
        code, out = self.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
        if code != 0:
            return None
        return out.strip() == "yes"

    def unit_state(self, unit: str) -> dict[str, str]:
        _, active = self.run(["systemctl", "is-active", unit])
        _, enabled = self.run(["systemctl", "is-enabled", unit])
        return {"active": active.strip() or "unknown", "enabled": enabled.strip() or "unknown"}

    def euid(self) -> int:
        return os.geteuid()

    def new_uuid(self) -> str:
        return str(uuid.uuid4())
