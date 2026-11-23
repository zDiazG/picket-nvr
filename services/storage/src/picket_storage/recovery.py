"""Reconciling a media root after a restart, before any recording starts.

The rules follow the storage design's table:

  staging leftover that plays          published (a killed FFmpeg leaves a fragmented MP4 that
                                       plays up to its last fragment); ffprobe decides
  other staging leftovers            quarantine, never recorded
  media without a sidecar            quarantine both halves' evidence; no success is inferred
  sidecar without media              quarantine, reported as missing
  sidecar and media that disagree    quarantine, reported as corrupt
  sidecar and matching media         valid; playable coverage

Nothing is deleted. Each quarantined item gets a reason file.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path

from . import media
from .publish import publish_segment, quarantine

REQUIRED = (
    "version", "instance_id", "camera_id", "segment_id", "kind", "relative_path",
    "start_utc", "end_utc", "precision", "duration_ms", "byte_length", "init_byte_length",
    "sha256", "container", "video_codec", "created_utc", "source",
)


class InstanceMismatch(RuntimeError):
    """The media root holds another instance's data. The node must stop, not adopt it."""


@dataclass
class Report:
    valid: list[Path] = field(default_factory=list)
    quarantined: list[tuple[Path, str]] = field(default_factory=list)
    missing: list[Path] = field(default_factory=list)


def _sidecar_problem(data: object, expected_instance: str) -> str | None:
    if not isinstance(data, dict):
        return "sidecar is not an object"
    absent = [key for key in REQUIRED if key not in data]
    if absent:
        return "sidecar lacks " + ", ".join(absent)
    if data["version"] != 1:
        return f"unknown sidecar version {data['version']}"
    if data["instance_id"] != expected_instance:
        return "sidecar belongs to another instance"
    return None


INGEST_STAGING = "_ingest"


def salvage_staging(root: Path, staging: Path, camera_id: str, instance_id: str, *,
                    node_id: str = "storage-node", profile: str = "secondary",
                    on_publish: Callable[[dict], None] | None = None) -> tuple[list[dict], list[Path]]:
    """Publish the playable segments an interrupted recorder left in one camera's staging
    directory and quarantine everything else there. Returns (sidecars, quarantined paths).

    Only call it while no recorder of this camera is running. A fragmented MP4 whose child was
    killed plays up to its last fragment; publication probes it with ffprobe and quarantines
    a file that does not play. The window ends at the file's last write."""
    published: list[dict] = []
    moved: list[Path] = []
    if not staging.is_dir():
        return published, moved
    for leftover in sorted(p for p in staging.iterdir() if p.is_file()):
        if leftover.suffix != ".mp4":
            moved.append(quarantine(root, leftover, "staging leftover from an interrupted publication"))
            continue
        try:
            sidecar = publish_segment(
                root=root, staged=leftover, camera_id=camera_id, instance_id=instance_id, node_id=node_id,
                profile=profile, closed_utc=datetime.fromtimestamp(leftover.stat().st_mtime, timezone.utc))
        except media.MediaError:
            moved.append(leftover)   # publish_segment already quarantined it
            continue
        published.append(sidecar)
        if on_publish is not None:
            on_publish(sidecar)
    return published, moved


def reconcile(root: Path, expected_instance: str, camera_id: str | None = None, *,
              profile_of: Callable[[str], str] | None = None, deep: bool = True) -> Report:
    """Reconcile one camera's items, or every camera when camera_id is None.

    deep=False trusts the sidecar and compares only the file size, so start-up does not read
    every stored byte; Index.scrub does the SHA-256 check later, in the background.

    Run it before that camera's recorder starts. Other cameras' staging is never
    touched by a per-camera reconcile.
    """
    report = Report()
    # Published clips (clips/) follow the same rules as continuous segments.
    scopes = [(root / base / camera_id) if camera_id else (root / base) for base in ("continuous", "clips")]
    scopes = [scope for scope in scopes if scope.is_dir()]
    for sidecar in [p for scope in scopes for p in sorted(scope.rglob("*.json"))]:
        try:
            foreign = json.loads(sidecar.read_text(encoding="utf-8")).get("instance_id") not in (None, expected_instance)
        except (OSError, json.JSONDecodeError, AttributeError):
            foreign = False
        if foreign:
            # Another instance's data is not ours to move. Refuse before touching anything.
            raise InstanceMismatch(f"{sidecar} belongs to another instance; nothing was changed")
    staging_root = root / ".staging"
    stagings = [staging_root / camera_id] if camera_id else sorted(staging_root.iterdir()) if staging_root.is_dir() else []
    for staging in stagings:
        if not staging.is_dir():
            continue
        if staging.name == INGEST_STAGING:
            # An upload partial: nothing to play, only evidence.
            for leftover in sorted(p for p in staging.iterdir() if p.is_file()):
                quarantine(root, leftover, "staging leftover from an interrupted publication")
                report.quarantined.append((leftover, "staging leftover"))
            continue
        profile = profile_of(staging.name) if profile_of else "secondary"
        sidecars, moved = salvage_staging(root, staging, staging.name, expected_instance, profile=profile)
        for path in moved:
            report.quarantined.append((path, "staging leftover"))

    # Salvage may have created a camera's first published directory.
    scopes = [(root / base / camera_id) if camera_id else (root / base) for base in ("continuous", "clips")]
    for scope in (scope for scope in scopes if scope.is_dir()):
        _reconcile_scope(root, scope, expected_instance, report, deep)
    return report


def _reconcile_scope(root: Path, scope: Path, expected_instance: str, report: Report, deep: bool = True) -> None:
    for media_path in sorted(scope.rglob("*.mp4")):
        sidecar = media_path.with_suffix(".json")
        if not sidecar.exists():
            target = quarantine(root, media_path, "media without a sidecar: publication did not commit")
            report.quarantined.append((target, "media without sidecar"))
            continue
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            quarantine(root, sidecar, f"sidecar unreadable: {type(exc).__name__}")
            quarantine(root, media_path, "sidecar unreadable")
            report.quarantined.append((sidecar, "sidecar unreadable"))
            continue
        problem = _sidecar_problem(data, expected_instance)
        if problem is None:
            if deep:
                digest, size = media.sha256_and_size(media_path)
                if size != data["byte_length"] or digest != data["sha256"]:
                    problem = "checksum or size does not match the sidecar"
            elif media_path.stat().st_size != data["byte_length"]:
                problem = "size does not match the sidecar"
        if problem is not None:
            quarantine(root, sidecar, problem)
            quarantine(root, media_path, problem)
            report.quarantined.append((sidecar, problem))
            continue
        report.valid.append(media_path)

    for sidecar in sorted(scope.rglob("*.json")):
        if not sidecar.with_suffix(".mp4").exists():
            target = quarantine(root, sidecar, "sidecar without media")
            report.missing.append(target)
