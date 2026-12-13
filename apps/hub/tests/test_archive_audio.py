"""Segments whose audio track carries no samples: the initialization part is served without it.

The fixtures are hand-made boxes (tests/harness/fmp4.py), so each byte is known. Box-level tests run
the archive against a fake storage; the last test runs the hub against the stub storage node.
"""

import asyncio
import struct
from datetime import timedelta

from fastapi.testclient import TestClient

from picket_hub import archive, mp4
from picket_hub.archive import Archive, Entry, hls_playlist
from tests.conftest import ORIGIN, Browser, make_config, running
from tests.harness.fmp4 import init_segment, segment
from tests.harness.stub_storage import BASE, StubStorage, new_media_id

WINDOW = "from=2026-11-14T10:00:00Z&to=2026-11-14T10:00:09Z"


class FakeStorage:
    """The two calls the archive makes on storage: a prefix of a medium and its size."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.reads = files, []

    async def media_prefix(self, media_id: str, length: int) -> tuple[bytes, int]:
        self.reads.append(length)
        data = self.files[media_id]
        return data[:length], len(data)


def layout_of(data: bytes):
    storage = FakeStorage({"m": data})
    return asyncio.run(Archive(storage).layout("m")), storage


def children_kinds(data: bytes) -> list[bytes]:
    return [box.kind for box in mp4.children(data)]


def fragment_of(data: bytes) -> bytes:
    return next(box.data for box in mp4.children(data) if box.kind == b"moof")


def test_tracks_and_samples_of_a_segment():
    init = init_segment()
    assert mp4.tracks(init) == {1: b"vide", 2: b"soun"}
    assert mp4.samples_per_track(fragment_of(segment(video_samples=30, audio_samples=0))) == {1: 30, 2: 0}
    assert mp4.samples_per_track(fragment_of(segment(video_samples=30, audio_samples=None))) == {1: 30}
    assert mp4.samples_per_track(fragment_of(segment(audio_samples=40))) == {1: 30, 2: 40}


def test_without_tracks_drops_the_audio_trak_and_its_trex_and_keeps_the_video_intact():
    init = init_segment()
    rewritten = mp4.without_tracks(init, {2})
    assert mp4.tracks(rewritten) == {1: b"vide"}
    moov = mp4.moov_of(rewritten)
    assert moov is not None and moov.size == len(moov.data)
    trexes = mp4.find(mp4.find(moov, b"mvex")[0], b"trex")
    assert [struct.unpack(">I", t.payload[4:8])[0] for t in trexes] == [1]
    # the video trak is the same bytes as before, and the file is exactly the audio pieces shorter
    video_trak = mp4.find(mp4.moov_of(init), b"trak")[0].data
    audio_trak = mp4.find(mp4.moov_of(init), b"trak")[1].data
    audio_trex = mp4.find(mp4.find(mp4.moov_of(init), b"mvex")[0], b"trex")[1].data
    assert video_trak in rewritten
    assert len(rewritten) == len(init) - len(audio_trak) - len(audio_trex)
    # every box still walks to its parent's end, so the sizes of moov and mvex are right
    assert children_kinds(rewritten) == [b"ftyp", b"moov"]
    mvex = mp4.find(moov, b"mvex")[0]
    assert mvex.size == len(mvex.data)
    assert len(mp4.children(mvex.data, mvex.header)) == 1   # only the video trex is left


def test_init_without_silent_audio_only_changes_segments_with_an_empty_audio_track():
    normal = segment(audio_samples=40)
    init = normal[:len(init_segment())]
    assert mp4.init_without_silent_audio(init, fragment_of(normal)) is None
    for silent in (segment(audio_samples=0), segment(audio_samples=None)):
        rewritten = mp4.init_without_silent_audio(silent[:len(init_segment())], fragment_of(silent))
        assert rewritten == mp4.without_tracks(init_segment(), {2})
    video_only = segment(audio=False)
    assert mp4.init_without_silent_audio(init_segment(audio=False), fragment_of(video_only)) is None


def test_a_normal_segment_is_served_as_stored():
    data = segment(audio_samples=40)
    layout, _ = layout_of(data)
    assert layout.init_bytes is None
    assert layout.init == len(init_segment()) and layout.size == len(data)


def test_a_segment_without_an_audio_track_costs_one_read():
    layout, storage = layout_of(segment(audio=False, video_samples=20000, video_sizes=True))
    assert layout.init_bytes is None
    assert storage.reads == [archive.PREFIX_BYTES], "no read beyond the prefix is made for a video-only segment"


def test_an_empty_audio_segment_gets_a_rewritten_initialization():
    data = segment(audio_samples=0)
    layout, _ = layout_of(data)
    assert layout.init == len(init_segment())         # the body still starts where the stored init ends
    assert layout.init_bytes == mp4.without_tracks(init_segment(), {2})
    assert mp4.tracks(layout.init_bytes) == {1: b"vide"}


def test_a_missing_audio_fragment_counts_as_empty():
    data = segment(audio_samples=None)
    layout, _ = layout_of(data)
    assert layout.init_bytes == mp4.without_tracks(init_segment(), {2})


def test_a_large_first_fragment_is_read_in_full_before_the_decision():
    # the first moof is bigger than the 64 KiB prefix: the audio traf sits past it
    data = segment(video_samples=20000, video_sizes=True, audio_samples=0)
    assert len(fragment_of(data)) > archive.PREFIX_BYTES
    layout, storage = layout_of(data)
    assert layout.init_bytes == mp4.without_tracks(init_segment(), {2})
    assert max(storage.reads) >= len(fragment_of(data)) + len(init_segment())


def test_a_fragment_over_the_bound_leaves_the_segment_as_stored(monkeypatch):
    monkeypatch.setattr(archive, "MAX_FRAGMENT_HEADER", 4096)
    layout, _ = layout_of(segment(video_samples=20000, video_sizes=True, audio_samples=0))
    assert layout.init_bytes is None


def test_a_truncated_fragment_leaves_the_segment_as_stored():
    data = segment(video_samples=20000, video_sizes=True, audio_samples=0)
    cut = data[:len(init_segment()) + 1000]   # the moof is declared longer than the medium
    layout, _ = layout_of(cut)
    assert layout.init_bytes is None


def test_the_playlist_names_the_rewritten_init_and_keeps_the_others_as_ranges():
    normal = segment(audio_samples=40)
    silent = segment(audio_samples=0)
    entries = []
    for index, data in enumerate((normal, silent)):
        layout, _ = layout_of(data)
        start = BASE + timedelta(seconds=3 * index)
        entries.append(Entry(f"id{index}", start, start + timedelta(seconds=3), layout))
    text = hls_playlist(entries, "/api/v1/media")
    lines = text.splitlines()
    assert lines[0] == "#EXTM3U" and lines[-1] == "#EXT-X-ENDLIST"
    assert "CODECS" not in text and "mp4a" not in text
    maps = [line for line in lines if line.startswith("#EXT-X-MAP:")]
    assert maps[0] == f'#EXT-X-MAP:URI="/api/v1/media/id0",BYTERANGE="{len(init_segment())}@0"'
    assert maps[1] == '#EXT-X-MAP:URI="/api/v1/media/id1/init"'
    assert text.count("#EXT-X-DISCONTINUITY") == 2
    # the fragments of the silent segment are still the stored bytes after the init
    body = len(silent) - len(init_segment())
    assert f"#EXT-X-BYTERANGE:{body}@{len(init_segment())}" in text


def test_the_hub_serves_the_rewritten_init_for_an_empty_audio_segment(tmp_path, pki):
    folder = tmp_path / "segments"
    folder.mkdir()
    normal, silent, absent = new_media_id(), new_media_id(), new_media_id()
    variants = {normal: segment(audio_samples=40), silent: segment(audio_samples=0),
                absent: segment(audio_samples=None)}
    files = {}
    for media_id, data in variants.items():
        path = folder / f"{media_id}.mp4"
        path.write_bytes(data)
        files[media_id] = path
    intervals = [{"start": BASE, "end": BASE + timedelta(seconds=9),
                  "state": "recorded", "media_ids": [normal, silent, absent]}]
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, files, intervals) as stub:
        config = make_config(tmp_path, pki, stub.url)
        with running(config) as (app, browser):
            assert browser.setup(config).status_code == 201
            text = browser.get(f"/api/v1/cameras/cam01/playlist?{WINDOW}").text

            maps = [line for line in text.splitlines() if line.startswith("#EXT-X-MAP:")]
            assert len(maps) == 3 and "CODECS" not in text
            assert maps[0].endswith(f'BYTERANGE="{len(init_segment())}@0"')
            assert maps[1] == f'#EXT-X-MAP:URI="/api/v1/media/{silent}/init"'
            assert maps[2] == f'#EXT-X-MAP:URI="/api/v1/media/{absent}/init"'   # no audio fragment at all
            assert text.count("#EXT-X-DISCONTINUITY") == 3 and text.rstrip().endswith("#EXT-X-ENDLIST")

            served = browser.get(f"/api/v1/media/{silent}/init")
            assert served.status_code == 200 and served.headers["content-type"] == "video/mp4"
            assert served.content == mp4.without_tracks(init_segment(), {2})
            assert served.headers["cache-control"].startswith("private")

            # the body after the stored init is still the medium; init + body make a valid segment
            body = browser.get(f"/api/v1/media/{silent}", headers={"Range": f"bytes={len(init_segment())}-"})
            assert body.status_code == 206
            combined = served.content + body.content
            assert children_kinds(combined) == [b"ftyp", b"moov", b"moof", b"mdat"]
            assert mp4.tracks(combined) == {1: b"vide"}

            # a segment whose audio has samples keeps its stored init: no route for it
            assert browser.get(f"/api/v1/media/{normal}/init").status_code == 404
            assert browser.get(f"/api/v1/media/{absent}/init").status_code == 200
            assert browser.get("/api/v1/media/11111111-2222-4333-8444-555555555555/init").status_code == 404
            assert browser.get("/api/v1/media/not-a-uuid/init").status_code == 404

            anonymous = Browser(TestClient(app, base_url=ORIGIN))
            assert anonymous.get(f"/api/v1/media/{silent}/init").status_code == 401
