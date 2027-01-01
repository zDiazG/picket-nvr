"""Whether a segment's audio covers its picture (fmp4.audio_complete), and the lazy measurement of rows
that predate the audio state (Index.measure_missing).

The segments are built in memory from boxes, so each test states the sample timing it means and the
expected answer follows from the rule. No encoder is involved: the rule reads the timing only."""

from __future__ import annotations

import shutil
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import fmp4, index as index_module  # noqa: E402
from picket_storage.media import MediaError  # noqa: E402
from picket_storage.timeutil import format_utc  # noqa: E402

VIDEO_TS = 1000     # ticks per second of the video track
AUDIO_TS = 48000    # ticks per second of the audio track
AUDIO_FRAME = 1024  # ticks per AAC frame at 48 kHz


def box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def full(kind: bytes, payload: bytes, flags: int = 0, version: int = 0) -> bytes:
    return box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def trak(track_id: int, handler: bytes, entry: bytes, timescale: int) -> bytes:
    tkhd = full(b"tkhd", struct.pack(">IIII", 0, 0, track_id, 0) + bytes(68), flags=3)
    mdhd = full(b"mdhd", struct.pack(">IIII", 0, 0, timescale, 0) + bytes(4))
    hdlr = full(b"hdlr", struct.pack(">I4s", 0, handler) + bytes(13))
    stsd = full(b"stsd", struct.pack(">I", 1) + box(entry, bytes(40)))
    return box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, box(b"minf", box(b"stbl", stsd))))


def trex(track_id: int, default_duration: int) -> bytes:
    return full(b"trex", struct.pack(">IIIII", track_id, 1, default_duration, 0, 0))


def init_part(audio: bool) -> bytes:
    ftyp = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso5mp41")
    traks = [trak(1, b"vide", b"avc1", VIDEO_TS)]
    trexes = [trex(1, 100)]
    if audio:
        traks.append(trak(2, b"soun", b"mp4a", AUDIO_TS))
        trexes.append(trex(2, AUDIO_FRAME))
    return ftyp + box(b"moov", full(b"mvhd", bytes(96)), *traks, box(b"mvex", *trexes))


def traf(track: int, base: int, durations: list[int], sizes: list[int], data_offset: int) -> bytes:
    tfhd = full(b"tfhd", struct.pack(">I", track), flags=0x020000)   # base is the moof
    tfdt = full(b"tfdt", struct.pack(">Q", base), version=1)
    entries = b"".join(struct.pack(">II", d, s) for d, s in zip(durations, sizes))
    trun = full(b"trun", struct.pack(">Ii", len(durations), data_offset) + entries, flags=0x301)
    return box(b"traf", tfhd, tfdt, trun)


def fragment(video: tuple[int, list[int]], audio: tuple[int, list[int]] | None) -> bytes:
    """One moof and its mdat. The video samples are 4 bytes each, the audio samples 2 bytes each."""
    v_sizes = [4] * len(video[1])
    a_sizes = [2] * len(audio[1]) if audio else []
    payload_audio = b"a" * sum(a_sizes)
    payload_video = b"v" * sum(v_sizes)

    def moof(audio_at: int, video_at: int) -> bytes:
        trafs = []
        if audio:
            trafs.append(traf(2, audio[0], audio[1], a_sizes, audio_at))
        trafs.append(traf(1, video[0], video[1], v_sizes, video_at))
        return box(b"moof", full(b"mfhd", struct.pack(">I", 1)), *trafs)

    size = len(moof(0, 0))
    return moof(size + 8, size + 8 + len(payload_audio)) + box(b"mdat", payload_audio + payload_video)


def segment(fragments: list[tuple[tuple[int, list[int]], tuple[int, list[int]] | None]], audio: bool = True) -> bytes:
    return init_part(audio) + b"".join(fragment(v, a) for v, a in fragments)


