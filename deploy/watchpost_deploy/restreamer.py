"""The pinned restreamer binary: manifest lookup, download, verification, install path.

The manifest (`manifest/artifacts.toml`) pins a version and a SHA-256 per platform. The
deploying user downloads the asset into the deploy staging directory and verifies the
digest; the root helper checks the digest again against its own table before it installs
the file at a fixed path. Nothing here runs the binary.
"""

from __future__ import annotations

import platform
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import extra_sources

MANIFEST = Path(__file__).resolve().parents[3] / "manifest" / "artifacts.toml"
SECTION = "go2rtc"
PLATFORMS = {"x86_64": "linux/amd64", "amd64": "linux/amd64", "aarch64": "linux/arm64", "arm64": "linux/arm64"}


class RestreamerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Restreamer:
    version: str
    platform: str
    asset: str
    url: str
    sha256: str


def install_path(opt_dir: str) -> str:
    return f"{opt_dir}/bin/restreamer"


def host_platform(machine: str | None = None) -> str:
    machine = (machine or platform.machine()).lower()
    if machine not in PLATFORMS:
        raise RestreamerError(f"unsupported machine architecture {machine!r}")
    return PLATFORMS[machine]


def load(machine: str | None = None, manifest: Path = MANIFEST) -> Restreamer:
    """The pinned entry for this host's platform, or RestreamerError."""
    wanted = host_platform(machine)
    try:
        data = tomllib.loads(Path(manifest).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RestreamerError(f"manifest is not readable: {exc}") from None
    section = data.get(SECTION)
    if not isinstance(section, dict) or "version" not in section:
        raise RestreamerError("manifest has no restreamer entry")
    entry = section.get("platforms", {}).get(wanted)
    if entry is None and section.get("platform") == wanted:
        entry = section
    if not isinstance(entry, dict):
        raise RestreamerError(f"manifest pins no restreamer checksum for {wanted}; add one to "
                              "manifest/artifacts.toml (see the TODO there)")
    try:
        found = Restreamer(version=section["version"], platform=wanted, asset=entry["asset"],
                           url=entry.get("url") or section["url"], sha256=entry["sha256"])
    except KeyError as exc:
        raise RestreamerError(f"manifest entry for {wanted} lacks {exc.args[0]}") from None
    if not extra_sources.SHA256.match(found.sha256) or "/" in found.asset or not found.url.startswith("https://"):
        raise RestreamerError(f"manifest entry for {wanted} is malformed")
    return found


def fetch(entry: Restreamer, directory: Path, fetcher=None) -> Path:
    """Download into directory and verify the pinned digest; the file is removed on a mismatch."""
    fetcher = fetcher or extra_sources.download
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = directory / entry.asset
    if not dest.exists() or extra_sources.sha256_file(dest) != entry.sha256:
        dest.unlink(missing_ok=True)
        fetcher(entry.url, dest)
    if extra_sources.sha256_file(dest) != entry.sha256:
        dest.unlink(missing_ok=True)
        raise RestreamerError("restreamer download does not match the pinned checksum, file removed")
    dest.chmod(0o600)
    return dest
