"""Audio runs of a playlist and the video-only route of a segment.

The fixtures are hand-made fragments (tests/harness/fragments.py) with real sample bytes, so a test
can find each video sample in the output by its content and check its position.
"""

import asyncio
import struct
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from picket_hub import mp4
from picket_hub.archive import (Archive, Entry, Layout, MediaFormatError, audio_state, hls_playlist,
                                is_video_only, runs, video_fragments, video_init)
from tests.conftest import ORIGIN, Browser, make_config, running
from tests.harness import fragments as build
from tests.harness.stub_storage import BASE, StubStorage, new_media_id

TWO_FRAGMENTS = [
    dict(video=[100, 100, 100], audio=[50, 50, 50]),
    dict(video=[100, 100, 100], audio=[50, 50, 50], video_base=300, audio_base=3072, video_first=3),
]
# audio samples stop halfway: the second fragment has an audio traf without a sample
AUDIO_DROPS = [
    dict(video=[100, 100, 100], audio=[50, 50, 50]),
    dict(video=[100, 100, 100], audio=[], video_base=300, audio_base=3072, video_first=3),
]


def fragments_of(*kwargs_list) -> bytes:
    """The fragments of a segment (no initialization part), as the builder makes them."""
    return b"".join(build.fragment(**kwargs) for kwargs in kwargs_list)


def top_level(data: bytes) -> list:
    return mp4.children(data)


def video_samples(data: bytes) -> list[bytes]:
    """The bytes of every video sample of a fragments stream, found through each trun's data offset."""
    found = []
    for moof in top_level(data):
        if moof.kind != b"moof":
            continue
        for traf in mp4.find(moof, b"traf"):
            track = struct.unpack(">I", mp4.find(traf, b"tfhd")[0].payload[4:8])[0]
            if track != 1:
                continue
            for trun in mp4.find(traf, b"trun"):
                count = struct.unpack(">I", trun.payload[4:8])[0]
                offset = struct.unpack(">i", trun.payload[8:12])[0]
                sizes = [struct.unpack(">I", trun.payload[16 + 8 * i:20 + 8 * i])[0] for i in range(count)]
                at = moof.offset + offset
                for size in sizes:
                    found.append(data[at:at + size])
                    at += size
    return found


def expected_video(fragments: list[dict]) -> list[bytes]:
    samples = []
    for kwargs in fragments:
        first = kwargs.get("video_first", 0)
        samples += [bytes([build.VIDEO_BYTE + first + index]) * size for index, size in enumerate(kwargs["video"])]
    return samples


def rewrite_all(data: bytes, drop: set[int]) -> bytes:
    """Whole-buffer rewrite, the reference for the streaming one."""
    out = bytearray()
    for box in top_level(data):
        raw = data[box.offset:box.end]
        out += mp4.drop_tracks_from_moof(raw, drop) if box.kind == b"moof" else raw
    return bytes(out)


async def collect(chunks, drop: set[int]) -> bytes:
    async def feed():
        for chunk in chunks:
            yield chunk
    out = bytearray()
    async for piece in video_fragments(feed(), drop):
        out += piece
    return bytes(out)


def chunked(data: bytes, size: int) -> list[bytes]:
    return [data[i:i + size] for i in range(0, len(data), size)]


# -- the moof rewrite ------------------------------------------------------------------------------

@pytest.mark.parametrize("audio_first", [True, False])
def test_the_audio_traf_goes_and_each_video_sample_stays_where_its_offset_says(audio_first):
    stream = fragments_of(*[dict(kwargs, audio_first=audio_first) for kwargs in TWO_FRAGMENTS])
    rewritten = rewrite_all(stream, {2})
    assert video_samples(rewritten) == video_samples(stream) == expected_video(TWO_FRAGMENTS)
    moofs = [box for box in top_level(rewritten) if box.kind == b"moof"]
    assert len(moofs) == 2
    for moof in moofs:
        trafs = mp4.find(moof, b"traf")
        assert len(trafs) == 1
        assert mp4.find(trafs[0], b"tfhd")[0].payload[4:8] == struct.pack(">I", 1)
        assert moof.size == len(moof.data)
    assert len(rewritten) < len(stream)


