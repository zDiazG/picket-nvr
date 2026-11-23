"""Box parsing of segment files, on real FFmpeg output and on damaged input."""

import struct

import pytest

from tests.conftest import require
from tests.harness.media import ffmpeg_available, make_fragmented_mp4
from watchpost_hub.archive import MediaFormatError, init_length


def test_init_length_of_a_real_segment(tmp_path):
    require("ffmpeg", ffmpeg_available())
    data = make_fragmented_mp4(tmp_path / "s.mp4", seconds=2.0).read_bytes()
    length = init_length(data[:64 * 1024])
    assert length is not None and 0 < length < len(data)
    assert data[length + 4:length + 8] == b"moof" and data[4:8] == b"ftyp"
    assert init_length(data[:20]) is None   # too short to tell, not an error


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def test_init_length_rules():
    assert init_length(box(b"ftyp", b"x" * 8) + box(b"moov", b"y" * 20) + box(b"moof")) == 16 + 28
    with pytest.raises(MediaFormatError):   # a plain MP4 with its mdat first is not fragmented
        init_length(box(b"ftyp") + box(b"mdat", b"z" * 8) + box(b"moov"))
    with pytest.raises(MediaFormatError):
        init_length(box(b"ftyp") + box(b"moof"))   # a fragment before any initialization
    with pytest.raises(MediaFormatError):
        init_length(struct.pack(">I4s", 3, b"free") + b"\0" * 16)   # impossible box size
