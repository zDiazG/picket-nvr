"""Extra package sources (ADR-0021): pinned artifacts that are not in the distribution's repositories.

An entry names the dependency it satisfies, the hardware it is for, a pinned version and a
checksum. The deploying user downloads the file and verifies it. Only the verified file
reaches the root helper, which checks the name and checksum again against its own table.
No repository or signing key is ever added to the host.
"""

from __future__ import annotations

import hashlib
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 512 * 1024 * 1024
SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,63}\Z")
SUFFIX = {"debian": ".deb", "arch": ".pkg.tar.zst"}


class ExtraSourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExtraSource:
    key: str
    dependency: str          # Dependency.key it satisfies
    hardware: tuple[str, ...]  # vendor:device ids this entry is for
    distributions: tuple[str, ...]
    package: str             # package name, also checked by the helper
    version: str
    url: str                 # https only
    sha256: str
    filename: str            # name of the downloaded file, with the distribution's suffix

    def check(self) -> None:
        if not self.url.startswith("https://"):
            raise ExtraSourceError(f"{self.key}: url must be https")
        if not SHA256.match(self.sha256) or not PACKAGE_NAME.match(self.package):
            raise ExtraSourceError(f"{self.key}: bad checksum or package name")
        if "/" in self.filename or not any(self.filename.endswith(s) for s in SUFFIX.values()):
            raise ExtraSourceError(f"{self.key}: bad file name")


# Reviewed like code. The first entry, the legacy Intel compute runtime, needs the vision
# host's hardware spike (M2.1) to record the exact device ids, version and checksum. Nothing
# in the storage role uses an extra source, so the list is empty until then.
ENTRIES: tuple[ExtraSource, ...] = ()


def applicable(entries: tuple[ExtraSource, ...], dependency: str, distribution: str,
               pci_ids: set[str]) -> list[ExtraSource]:
    return [e for e in entries
            if e.dependency == dependency and distribution in e.distributions and pci_ids & set(e.hardware)]


def download(url: str, dest: Path) -> None:
    """Default fetcher: https only, size capped, written to dest."""
    request = urllib.request.Request(url, headers={"User-Agent": "watchpost-deploy"})
    with urllib.request.urlopen(request, timeout=60) as response, open(dest, "wb") as out:  # noqa: S310
        size = 0
        while True:
            block = response.read(1024 * 1024)
            if not block:
                return
            size += len(block)
            if size > MAX_BYTES:
                raise ExtraSourceError("download exceeds the size limit")
            out.write(block)


def fetch_verified(entry: ExtraSource, directory: Path, fetch=download) -> Path:
    """Download into directory and verify the pinned checksum. Removes the file on mismatch."""
    entry.check()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = directory / entry.filename
    if not dest.exists() or sha256_file(dest) != entry.sha256:
        dest.unlink(missing_ok=True)
        fetch(entry.url, dest)
    actual = sha256_file(dest)
    if actual != entry.sha256:
        dest.unlink(missing_ok=True)
        raise ExtraSourceError(f"{entry.key}: checksum mismatch, file removed")
    dest.chmod(0o600)
    return dest


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