def test_a_moof_without_the_audio_track_is_not_changed():
    fragment = build.fragment(video=[100, 100], audio=None)
    first = top_level(fragment)[0]
    assert mp4.drop_tracks_from_moof(fragment[:first.end], {2}) == fragment[:first.end]


def test_a_moof_with_an_explicit_base_offset_is_refused():
    moof = build.fragment(video=[100], audio=[50])
    first = top_level(moof)[0]
    data = bytearray(moof[:first.end])
    tfhd_at = data.index(b"tfhd") - 4
    data[tfhd_at + 8 + 3] |= 0x01            # base-data-offset-present flag, without its 8 bytes
    with pytest.raises(mp4.BoxError):
        mp4.drop_tracks_from_moof(bytes(data), {2})


def test_a_moof_whose_offsets_do_not_follow_the_moof_is_refused_only_when_a_fragment_is_dropped():
    moof = build.fragment(video=[100, 100], audio=[50, 50])
    first = top_level(moof)[0]
    data = bytearray(moof[:first.end])
    at = data.find(b"tfhd")
    while at != -1:
        data[at + 5] &= ~0x02                 # the flags of this tfhd: default-base-is-moof (0x020000) cleared
        at = data.find(b"tfhd", at + 4)
    data = bytes(data)
    assert mp4.drop_tracks_from_moof(data, set()) == data
    with pytest.raises(mp4.BoxError):
        mp4.drop_tracks_from_moof(data, {2})


def test_the_streaming_rewrite_equals_the_whole_rewrite_for_any_chunking():
    stream = fragments_of(*AUDIO_DROPS, *TWO_FRAGMENTS)
    expected = rewrite_all(stream, {2})
    for size in (1, 7, 64, 4096, len(stream)):
        assert asyncio.run(collect(chunked(stream, size), {2})) == expected, size


