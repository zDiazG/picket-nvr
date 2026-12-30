"""Range exports: one MP4 file made from the recordings of a camera between two times.

A job is a row in the hub database. One worker runs one job at a time, oldest first: it copies the
segments that overlap the range from the storage node into a work directory, joins them with FFmpeg
without transcoding the picture, and keeps the file until it expires.

- Quota. A job reserves the stored size of its segments when it is created. The reservations of
  waiting jobs plus the files that exist may not pass `exports.quota_bytes`. The check and the insert
  share one transaction, so two requests cannot both take the last bytes.
- Sound. The parts of a joined file must have the same tracks. When some segments have complete sound
  and others do not (see archive.audio_state), the others get a silent track. Without any complete
  sound the file has no audio track. Sound of another rate or channel count, as two recorders can
  leave, is converted to the most common format.
- Range. A part of the first segment that comes before the range is skipped, and the last one ends at
  the end of the range. Recording gaps are not filled: the file is shorter than the range. Where two
  recorders overlap, the earlier segment stops where the later one starts.
- Restart. A job found running at start is marked failed. Waiting jobs stay in the queue.

The routes are those of the hub contract (`/exports`). Only the creator and admins see a job. Creating
and downloading need the `export` grant on the camera, checked on each request.
"""

import asyncio
import contextlib
import errno
import json
import logging
import re
import shutil
import time
from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from starlette.concurrency import run_in_threadpool

from .archive import Archive, Entry, MediaFormatError, is_video_only, iso_ms, parse_utc
from .auth import Session, User, utc
from .config import ExportsConfig
from .db import Database
from .storage_client import StorageClient, StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub.exports")

UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
OWN_NAME = re.compile(UUID[:-1] + r"\.(mp4|work)$")
IDENTIFIER = r"^[a-z0-9][a-z0-9-]{0,31}$"
LIST_LIMIT = 200
SWEEP_SECONDS = 60.0
KEEP_ROWS_SECONDS = 7 * 24 * 3600     # a finished job without a file is listed this long, then forgotten
FREE_MARGIN_BYTES = 2 * 1024 ** 3     # left free on the disk after the copies and the joined file
FFMPEG_TIMEOUT_SECONDS = 1800
OVERLAP_SECONDS = 0.5                 # neighbours may touch by some milliseconds; more is two recorders
LAYOUT_ALLOWANCE = 1.02               # the joined file has its own index; measured well under this


class ExportError(Exception):
    """A job that cannot finish. `code` is stored as the job's failure_code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


class QuotaExceeded(Exception):
    pass


class NoSpace(Exception):
    pass


class ExportTaken(Exception):
    """The ID belongs to another user's job."""


def job_body(row) -> dict:
    return {"id": row["id"], "camera_id": row["camera_id"], "from_utc": row["from_utc"], "to_utc": row["to_utc"],
            "state": row["state"], "byte_length": row["byte_length"], "created_utc": row["created_utc"],
            "expires_utc": row["expires_utc"], "created_by_user_id": row["user_id"],
            "failure_code": row["failure_code"]}


def usable(entries: list[Entry]) -> list[Entry]:
    """The entries without those that lie inside footage already taken (two recorders at once)."""
    kept: list[Entry] = []
    for entry in entries:
        if not kept or entry.end > max(k.end for k in kept):
            kept.append(entry)
    return kept


