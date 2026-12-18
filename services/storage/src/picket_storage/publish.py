"""Publishing one closed segment, in the order the storage design requires.

  1. probe and hash the staged file; a file that fails is quarantined
  2. flush the file, move it into its final place, flush the directory
  3. write the sidecar to a temporary file, flush it, rename it into place,
     flush the directory

The sidecar is the commit record: a segment is recorded only when its sidecar
exists and matches its media. A crash between steps leaves a state that recovery
classifies (see recovery.py). Failure points are named so tests can stop the
process at each boundary with os._exit, which is what a power cut does.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import fmp4, media
from .ids import uuid7

FAILPOINTS = ("before_publish", "after_media_rename", "after_sidecar_tmp", "after_sidecar_rename")


def failpoint(name: str, active: str | None) -> None:
    """Stop the process without cleanup at a named boundary, when a test asks for it."""
    if active == name:
        os._exit(137)


def utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def quarantine(root: Path, path: Path, reason: str) -> Path:
    """Move an item that failed verification into .quarantine with a reason file.
    Nothing is deleted here. The quarantine bound in quarantined.py removes the oldest evidence
    above its limit; an operator can always read the reason file beside the item."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target_dir = root / ".quarantine"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stamp}-{path.name}"
    os.replace(path, target)
    (target_dir / f"{stamp}-{path.name}.reason.txt").write_text(reason + "\n", encoding="utf-8")
    media.fsync_dir(target_dir)
    return target


def _audio_complete_of(staged: Path) -> bool:
    """Whether the audio of a segment with an audio track covers its picture. A file whose timing
    cannot be read counts as incomplete: it is still published (the picture plays), and the hub
    serves its segment without the audio track."""
    try:
        return fmp4.audio_complete(fmp4.scan(staged)) is True
    except media.MediaError:
        return False


def relative_path_for(kind: str, camera_id: str, start_utc: datetime, media_id: str) -> str:
    """Where an item is published: the file name is the continuous segment ID or the clip ID."""
    folder = "clips" if kind == "clip" else "continuous"
    return f"{folder}/{camera_id}/{start_utc:%Y/%m/%d}/{media_id}.mp4"


class MediaConflict(RuntimeError):
    """A recording with this identifier is already published. Nothing is overwritten."""