def test_a_segment_cut_inside_a_box_is_a_format_error():
    stream = fragments_of(*TWO_FRAGMENTS)
    for cut in (5, len(stream) // 2 + 3, len(stream) - 1):
        with pytest.raises(MediaFormatError):
            asyncio.run(collect(chunked(stream[:cut], 9), {2}))


def test_video_init_drops_the_audio_track_and_its_mp4a_entry():
    init = build.init_segment()
    layout = Layout(init=len(init), size=len(init), init_bytes=init, audio_tracks=frozenset({2}))
    rewritten = video_init(layout)
    assert mp4.tracks(rewritten) == {1: b"vide"}
    assert b"mp4a" not in rewritten and b"soun" not in rewritten
    untouched = Layout(init=len(init), size=len(init), init_bytes=init, audio_tracks=frozenset())
    assert video_init(untouched) == init


# -- runs and the playlist ------------------------------------------------------------------------

def layout(audio_tracks=frozenset({2})) -> Layout:
    return Layout(init=100, size=500, init_bytes=b"x" * 100, audio_tracks=audio_tracks)


def entry(state: str, at: int, media_id: str | None = None, seconds: int = 6) -> Entry:
    start = BASE + timedelta(seconds=at)
    return Entry(media_id or new_media_id(), start, start + timedelta(seconds=seconds), layout(), state)


def run_lengths(states: list[str]) -> list[int]:
    return [len(group) for group in runs([entry(state, 6 * index) for index, state in enumerate(states)])]


@pytest.mark.parametrize("state,video", [("complete", False), ("incomplete", True), ("none", True)])
def test_a_segment_plays_video_only_unless_its_audio_covers_the_picture(state, video):
    assert is_video_only(entry(state, 0)) is video


@pytest.mark.parametrize("states,lengths", [
    (["complete", "complete"], [2]),
    (["none", "none"], [2]),
    (["incomplete"], [1]),
    (["complete", "none"], [1, 1]),
    (["none", "complete"], [1, 1]),
    (["complete", "incomplete"], [1, 1]),
    (["complete", "incomplete", "none", "complete"], [1, 2, 1]),     # audio -> silent -> audio
    (["incomplete", "complete", "incomplete"], [1, 1, 1]),          # silent -> audio -> silent
    (["none", "incomplete", "complete", "complete", "none"], [2, 2, 1]),
])
def test_consecutive_segments_of_one_audio_class_form_a_run(states, lengths):
    assert run_lengths(states) == lengths


def test_a_gap_between_segments_inside_a_run_stays_inside_it():
    first = entry("none", 0)
    second = entry("incomplete", 10)                     # four seconds of wall-clock hole
    assert [len(group) for group in runs([first, second])] == [2]


def test_audio_states_map_the_coverage_field_as_clients_read_it():
    assert audio_state({"audio_complete": True}) == "complete"
    assert audio_state({"audio_complete": False}) == "incomplete"
    assert audio_state({"audio_complete": None}) == "none"
    assert audio_state({}) == "complete"                 # older node: the field is missing, as for clients


def test_an_older_node_answer_without_segments_plays_as_complete_audio():
    class OldNode:
        async def coverage(self, camera, low, high, cursor):
            return {"next_cursor": None, "intervals": [{
                "state": "recorded", "media_ids": ["0193c1f0-0000-7000-8000-000000000001",
                                                    "0193c1f0-0000-7000-8000-000000000002"],
                "start_utc": "2026-11-14T10:00:00Z", "end_utc": "2026-11-14T10:00:12Z"}]}

    found = asyncio.run(Archive(OldNode()).segments("cam01", BASE, BASE + timedelta(seconds=12)))
    assert [item[3] for item in found] == ["complete", "complete"]


def playlist_text(entries: list[Entry]) -> str:
    text = hls_playlist(entries, "/api/v1/media")
    lines = text.splitlines()
    assert lines[0] == "#EXTM3U" and lines[-1] == "#EXT-X-ENDLIST"
    assert "CODECS" not in text and "mp4a" not in text
    return text


def test_an_all_audio_window_keeps_the_playlist_it_had():
    first, second = entry("complete", 0), entry("complete", 6)
    expected = "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:6", "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS",
        "#EXT-X-DISCONTINUITY",
        f'#EXT-X-MAP:URI="/api/v1/media/{first.media_id}",BYTERANGE="100@0"',
        "#EXT-X-PROGRAM-DATE-TIME:2026-11-14T10:00:00.000Z", "#EXTINF:6.000,",
        "#EXT-X-BYTERANGE:400@100", f"/api/v1/media/{first.media_id}",
        "#EXT-X-DISCONTINUITY",
        f'#EXT-X-MAP:URI="/api/v1/media/{second.media_id}",BYTERANGE="100@0"',
        "#EXT-X-PROGRAM-DATE-TIME:2026-11-14T10:00:06.000Z", "#EXTINF:6.000,",
        "#EXT-X-BYTERANGE:400@100", f"/api/v1/media/{second.media_id}",
        "#EXT-X-ENDLIST",
    ]) + "\n"
    assert playlist_text([first, second]) == expected


def test_a_video_only_run_names_the_video_routes_and_no_byte_ranges():
    first, second = entry("none", 0), entry("incomplete", 6)
    text = playlist_text([first, second])
    assert "BYTERANGE" not in text
    assert text.count("#EXT-X-DISCONTINUITY") == 2
    assert f'#EXT-X-MAP:URI="/api/v1/media/{first.media_id}/video/init"' in text
    assert f"/api/v1/media/{second.media_id}/video\n" in text
    assert "#EXT-X-PICKET-NEXT" not in text