class Exports:
    def __init__(self, db: Database, archive: Archive, storage: StorageClient, config: ExportsConfig,
                 directory: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
                 now: Callable[[], float] = time.time) -> None:
        self.db, self.archive, self.storage, self.config = db, archive, storage, config
        self.directory, self.ffmpeg, self.ffprobe, self.now = directory, ffmpeg, ffprobe, now
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._current: tuple[str, asyncio.Task] | None = None

    # -- life cycle --------------------------------------------------------------------------
    async def start(self) -> None:
        await run_in_threadpool(self._recover)
        self._worker = asyncio.create_task(self._work(), name="exports")

    async def close(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None

    def _recover(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.db.connect() as db:
            db.execute("UPDATE exports SET state='failed', failure_code='interrupted' WHERE state='running'")
        self.sweep()

    def path(self, export_id: str) -> Path:
        return self.directory / f"{export_id}.mp4"

    def _work_path(self, export_id: str) -> Path:
        return self.directory / f"{export_id}.work"

    def sweep(self) -> None:
        """Expire old files, forget old rows and remove whatever no job owns, such as the file of a
        deleted user or the work directory of an interrupted job."""
        now = self.now()
        with self.db.connect() as db:
            db.execute("UPDATE exports SET state='expired' WHERE state='ready' AND expires_utc <= ?", (utc(now),))
            db.execute("DELETE FROM exports WHERE state IN ('failed', 'expired', 'cancelled') AND created_utc < ?",
                       (utc(now - KEEP_ROWS_SECONDS - self.config.retention_seconds),))
            rows = db.execute("SELECT id, state FROM exports WHERE state IN ('ready', 'running')").fetchall()
        keep = {self.path(r["id"]).name for r in rows if r["state"] == "ready"}
        keep |= {self._work_path(r["id"]).name for r in rows if r["state"] == "running"}
        for item in self.directory.iterdir():
            # Only names this module makes: the operator may have chosen a directory with other files.
            if not OWN_NAME.match(item.name) or item.name in keep:
                continue
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)

    # -- jobs --------------------------------------------------------------------------------
    def find(self, export_id: str):
        with self.db.connect() as db:
            return db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()

    def listing(self, user: User) -> tuple[list[dict], int]:
        """The caller's jobs, newest first (every job for an admin), and the bytes the quota counts."""
        query, args = "SELECT * FROM exports WHERE state != 'cancelled'", []
        if not user.is_admin:
            query, args = query + " AND user_id=?", [user.id]
        with self.db.connect() as db:
            rows = db.execute(query + " ORDER BY created_utc DESC, rowid DESC LIMIT ?", (*args, LIST_LIMIT)).fetchall()
            used = self._used(db)
        return [job_body(r) for r in rows], used

    @staticmethod
    def _used(db) -> int:
        return db.execute("SELECT COALESCE(SUM(CASE WHEN state='ready' THEN byte_length ELSE reserved_bytes END), 0) "
                          "FROM exports WHERE state IN ('queued', 'running', 'ready')").fetchone()[0]

    def create(self, export_id: str, user: User, camera_id: str, start: str, end: str, estimate: int):
        """Queue a job, or return the caller's job with this ID. Returns (row, created)."""
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
            if row is not None:
                if row["user_id"] != user.id:
                    raise ExportTaken()
                return row, False
            # Every unfinished job leaves a file, and the one that runs also holds its copies.
            waiting = [r["reserved_bytes"] for r in db.execute(
                "SELECT reserved_bytes FROM exports WHERE state IN ('queued', 'running')")] + [estimate]
            if shutil.disk_usage(self.directory).free < sum(waiting) + max(waiting) + FREE_MARGIN_BYTES:
                raise NoSpace()
            if self._used(db) + estimate > self.config.quota_bytes:
                raise QuotaExceeded()
            db.execute("INSERT INTO exports(id, user_id, camera_id, from_utc, to_utc, state, reserved_bytes, "
                       "created_utc) VALUES (?,?,?,?,?,'queued',?,?)",
                       (export_id, user.id, camera_id, start, end, estimate, utc(self.now())))
            row = db.execute("SELECT * FROM exports WHERE id=?", (export_id,)).fetchone()
        return row, True

    def wake(self) -> None:
        self._wake.set()

    async def cancel(self, export_id: str) -> None:
        """Stop the job if it runs and remove its file. The row stays for a while, so a repeated
        delete finds it."""
        await run_in_threadpool(self._set, export_id, "cancelled")
        if self._current is not None and self._current[0] == export_id:
            self._current[1].cancel()
        await run_in_threadpool(self.path(export_id).unlink, True)

    def _set(self, export_id: str, state: str, failure: str | None = None) -> None:
        with self.db.connect() as db:
            db.execute("UPDATE exports SET state=?, failure_code=? WHERE id=?", (state, failure, export_id))

    def _take(self):
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM exports WHERE state='queued' ORDER BY created_utc, rowid LIMIT 1").fetchone()
            if row is not None:
                db.execute("UPDATE exports SET state='running' WHERE id=?", (row["id"],))
        return row

    def _finish(self, export_id: str, joined: Path) -> None:
        """Publish the joined file, unless the job was cancelled while it ran."""
        size = joined.stat().st_size
        with self.db.connect() as db:
            changed = db.execute("UPDATE exports SET state='ready', byte_length=?, expires_utc=? "
                                 "WHERE id=? AND state='running'",
                                 (size, utc(self.now() + self.config.retention_seconds), export_id)).rowcount
            if changed:
                joined.replace(self.path(export_id))   # inside the transaction: a failed move keeps no 'ready' row

    def _fail(self, export_id: str, code: str) -> None:
        with self.db.connect() as db:
            db.execute("UPDATE exports SET state='failed', failure_code=? WHERE id=? AND state='running'",
                       (code, export_id))

    # -- worker ------------------------------------------------------------------------------
    async def _work(self) -> None:
        while True:
            self._wake.clear()
            try:
                await run_in_threadpool(self.sweep)
                while (row := await run_in_threadpool(self._take)) is not None:
                    await self._run(row)
            except Exception:   # a database or disk fault must not end the worker
                log.exception("the export worker failed; it tries again")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), SWEEP_SECONDS)

    async def _run(self, row) -> None:
        export_id, began = row["id"], time.monotonic()
        task = asyncio.create_task(self._build(row), name=f"export-{export_id}")
        self._current = (export_id, task)
        try:
            await asyncio.wait({task})
            code = None
            if not task.cancelled() and (error := task.exception()) is not None:
                code = failure_code(error)
                log.warning("export %s of %s failed: %s (%s)", export_id, row["camera_id"], code, error)
                await run_in_threadpool(self._fail, export_id, code)
            elif not task.cancelled():
                log.info("export %s of %s finished in %.1f s", export_id, row["camera_id"], time.monotonic() - began)
        finally:
            if not task.done():   # the hub is stopping
                task.cancel()
                await asyncio.wait({task})
            self._current = None
            await run_in_threadpool(shutil.rmtree, self._work_path(export_id), True)

    async def _build(self, row) -> None:
        start, end = parse_utc(row["from_utc"]), parse_utc(row["to_utc"])
        entries = usable(await self.archive.entries(row["camera_id"], start, end))
        if not entries:
            raise ExportError("source_expired")
        work = self._work_path(row["id"])
        await run_in_threadpool(lambda: work.mkdir(mode=0o700))
        parts = []
        for index, entry in enumerate(entries):
            part = work / f"{index:05d}.mp4"
            await self._fetch(entry, part)
            parts.append(part)
        with_sound = [index for index, entry in enumerate(entries)
                      if not is_video_only(entry) and entry.layout.audio_tracks]
        if with_sound:
            sounds = {index: await self._sound_of(parts[index]) for index in with_sound}
            common = Counter(sounds.values()).most_common(1)[0][0]
            for index in range(len(entries)):
                if index not in sounds:
                    parts[index] = await self._silent(parts[index], *common)
                elif sounds[index] != common:
                    parts[index] = await self._resampled(parts[index], *common)
        lines = ["ffconcat version 1.0"]
        for index, (entry, part) in enumerate(zip(entries, parts)):
            lines.append(f"file {part.name}")
            if index == 0 and start > entry.start:
                lines.append(f"inpoint {(start - entry.start).total_seconds():.3f}")
            stop = end
            if index + 1 < len(entries):
                following = entries[index + 1].start
                overlap = (entry.end - following).total_seconds()
                stop = following if overlap > OVERLAP_SECONDS else entry.end
            if stop < entry.end:
                lines.append(f"outpoint {(stop - entry.start).total_seconds():.3f}")
        (work / "parts.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        joined = work / "joined.mp4"
        maps = ["-map", "0:v:0", *(["-map", "0:a:0"] if with_sound else [])]
        await self._command(self.ffmpeg, "-nostdin", "-v", "error", "-f", "concat", "-i", str(work / "parts.txt"),
                            *maps, "-c", "copy", "-movflags", "+faststart", str(joined))
        await run_in_threadpool(self._finish, row["id"], joined)

    async def _fetch(self, entry: Entry, target: Path) -> None:
        response = await self.storage.open_media(entry.media_id)
        received = 0
        try:
            with target.open("wb") as out:
                async for chunk in response.aiter_raw():
                    await run_in_threadpool(out.write, chunk)
                    received += len(chunk)
        finally:
            await response.aclose()
        if received != entry.layout.size:
            raise ExportError("storage_unavailable", "a segment arrived incomplete")

    async def _sound_of(self, part: Path) -> tuple[int, int]:
        """Sample rate and channel count of the first audio track."""
        out = await self._command(self.ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                                  "stream=sample_rate,channels", "-of", "json", str(part))
        try:
            stream = json.loads(out)["streams"][0]
            return int(stream["sample_rate"]), int(stream["channels"])
        except (ValueError, KeyError, IndexError) as exc:
            raise ExportError("export_failed", "the sound of a segment could not be read") from exc

    async def _silent(self, part: Path, rate: int, channels: int) -> Path:
        """The same picture with a silent track of the given format."""
        target = part.with_name(f"silent-{part.name}")
        await self._command(self.ffmpeg, "-nostdin", "-v", "error", "-i", str(part), "-f", "lavfi", "-i",
                            f"anullsrc=r={rate}:cl={'mono' if channels == 1 else 'stereo'}", "-map", "0:v:0",
                            "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-shortest", str(target))
        await run_in_threadpool(part.unlink)
        return target

    async def _resampled(self, part: Path, rate: int, channels: int) -> Path:
        """The same picture with the sound in the given format."""
        target = part.with_name(f"sound-{part.name}")
        await self._command(self.ffmpeg, "-nostdin", "-v", "error", "-i", str(part), "-map", "0:v:0", "-map", "0:a:0",
                            "-c:v", "copy", "-c:a", "aac", "-ar", str(rate), "-ac", str(channels), str(target))
        await run_in_threadpool(part.unlink)
        return target

    @staticmethod
    async def _command(*args: str) -> bytes:
        process = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(process.communicate(), FFMPEG_TIMEOUT_SECONDS)
        except BaseException as exc:
            if process.returncode is None:
                process.kill()
            await process.wait()
            if isinstance(exc, asyncio.TimeoutError):
                raise ExportError("export_failed", "FFmpeg took too long") from exc
            raise
        if process.returncode != 0:
            text = err.decode("utf-8", "replace")
            code = "no_space" if "No space left" in text else "export_failed"
            raise ExportError(code, text.strip().splitlines()[-1][:200] if text.strip() else "FFmpeg failed")
        return out


def failure_code(error: BaseException) -> str:
    if isinstance(error, ExportError):
        return error.code
    if isinstance(error, StorageStatus) and error.status in (404, 410):
        return "source_expired"
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return "no_space"
    # httpx errors while a body is read are not wrapped by the storage client
    if isinstance(error, (StorageStatus, StorageUnavailable)) or type(error).__module__.startswith("httpx"):
        return "storage_unavailable"
    return "export_failed"


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    export_id: Annotated[str, StringConstraints(pattern=UUID)]
    camera_id: Annotated[str, StringConstraints(pattern=IDENTIFIER)]
    from_utc: str
    to_utc: str


def export_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, client_key, timestamp, storage_error) -> None:
    def hub():
        return hub_ref()

    def may_export(user: User, camera_id: str) -> bool:
        return hub().camera(camera_id) is not None and "export" in hub().accounts.actions_for(user, camera_id)

    def audit(request: Request, session: Session, action: str, export_id: str) -> None:
        hub().accounts.audit(action, "success", actor=session.user, address=client_key(request),
                             target=("export", export_id), request_id=request.state.request_id)

    def owned(export_id: str, session: Session):
        row = hub().exports.find(export_id)
        if row is None or (row["user_id"] != session.user.id and not session.user.is_admin):
            raise ApiError(404, "not_found", "no such export")
        return row

    @api.get("/exports")
    def list_exports(session: SessionDep):
        jobs, used = hub().exports.listing(session.user)
        return {"jobs": jobs, "quota": {"used_bytes": used, "max_bytes": hub().exports.config.quota_bytes}}

    @api.post("/exports")
    async def create_export(body: ExportRequest, request: Request, session: SessionDep):
        exports = hub().exports
        actions = await run_in_threadpool(hub().accounts.actions_for, session.user, body.camera_id)
        if await run_in_threadpool(hub().camera, body.camera_id) is None or not actions:
            raise ApiError(404, "not_found", "no such camera")
        if "export" not in actions:
            raise ApiError(403, "forbidden", "you do not hold the export grant on this camera")
        known = await run_in_threadpool(exports.find, body.export_id)
        if known is not None and known["user_id"] == session.user.id:
            return JSONResponse(job_body(known), status_code=200)
        start, end = timestamp(body.from_utc, "from_utc"), timestamp(body.to_utc, "to_utc")
        if end <= start:
            raise ApiError(400, "invalid_window", "to_utc must be after from_utc")
        longest = exports.config.max_range_seconds
        if end - start > timedelta(seconds=longest):
            raise ApiError(400, "window_too_large", f"an export covers at most {longest // 60} minutes")
        try:
            entries = usable(await hub().archive.entries(body.camera_id, start, end))
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        except MediaFormatError:
            entries = []
        if not entries:
            raise ApiError(404, "no_footage", "there is no recording in that range")
        estimate = int(sum(e.layout.size for e in entries) * LAYOUT_ALLOWANCE)
        try:
            row, created = await run_in_threadpool(exports.create, body.export_id, session.user, body.camera_id,
                                                   iso_ms(start), iso_ms(end), estimate)
        except QuotaExceeded:
            raise ApiError(409, "export_quota_exceeded", "this export would go over the quota") from None
        except NoSpace:
            raise ApiError(409, "export_no_space", "the hub disk has no room for this export") from None
        except ExportTaken:
            raise ApiError(409, "export_exists", "that export ID is in use") from None
        if created:
            await run_in_threadpool(audit, request, session, "export.create", body.export_id)
            exports.wake()
        return JSONResponse(job_body(row), status_code=202 if created else 200)

    @api.get("/exports/{export_id}")
    def get_export(export_id: str, session: SessionDep):
        return job_body(owned(export_id, session))

    @api.delete("/exports/{export_id}", status_code=204)
    async def delete_export(export_id: str, request: Request, session: SessionDep):
        row = await run_in_threadpool(owned, export_id, session)
        if row["state"] != "cancelled":
            await hub().exports.cancel(export_id)
            await run_in_threadpool(audit, request, session, "export.delete", export_id)
        return Response(status_code=204)

    @api.get("/exports/{export_id}/download")
    def download_export(export_id: str, session: SessionDep):
        row = owned(export_id, session)
        if row["state"] == "cancelled" or not may_export(session.user, row["camera_id"]):
            raise ApiError(404, "not_found", "no such export")
        if row["state"] == "expired" or (row["state"] == "ready" and row["expires_utc"] <= utc(time.time())):
            raise ApiError(410, "gone", "the export has expired")
        if row["state"] != "ready":
            raise ApiError(409, "export_not_ready", "the export is not finished")
        path = hub().exports.path(export_id)
        if not path.is_file():
            raise ApiError(410, "gone", "the export file is no longer there")
        stamp = "-".join(parse_utc(row[name]).strftime("%Y%m%dT%H%M%SZ") for name in ("from_utc", "to_utc"))
        return FileResponse(path, media_type="video/mp4", filename=f"{row['camera_id']}-{stamp}.mp4",
                            headers={"Cache-Control": "private, no-store"})
