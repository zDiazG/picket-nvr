"""Dependencies per role, their classes, and the packages that provide them per distribution."""

from __future__ import annotations

from dataclasses import dataclass

ESSENTIAL_COMMANDS = ("python3", "ffmpeg", "ffprobe", "openssl")

PACKAGES = {
    "debian": {"python3": "python3", "ffmpeg": "ffmpeg", "ffprobe": "ffmpeg", "openssl": "openssl"},
    "arch": {"python3": "python", "ffmpeg": "ffmpeg", "ffprobe": "ffmpeg", "openssl": "openssl"},
}

# Distributions of the container matrix. Arch is rolling and has no release number.
DISTRIBUTIONS = ("debian-12", "debian-13", "ubuntu-24.04", "arch")
FAMILY_OF = {"debian-12": "debian", "debian-13": "debian", "ubuntu-24.04": "debian", "arch": "arch"}


@dataclass(frozen=True)
class Dependency:
    """probe is "command" (found with which) or "package" (installed package of that name)."""

    key: str
    description: str
    probe: str
    packages: dict[str, str]
    essential_for: tuple[str, ...] = ()
    optional_for: tuple[str, ...] = ()
    extra_source: str | None = None
    optional_effect: str = ""

    def package(self, distribution: str) -> str:
        return self.packages[FAMILY_OF[distribution]]


DEPENDENCIES = (
    Dependency("python3", "Python 3.11+", "command", {"debian": "python3", "arch": "python"},
               essential_for=("storage", "vision")),
    Dependency("ffmpeg", "FFmpeg", "command", {"debian": "ffmpeg", "arch": "ffmpeg"},
               essential_for=("storage", "vision")),
    Dependency("ffprobe", "FFprobe", "command", {"debian": "ffmpeg", "arch": "ffmpeg"},
               essential_for=("storage", "vision")),
    Dependency("openssl", "OpenSSL command line", "command", {"debian": "openssl", "arch": "openssl"},
               essential_for=("storage", "vision", "hub")),
    Dependency("vaapi-driver", "VAAPI driver (Intel)", "package",
               {"debian": "intel-media-va-driver", "arch": "intel-media-driver"},
               optional_for=("vision",), optional_effect="software decode, fewer cameras"),
    Dependency("gpu-inference", "GPU inference runtime (Intel)", "package",
               {"debian": "intel-opencl-icd", "arch": "intel-compute-runtime"},
               optional_for=("vision",), extra_source="intel-legacy-compute-runtime",
               optional_effect="CPU inference or detection off"),
)


def family(os_release: dict[str, str]) -> str | None:
    ids = {os_release.get("ID", "")} | set(os_release.get("ID_LIKE", "").split())
    if ids & {"debian", "ubuntu"}:
        return "debian"
    if ids & {"arch", "archlinux"}:
        return "arch"
    return None


def distribution(os_release: dict[str, str]) -> str | None:
    """Matrix key for the host, or None when it is not one of the validated releases."""
    ident, version = os_release.get("ID", ""), os_release.get("VERSION_ID", "")
    if ident in ("arch", "archlinux"):
        return "arch"
    key = f"{ident}-{version}"
    return key if key in DISTRIBUTIONS else None


def missing_packages(fam: str | None, missing_commands: list[str]) -> list[str]:
    if fam is None:
        return []
    return sorted({PACKAGES[fam][c] for c in missing_commands})


def classify(dep: Dependency, roles: tuple[str, ...]) -> str | None:
    """essential, optional, or None when no role in the descriptor uses the dependency."""
    if any(r in dep.essential_for for r in roles):
        return "essential"
    if any(r in dep.optional_for for r in roles):
        return "optional"
    return None


def package_map(distribution_key: str) -> dict[str, str]:
    """Dependency key to package name on one distribution."""
    return {d.key: d.package(distribution_key) for d in DEPENDENCIES}