def test_the_playlist_plays_only_the_first_run_and_names_the_next_segment():
    complete, silent, after = entry("complete", 0), entry("none", 6), entry("complete", 12)
    text = playlist_text([complete, silent, after])
    assert complete.media_id in text and silent.media_id not in text and after.media_id not in text
    assert "BYTERANGE=" in text and "/video" not in text
    lines = text.splitlines()
    assert lines[-2] == "#EXT-X-PICKET-NEXT:2026-11-14T10:00:06.000Z"
    assert lines[-1] == "#EXT-X-ENDLIST"


def test_next_is_strictly_after_the_first_program_date_time_and_absent_at_the_window_end():
    first, second = entry("incomplete", 0), entry("complete", 6)
    text = playlist_text([first, second])
    pdt = next(line for line in text.splitlines() if line.startswith("#EXT-X-PROGRAM-DATE-TIME:"))
    next_tag = next(line for line in text.splitlines() if line.startswith("#EXT-X-PICKET-NEXT:"))
    assert next_tag.split(":", 1)[1] > pdt.split(":", 1)[1]
    assert "#EXT-X-PICKET-NEXT" not in playlist_text([second])
    assert "#EXT-X-PICKET-NEXT" not in playlist_text([])


def test_an_empty_window_is_a_playlist_with_no_segments():
    text = playlist_text([])
    assert "#EXT-X-DISCONTINUITY" not in text and "#EXT-X-PICKET-NEXT" not in text


# -- the routes, against the stub storage node ------------------------------------------------------

@pytest.fixture
def stub_windows(tmp_path, pki):
    """Four segments, each 6 s long: complete audio at 0 s, no audio track at 10 s, incomplete audio at
    20 s, complete audio again at 30 s."""
    folder = tmp_path / "segments"
    folder.mkdir()
    ids = {"complete": new_media_id(), "silent": new_media_id(), "drops": new_media_id(),
           "again": new_media_id()}
    stored = {
        "complete": build.segment(TWO_FRAGMENTS),
        "silent": build.segment(TWO_FRAGMENTS, audio=False),
        "drops": build.segment(AUDIO_DROPS),
        "again": build.segment(TWO_FRAGMENTS),
    }
    audio = {"complete": True, "silent": None, "drops": False, "again": True}
    files = {}
    for name, data in stored.items():
        path = folder / f"{ids[name]}.mp4"
        path.write_bytes(data)
        files[ids[name]] = path
    seconds = timedelta(seconds=6)

    def interval(at: int, name: str) -> dict:
        start = BASE + timedelta(seconds=at)
        return {"start": start, "end": start + seconds, "state": "recorded", "media_ids": [ids[name]],
                "segments": [{"media_id": ids[name], "start_utc": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                              "duration_ms": 6000, "audio_complete": audio[name]}]}

    intervals = [interval(0, "complete"), interval(10, "silent"), interval(20, "drops"), interval(30, "again")]
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, files, intervals) as stub:
        yield stub, stored, ids


@pytest.fixture
def archive_hub(tmp_path, pki, stub_windows):
    stub, stored, ids = stub_windows
    config = make_config(tmp_path, pki, stub.url)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        # listing every page of the window lets the hub map each media ID to the camera before a media request
        cursor = None
        while True:
            query = "from=2026-11-14T10:00:00Z&to=2026-11-14T10:00:40Z" + (f"&cursor={cursor}" if cursor else "")
            listed = browser.get(f"/api/v1/cameras/cam01/coverage?{query}")
            assert listed.status_code == 200
            cursor = listed.json()["next_cursor"]
            if not cursor:
                break
        yield app, browser, stored, ids


def playlist(browser: Browser, start: int, end: int) -> str:
    first = (BASE + timedelta(seconds=start)).strftime("%Y-%m-%dT%H:%M:%SZ")
    last = (BASE + timedelta(seconds=end)).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = browser.get(f"/api/v1/cameras/cam01/playlist?from={first}&to={last}")
    assert response.status_code == 200, response.text
    return response.text


def test_the_first_run_plays_as_stored_and_points_at_the_next_segment(archive_hub):
    _, browser, _, ids = archive_hub
    text = playlist(browser, 0, 40)
    assert f"/api/v1/media/{ids['complete']}" in text and "BYTERANGE" in text
    assert ids["silent"] not in text and "/video" not in text
    assert text.splitlines()[-2] == "#EXT-X-PICKET-NEXT:2026-11-14T10:00:10.000Z"


