#!/usr/bin/env python3
"""Build a release bundle from a git ref.

For each component in manifest/release.toml (read at the ref), writes
<component>-<version>.tar.gz holding the tracked files of the component path at that ref.
Also writes SHA256SUMS over the archives and bundle.json describing them.

The archives come from `git archive`, then their headers are rewritten: entries are sorted,
mtime is 0, owner is root with no names, and gzip stores no file name and mtime 0. Output
depends only on the ref's tree, so the same ref gives the same bytes.

Version: the first 12 hex digits of the commit. A top-level `version` key in the manifest is
prepended as `<version>-<sha12>`.

Usage: tools/release/build.py [--ref REF] --out DIR [--allow-dirty] [--with-web-build]

--with-web-build also runs `npm ci` and `npm run build` on a copy of the web component at the
ref and writes its dist/ as web-dist-<version>.tar.gz. It needs network access and is slow.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "manifest/release.toml"
DEFAULT_REF = "origin/dev"
SHORT_LEN = 12
FIXED_MTIME = 0
BUNDLE_SCHEMA = 1
WEB_COMPONENT = "web"
WEB_DIST = "dist"  # Vite's default output directory under apps/web.
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")
VERSION_RE = re.compile(r"[0-9A-Za-z._-]+")


class BuildError(Exception):
    """A refusal or failure that the caller should report, not a traceback."""


def git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise BuildError(f"git {args[0]} failed: {detail}")
    return proc.stdout


def resolve_commit(repo: Path, ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise BuildError(f"not a ref: {ref!r}")
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True, text=True,
    )
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        raise BuildError(f"ref {ref!r} does not name a commit")
    return sha


def is_dirty(repo: Path) -> bool:
    return bool(git(repo, "status", "--porcelain").strip())


def read_manifest(repo: Path, commit: str) -> dict:
    raw = git(repo, "show", f"{commit}:{MANIFEST}")
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise BuildError(f"{MANIFEST} at {commit[:SHORT_LEN]} is not valid TOML: {exc}") from exc


def read_components(manifest: dict) -> list[tuple[str, str]]:
    components = manifest.get("components")
    if not isinstance(components, dict) or not components:
        raise BuildError(f"{MANIFEST} lists no components")
    result = []
    for name, spec in components.items():
        if not NAME_RE.fullmatch(name):
            raise BuildError(f"component name {name!r} must be lowercase letters, digits, . _ -")
        path = spec.get("path") if isinstance(spec, dict) else None
        if not isinstance(path, str) or not path:
            raise BuildError(f"component {name} has no path")
        posix = PurePosixPath(path)
        if posix.is_absolute() or ".." in posix.parts or posix == PurePosixPath("."):
            raise BuildError(f"component {name} path {path!r} must be a relative subdirectory")
        result.append((name, str(posix)))
    return result


def version_for(manifest: dict, short: str) -> str:
    declared = manifest.get("version")
    if declared is None:
        return short
    if not isinstance(declared, str) or not VERSION_RE.fullmatch(declared):
        raise BuildError("manifest version must be a plain string such as 1.2.0")
    return f"{declared}-{short}"


def require_tree(repo: Path, commit: str, path: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-t", f"{commit}:{path}"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "tree":
        raise BuildError(f"component path {path!r} is not a directory at {commit[:SHORT_LEN]}")


def _entry(name: str, kind: str, mode: int, data: bytes = b"", linkname: str = ""):
    """Tar entry with normalized mode: git's tar.umask would otherwise make modes machine-specific."""
    if kind == "dir":
        name = name.rstrip("/") + "/"
        mode = 0o755
    elif kind == "file":
        mode = 0o755 if mode & 0o100 else 0o644
    else:
        mode = 0o777
    info = tarfile.TarInfo(name)
    info.type = {"dir": tarfile.DIRTYPE, "file": tarfile.REGTYPE, "link": tarfile.SYMTYPE}[kind]
    info.mode = mode
    info.mtime = FIXED_MTIME
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    if kind == "file":
        info.size = len(data)
    if kind == "link":
        info.linkname = linkname
    return info, (data if kind == "file" else None)


def git_entries(repo: Path, commit: str, path: str, prefix: str) -> list:
    raw = git(repo, "archive", "--format=tar", f"{commit}:{path}")
    entries = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
        for member in tf.getmembers():
            name = f"{prefix}/{member.name}"
            if member.isdir():
                entries.append(_entry(name, "dir", member.mode))
            elif member.isfile():
                with tf.extractfile(member) as fh:
                    entries.append(_entry(name, "file", member.mode, fh.read()))
            elif member.issym() or member.islnk():
                entries.append(_entry(name, "link", member.mode, linkname=member.linkname))
            else:
                raise BuildError(f"unsupported entry type in {path}: {member.name}")
    return entries