def publish_segment(
    *,
    root: Path,
    staged: Path,
    camera_id: str,
    instance_id: str,
    node_id: str,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    closed_utc: datetime | None = None,
    profile: str = "secondary",
    failpoint_at: str | None = None,
    kind: str = "continuous",
    segment_id: str | None = None,
    origin: str | None = None,
    clip_id: str | None = None,
    producer_id: str | None = None,
    max_window_skew_s: float | None = None,
    expected_init_bytes: int | None = None,
    extra: dict | None = None,
) -> dict:
    """Publish one closed staged segment. Returns the committed sidecar dictionary.

    The window is either given (start_utc and end_utc) or derived from the moment
    the muxer closed the file (closed_utc) and the duration measured in the media.
    The second form does not depend on when the recorder process started, so a
    stalled source cannot shift later segments.

    Ingest passes more: ``kind="clip"`` with ``clip_id`` and ``producer_id`` publishes under
    clips/ with the clip ID as file name; ``segment_id`` fixes a producer-chosen ID;
    ``origin="fallback"`` marks a segment another node recorded; ``max_window_skew_s`` refuses
    media whose duration differs from the given window by more than that; and
    ``expected_init_bytes`` refuses a file whose initialization part has another length.

    On a verification failure the staged file is quarantined and MediaError is
    raised; nothing is published.
    """
    if closed_utc is None and (start_utc is None or end_utc is None):
        raise ValueError("give start_utc and end_utc, or closed_utc")
    if kind == "clip" and not clip_id:
        quarantine(root, staged, "not published: a clip needs its clip ID")
        raise media.MediaError("a clip needs its clip ID")
    failpoint("before_publish", failpoint_at)
    try:
        info = media.probe(staged)
        digest, size = media.sha256_and_size(staged)
        init_bytes = media.init_length(staged)
        audio_complete = _audio_complete_of(staged) if info.audio_codec else None
    except media.MediaError as exc:
        quarantine(root, staged, f"not published: {exc}")
        raise

    # The window is the picture. The sound runs from the start of the file to its close, so the
    # file's start is the close minus the container duration; a picture that stopped earlier ends
    # earlier, and the sound after it is not inside the window.
    if closed_utc is not None:
        start_utc = closed_utc - timedelta(seconds=info.duration_s)
        end_utc = start_utc + timedelta(seconds=info.video_duration_s)

    if size <= 0 or init_bytes > size:
        quarantine(root, staged, "not published: size or initialization length invalid")
        raise media.MediaError("size or initialization length invalid")
    if expected_init_bytes is not None and init_bytes != expected_init_bytes:
        quarantine(root, staged, "not published: initialization length differs from the declared one")
        raise media.MediaError("initialization length differs from the declared one")
    if max_window_skew_s is not None and abs(info.video_duration_s - (end_utc - start_utc).total_seconds()) > max_window_skew_s:
        quarantine(root, staged, "not published: media duration differs from the declared window")
        raise media.MediaError("media duration differs from the declared window")

    # A clip is named by its clip ID, so its segment_id is that ID too: the sidecar, the file name
    # and the backup selection then agree. Continuous segments keep a fresh ID.
    if kind == "clip":
        segment_id = segment_id or clip_id
    else:
        segment_id = segment_id or uuid7()
    relative = relative_path_for(kind, camera_id, start_utc, clip_id if kind == "clip" else segment_id)
    final_media = root / relative
    final_json = final_media.with_suffix(".json")
    media.make_writable_directory(final_media.parent)
    if final_media.exists() or final_json.exists():
        quarantine(root, staged, "not published: identifier already in use")
        raise MediaConflict("a recording with this identifier already exists")

    fd = os.open(staged, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(staged, final_media)  # no overwrite: fails if the name appeared after the check
    except FileExistsError:
        quarantine(root, staged, "not published: identifier already in use")
        raise MediaConflict("a recording with this identifier already exists") from None
    staged.unlink()
    os.chmod(final_media, 0o640)  # group may read (Nextcloud reader group); never write
    media.fsync_dir(final_media.parent)
    failpoint("after_media_rename", failpoint_at)

    sidecar = {
        "version": 1,
        "instance_id": instance_id,
        "camera_id": camera_id,
        "segment_id": segment_id,
        "kind": kind,
        "relative_path": relative,
        "start_utc": utc_text(start_utc),
        "end_utc": utc_text(end_utc),
        "precision": "millisecond",
        "duration_ms": max(1, round(info.video_duration_s * 1000)),
        "byte_length": size,
        "init_byte_length": init_bytes,
        "sha256": digest,
        "container": "mp4",
        "video_codec": info.video_codec,
        "created_utc": utc_text(datetime.now(timezone.utc)),
        "source": {"node_id": node_id, "profile": profile},
    }
    if info.audio_codec:
        sidecar["audio_codec"] = info.audio_codec
    # True or false when there is an audio track (see fmp4.audio_complete); null when there is none.
    sidecar["audio_complete"] = audio_complete
    if origin:
        sidecar["source"]["origin"] = origin
    if kind == "clip":
        sidecar["clip_id"] = clip_id
        sidecar["producer_id"] = producer_id
    if extra:
        sidecar.update(extra)   # clip-only blocks such as category and capture (contract 0.9.0)

    # The temporary sidecar sits beside the staged file, on the same filesystem.
    temporary = staged.parent / f"commit-{segment_id}.json"
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(sidecar, stream, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    failpoint("after_sidecar_tmp", failpoint_at)
    os.chmod(temporary, 0o640)
    try:
        os.link(temporary, final_json)
    except FileExistsError:
        raise MediaConflict("a sidecar with this identifier already exists") from None
    temporary.unlink()
    media.fsync_dir(final_json.parent)
    failpoint("after_sidecar_rename", failpoint_at)
    return sidecar