def test_each_following_playlist_continues_with_the_next_run(archive_hub):
    _, browser, _, ids = archive_hub
    silent_run = playlist(browser, 10, 40)           # no audio track, then incomplete audio
    assert f"/api/v1/media/{ids['silent']}/video" in silent_run
    assert f"/api/v1/media/{ids['drops']}/video" in silent_run
    assert "BYTERANGE" not in silent_run and ids["again"] not in silent_run
    assert silent_run.splitlines()[-2] == "#EXT-X-PICKET-NEXT:2026-11-14T10:00:30.000Z"
    last_run = playlist(browser, 30, 40)
    assert f"/api/v1/media/{ids['again']}" in last_run and "BYTERANGE" in last_run
    assert "#EXT-X-PICKET-NEXT" not in last_run


def test_a_window_of_one_video_only_segment_has_no_next_tag(archive_hub):
    _, browser, _, ids = archive_hub
    text = playlist(browser, 20, 26)
    assert f"/api/v1/media/{ids['drops']}/video/init" in text
    assert "#EXT-X-PICKET-NEXT" not in text and "mp4a" not in text


def test_the_video_routes_serve_the_init_and_the_rewritten_media(archive_hub):
    _, browser, stored, ids = archive_hub
    init_length = len(build.init_segment())

    init = browser.get(f"/api/v1/media/{ids['drops']}/video/init")
    assert init.status_code == 200 and init.headers["content-type"] == "video/mp4"
    assert init.headers["cache-control"].startswith("private")
    stored_init = Layout(init=init_length, size=len(stored["drops"]), init_bytes=stored["drops"][:init_length],
                         audio_tracks=frozenset({2}))
    assert init.content == video_init(stored_init)
    assert mp4.tracks(init.content) == {1: b"vide"} and b"mp4a" not in init.content

    body = browser.get(f"/api/v1/media/{ids['drops']}/video")
    assert body.status_code == 200 and body.headers["content-type"] == "video/mp4"
    assert body.headers["cache-control"].startswith("private")
    assert body.content == rewrite_all(stored["drops"][init_length:], {2})
    assert video_samples(body.content) == expected_video(AUDIO_DROPS)

    silent = browser.get(f"/api/v1/media/{ids['silent']}/video")
    silent_init = len(build.init_segment(audio=False))
    assert silent.status_code == 200
    assert silent.content == stored["silent"][silent_init:]        # no audio track to drop, nothing changes
    assert video_samples(silent.content) == expected_video(TWO_FRAGMENTS)


def test_the_video_body_ignores_range_and_the_stored_media_keeps_it(archive_hub):
    _, browser, stored, ids = archive_hub
    whole = browser.get(f"/api/v1/media/{ids['drops']}/video")
    ranged = browser.get(f"/api/v1/media/{ids['drops']}/video", headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 200 and ranged.content == whole.content
    original = browser.get(f"/api/v1/media/{ids['complete']}", headers={"Range": "bytes=0-7"})
    assert original.status_code == 206 and original.content == stored["complete"][:8]


def test_the_video_routes_answer_access_and_unknown_media_as_the_media_route_does(archive_hub):
    app, browser, _, ids = archive_hub
    unknown = "11111111-2222-4333-8444-555555555555"
    assert browser.get(f"/api/v1/media/{unknown}/video").status_code == 404
    assert browser.get(f"/api/v1/media/{unknown}/video/init").status_code == 404
    assert browser.get("/api/v1/media/not-a-uuid/video").status_code == 404
    anonymous = Browser(TestClient(app, base_url=ORIGIN))
    assert anonymous.get(f"/api/v1/media/{ids['drops']}/video").status_code == 401
    assert anonymous.get(f"/api/v1/media/{ids['drops']}/video/init").status_code == 401