def dir_entries(root: Path, prefix: str) -> list:
    """Entries for a directory on disk. Modes are normalized, so the umask does not matter."""
    entries = [_entry(f"{prefix}/", "dir", 0o755)]
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        for name in sorted(dirnames) + sorted(filenames):
            full = base / name
            if full.is_symlink():
                raise BuildError(f"symlink in build output is not allowed: {full.relative_to(root)}")
        for name in sorted(dirnames):
            rel = (base / name).relative_to(root).as_posix()
            entries.append(_entry(f"{prefix}/{rel}", "dir", 0o755))
        for name in sorted(filenames):
            full = base / name
            rel = full.relative_to(root).as_posix()
            entries.append(_entry(f"{prefix}/{rel}", "file", full.stat().st_mode,
                                  full.read_bytes()))
    return entries


def write_archive(path: Path, entries: list) -> None:
    """Write sorted entries as a gzip tar. Nothing depends on the clock or the umask."""
    partial = path.with_name(path.name + ".partial")
    try:
        with open(partial, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw,
                               mtime=FIXED_MTIME, compresslevel=9) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
                    for info, data in sorted(entries, key=lambda item: item[0].name):
                        if data is None:
                            tf.addfile(info)
                        else:
                            tf.addfile(info, io.BytesIO(data))
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_step(cmd: list[str], cwd: Path) -> None:
    try:
        subprocess.run(cmd, cwd=cwd, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BuildError(f"web build step {' '.join(cmd)} failed: {exc}") from exc


def build_web_dist(repo: Path, commit: str, path: str, prefix: str, out_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="release-web-") as tmp:
        src = Path(tmp, "web")
        src.mkdir()
        raw = git(repo, "archive", "--format=tar", f"{commit}:{path}")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            tf.extractall(src, filter="data")
        run_step(["npm", "ci"], src)
        run_step(["npm", "run", "build"], src)
        dist = src / WEB_DIST
        if not dist.is_dir():
            raise BuildError(f"web build produced no {WEB_DIST}/ directory")
        write_archive(out_path, dir_entries(dist, prefix))


def build_bundle(repo: Path, ref: str, out: Path, *, allow_dirty: bool = False,
                 with_web_build: bool = False) -> dict:
    dirty = is_dirty(repo)
    if dirty and not allow_dirty:
        raise BuildError("source tree has uncommitted changes; commit them or pass --allow-dirty")
    commit = resolve_commit(repo, ref)
    manifest = read_manifest(repo, commit)
    components = read_components(manifest)
    for _, path in components:
        require_tree(repo, commit, path)
    version = version_for(manifest, commit[:SHORT_LEN])

    out.mkdir(parents=True, exist_ok=True)
    records = []
    for name, path in components:
        prefix = f"{name}-{version}"
        archive = out / f"{prefix}.tar.gz"
        write_archive(archive, git_entries(repo, commit, path, prefix))
        record = {"name": name, "path": path, "archive": archive.name,
                  "size": archive.stat().st_size, "sha256": sha256_of(archive)}
        if name == WEB_COMPONENT and with_web_build:
            dist_prefix = f"web-dist-{version}"
            dist = out / f"{dist_prefix}.tar.gz"
            build_web_dist(repo, commit, path, dist_prefix, dist)
            record["dist"] = {"archive": dist.name, "size": dist.stat().st_size,
                              "sha256": sha256_of(dist)}
        records.append(record)

    archives = []
    for record in records:
        archives.append(record["archive"])
        if "dist" in record:
            archives.append(record["dist"]["archive"])
    sums = "".join(f"{sha256_of(out / name)}  {name}\n" for name in sorted(archives))
    (out / "SHA256SUMS").write_text(sums)

    bundle = {
        "schema": BUNDLE_SCHEMA,
        "repository": manifest.get("repository"),
        "ref": ref,
        "commit": commit,
        "version": version,
        "source_tree_dirty": dirty,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "components": records,
        "checksums": "SHA256SUMS",
    }
    (out / "bundle.json").write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")
    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a release bundle from a git ref.")
    parser.add_argument("--ref", default=DEFAULT_REF, help=f"commit-ish to build (default {DEFAULT_REF})")
    parser.add_argument("--out", required=True, type=Path, help="directory for the bundle")
    parser.add_argument("--allow-dirty", action="store_true",
                        help="build even if the source tree has uncommitted changes; the archives "
                             "still hold only the committed content of the ref")
    parser.add_argument("--with-web-build", action="store_true",
                        help="also build the web dist with npm (needs network, slow)")
    parser.add_argument("--repo", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        bundle = build_bundle(args.repo, args.ref, args.out, allow_dirty=args.allow_dirty,
                              with_web_build=args.with_web_build)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"bundle {bundle['version']} from {bundle['commit']} written to {args.out}")
    for record in bundle["components"]:
        print(f"  {record['archive']}  {record['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
