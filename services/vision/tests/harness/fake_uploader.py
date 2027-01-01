"""An uploader that keeps what it receives in memory."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from picket_vision.uploader import ActivityReceipt, Receipt, SpoolFileMissing, UploadError, UploadRejected


class FakeUploader:
    """In-memory storage for tests. ``online`` and ``fail_next`` simulate outages; the same id
    with another checksum is a conflict, the same id and checksum answers again without storing."""

    def __init__(self) -> None:
        self.online = True
        self.fail_next = 0
        self.lose_answer_next = 0   # stores the item, then fails as if the answer got lost
        self.reject_ids: set[str] = set()
        self.store: dict[str, tuple[str, int, str]] = {}   # id -> (sha256, bytes, kind)
        self.calls: list[str] = []
        self.activity: dict[str, dict] = {}        # window_id -> window with the highest revision
        self.activity_reports: list[str] = []
        self.lock = threading.Lock()

    def _put(self, kind: str, media_id: str, path: Path, metadata: dict) -> Receipt:
        with self.lock:
            self.calls.append(media_id)
            if not path.exists():
                raise SpoolFileMissing("the spooled file is not on disk")
            if not self.online:
                raise UploadError("storage unreachable")
            if self.fail_next > 0:
                self.fail_next -= 1
                raise UploadError("storage answered 503")
            if media_id in self.reject_ids:
                raise UploadRejected("storage answered 409")
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != metadata["sha256"] or len(data) != metadata["byte_length"]:
                raise UploadRejected("storage answered 400")
            previous = self.store.get(media_id)
            if previous is not None and previous[0] != digest:
                raise UploadRejected("storage answered 409")
            self.store.setdefault(media_id, (digest, len(data), kind))
            if self.lose_answer_next > 0:
                self.lose_answer_next -= 1
                raise UploadError("answer lost")
            return Receipt(media_id, digest, len(data), metadata["camera_id"], already_present=previous is not None)

    def put_segment(self, path: Path, metadata: dict) -> Receipt:
        return self._put("segment", metadata["segment_id"], path, metadata)

    def put_clip(self, path: Path, metadata: dict) -> Receipt:
        return self._put("clip", metadata["clip_id"], path, metadata)

    def post_activity(self, report_id: str, camera_id: str, windows: list[dict]) -> ActivityReceipt:
        with self.lock:
            if not self.online:
                raise UploadError("storage unreachable")
            if self.fail_next > 0:
                self.fail_next -= 1
                raise UploadError("storage answered 503")
            self.activity_reports.append(report_id)
            applied = ignored = 0
            for window in windows:
                known = self.activity.get(window["window_id"])
                if known is not None and known["revision"] >= window["revision"]:
                    ignored += 1
                else:
                    self.activity[window["window_id"]] = dict(window, camera_id=camera_id)
                    applied += 1
            return ActivityReceipt(report_id, applied, ignored)

    def ping(self) -> bool:
        return self.online