def write(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def audio_of(data_root: Path, relative: str):
    return fmp4.audio_complete(fmp4.scan(data_root / relative))


SECOND = AUDIO_TS // 1       # ticks of audio per second
HALF = AUDIO_TS // 2         # a 0.5 s audio sample
VIDEO_100 = [100] * 30       # 30 video samples of 0.1 s: 3.0 s of picture


class AudioCoverage(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def check(self, name: str, data: bytes):
        return audio_of(self.root, write(self.root, name, data).name)

    def test_audio_that_covers_the_picture_is_complete(self) -> None:
        data = segment([((0, VIDEO_100), (0, [HALF] * 6))])
        self.assertIs(self.check("complete.mp4", data), True)

    def test_a_track_without_samples_is_incomplete(self) -> None:
        data = segment([((0, VIDEO_100), None)])
        self.assertIs(self.check("empty.mp4", data), False)

    def test_a_drop_of_more_than_half_a_second_in_the_middle_is_incomplete(self) -> None:
        data = segment([
            ((0, [100] * 15), (0, [HALF] * 2)),          # audio 0.0 to 1.0 s
            ((1500, [100] * 15), (96000, [HALF] * 2)),   # audio 2.0 to 3.0 s: a 1.0 s hole
        ])
        self.assertIs(self.check("drop.mp4", data), False)

    def test_jitter_of_three_tenths_of_a_second_is_complete(self) -> None:
        data = segment([
            ((0, [100] * 15), (14400, [HALF] * 2)),      # starts 0.3 s late, ends 1.3 s
            ((1500, [100] * 15), (76800, [HALF] * 2)),   # 0.3 s hole, then 1.6 s to 2.6 s
        ])
        self.assertIs(self.check("jitter.mp4", data), True)

    def test_audio_ending_half_a_second_or_more_early_is_incomplete(self) -> None:
        data = segment([((0, VIDEO_100), (0, [HALF] * 4))])   # audio stops at 2.0 s
        self.assertIs(self.check("early-end.mp4", data), False)

    def test_audio_starting_more_than_half_a_second_late_is_incomplete(self) -> None:
        data = segment([((0, VIDEO_100), (28800, [HALF] * 5))])   # starts at 0.6 s
        self.assertIs(self.check("late-start.mp4", data), False)

    def test_no_audio_track_is_not_a_verdict(self) -> None:
        data = segment([((0, VIDEO_100), None)], audio=False)
        self.assertIsNone(self.check("video.mp4", data))

    def test_a_file_that_is_not_fragmented_is_a_media_error(self) -> None:
        path = write(self.root, "junk.mp4", b"not an mp4 file at all")
        with self.assertRaises(MediaError):
            fmp4.scan(path)

    def test_the_default_audio_duration_of_the_trex_is_read(self) -> None:
        path = write(self.root, "trex.mp4", segment([((0, VIDEO_100), None)]))
        self.assertEqual(fmp4.scan(path).tracks[2].default_duration, AUDIO_FRAME)


class BackfillCase(unittest.TestCase):
    CAMERA = "cam01"
    SINCE = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)
    UNTIL = datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.index = index_module.Index(self.root / "index.sqlite3")
        self.addCleanup(self.index.close)

    def row(self, name: str, minute: int, audio_state) -> None:
        start = datetime(2026, 12, 13, 0, minute, tzinfo=timezone.utc)
        end = datetime(2026, 12, 13, 0, minute + 5, tzinfo=timezone.utc)
        with self.index.db:
            self.index.db.execute(
                "INSERT INTO segments (segment_id, camera_id, kind, relative_path, start_utc, end_utc, "
                "duration_ms, byte_length, sha256, integrity, origin, source_node, audio_state) "
                "VALUES (?,?,?,?,?,?,?,?,?,'verified',NULL,NULL,?)",
                (f"id-{name}", self.CAMERA, "continuous", f"continuous/{name}.mp4", format_utc(start),
                 format_utc(end), 300_000, 1, "0" * 64, audio_state))


class LazyMeasurement(BackfillCase):
    def test_rows_without_a_state_are_measured_in_bounded_batches(self) -> None:
        write(self.root, "continuous/complete.mp4", segment([((0, VIDEO_100), (0, [HALF] * 6))]))
        write(self.root, "continuous/drop.mp4", segment([((0, VIDEO_100), (0, [HALF] * 2))]))
        write(self.root, "continuous/video.mp4", segment([((0, VIDEO_100), None)], audio=False))
        self.row("complete", 0, None)
        self.row("drop", 5, None)
        self.row("video", 10, None)
        self.row("missing", 15, None)   # the file is gone: counted as incomplete, never as a hole

        self.assertEqual(self.index.measure_missing(self.CAMERA, self.SINCE, self.UNTIL, self.root, budget=2), 2)
        self.assertEqual(self.index.measure_missing(self.CAMERA, self.SINCE, self.UNTIL, self.root, budget=2), 2)
        self.assertEqual(self.index.measure_missing(self.CAMERA, self.SINCE, self.UNTIL, self.root, budget=2), 0)

        states = dict(self.index.db.execute("SELECT segment_id, audio_state FROM segments"))
        self.assertEqual(states, {"id-complete": "complete", "id-drop": "incomplete",
                                  "id-video": "none", "id-missing": "incomplete"})

    def test_the_coverage_answer_carries_the_measured_state(self) -> None:
        write(self.root, "continuous/complete.mp4", segment([((0, VIDEO_100), (0, [HALF] * 6))]))
        self.row("complete", 0, None)
        self.index.measure_missing(self.CAMERA, self.SINCE, self.UNTIL, self.root)
        found = self.index.coverage_detail(self.CAMERA, self.SINCE, self.UNTIL)
        segments = [s for item in found for s in item.get("segments", [])]
        self.assertEqual([s["audio_state"] for s in segments], ["complete"])

    def test_the_state_of_a_sidecar(self) -> None:
        self.assertIsNone(index_module.audio_state_of({}), "an unmeasured sidecar has no state")
        self.assertEqual(index_module.audio_state_of({"audio_complete": None}), "none")
        self.assertEqual(index_module.audio_state_of({"audio_complete": True}), "complete")
        self.assertEqual(index_module.audio_state_of({"audio_complete": False}), "incomplete")


if __name__ == "__main__":
    unittest.main()
