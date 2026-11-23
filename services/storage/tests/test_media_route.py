"""``GET /v1/media/{id}`` over real TLS with real files and real Range requests, and the HLS
finding: each recorded segment is an independent fragmented MP4."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import NodeFixture  # noqa: E402
from harness.synthetic import make_fragmented_mp4, require_ffmpeg  # noqa: E402
from watchpost_storage import media, media_route  # noqa: E402
from watchpost_storage.ids import uuid7  # noqa: E402

START = "2026-11-13T12:00:00.000Z"


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.node = NodeFixture(self, extra_routes=media_route.register_media_routes)
        self.index = self.node.service.index

    def publish(self, data: bytes | None = None, *, source: Path | None = None, kind: str = "continuous",
                integrity: str = "verified", file_id: str | None = None) -> dict:
        """Put a real file under the media root and its row into the index. `file_id` names the
        file differently from the row, as a clip's file is named after the producer's clip ID."""
        segment_id = uuid7()
        folder = "continuous" if kind == "continuous" else "clips"
        relative = f"{folder}/cam01/2026/11/13/{file_id or segment_id}.mp4"
        path = self.node.media / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.read_bytes() if source is not None else data)
        digest, size = media.sha256_and_size(path)
        item = {"segment_id": segment_id, "camera_id": "cam01", "kind": kind, "relative_path": relative,
                "start_utc": START, "end_utc": "2026-11-13T12:00:05.000Z", "duration_ms": 5000,
                "byte_length": size, "sha256": digest, "source": {"node_id": "storage-node"}}
        self.index.add_sidecar(item)
        if integrity != "verified":
            with self.index.lock, self.index.db:
                self.index.db.execute("UPDATE segments SET integrity=? WHERE segment_id=?", (integrity, segment_id))
        item["path"] = path
        return item

    def get(self, item: dict | str, client: str = "hub", **headers):
        media_id = item if isinstance(item, str) else item["segment_id"]
        return self.node.api.call_raw("GET", f"/v1/media/{media_id}", client, headers=headers)


class ReadMedia(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.data = os.urandom(3 * 1024 * 1024 + 123)
        self.item = self.publish(self.data)

    def test_whole_file_has_etag_from_the_sidecar_and_range_support(self) -> None:
        status, headers, body = self.get(self.item)
        self.assertEqual(status, 200)
        self.assertEqual(body, self.data)
        self.assertEqual(headers["content-type"], "video/mp4")
        self.assertEqual(headers["accept-ranges"], "bytes")
        self.assertEqual(headers["content-length"], str(len(self.data)))
        self.assertEqual(headers["etag"], f'"{hashlib.sha256(self.data).hexdigest()}"')
        self.assertEqual(headers["etag"], f'"{self.item["sha256"]}"')

    def test_closed_open_and_suffix_ranges(self) -> None:
        cases = {
            "bytes=0-99": (0, 99),
            "bytes=1000-2999": (1000, 2999),
            f"bytes={len(self.data) - 10}-": (len(self.data) - 10, len(self.data) - 1),
            "bytes=-500": (len(self.data) - 500, len(self.data) - 1),
            f"bytes=5-{len(self.data) + 10**6}": (5, len(self.data) - 1),
            f"bytes=-{len(self.data) * 2}": (0, len(self.data) - 1),
        }
        for header, (first, last) in cases.items():
            with self.subTest(header):
                status, headers, body = self.get(self.item, Range=header)
                self.assertEqual(status, 206)
                self.assertEqual(body, self.data[first:last + 1])
                self.assertEqual(headers["content-range"], f"bytes {first}-{last}/{len(self.data)}")
                self.assertEqual(headers["content-length"], str(last - first + 1))
                self.assertEqual(headers["etag"], f'"{self.item["sha256"]}"')

    def test_ranges_past_the_end_are_416_with_the_length(self) -> None:
        for header in (f"bytes={len(self.data)}-", f"bytes={len(self.data) + 5}-{len(self.data) + 9}",
                       "bytes=-0", "bytes=9-3"):
            with self.subTest(header):
                status, headers, body = self.get(self.item, Range=header)
                self.assertEqual(status, 416)
                self.assertEqual(headers["content-range"], f"bytes */{len(self.data)}")
                self.assertIn(b"range_not_satisfiable", body)

    def test_unsupported_range_forms_are_answered_with_the_whole_file(self) -> None:
        for header in ("bytes=0-1,5-6", "items=0-5", "bytes=abc"):
            with self.subTest(header):
                status, _h, body = self.get(self.item, Range=header)
                self.assertEqual((status, body), (200, self.data))

    def test_if_none_match_returns_304_without_a_body(self) -> None:
        etag = f'"{self.item["sha256"]}"'
        for header in (etag, f"W/{etag}", f'"other", {etag}', "*"):
            with self.subTest(header):
                status, headers, body = self.get(self.item, **{"If-None-Match": header})
                self.assertEqual((status, body), (304, b""))
                self.assertEqual(headers["etag"], etag)
        self.assertEqual(self.get(self.item, **{"If-None-Match": '"nope"'})[0], 200)

    def test_the_file_streams_in_chunks_and_the_body_is_never_read_whole(self) -> None:
        original = media_route.CHUNK_BYTES
        media_route.CHUNK_BYTES = 64 * 1024
        self.addCleanup(setattr, media_route, "CHUNK_BYTES", original)
        sizes: list[int] = []
        real_stream = media_route._stream

        def watching(stream, first, last):
            class Spy:
                def seek(self, position): stream.seek(position)
                def read(self, size):
                    sizes.append(size)
                    return stream.read(size)
            return real_stream(Spy(), first, last)

        media_route._stream = watching
        self.addCleanup(setattr, media_route, "_stream", real_stream)
        status, _h, body = self.get(self.item)
        self.assertEqual((status, body), (200, self.data))
        self.assertGreater(len(sizes), 40)
        self.assertLessEqual(max(sizes), 64 * 1024)

    def test_a_clip_is_served_like_a_segment(self) -> None:
        clip = self.publish(b"clip bytes" * 100, kind="clip")
        status, _h, body = self.get(clip, Range="bytes=0-9")
        self.assertEqual((status, body), (206, b"clip bytes"))


    def test_a_clip_is_found_by_the_id_in_its_file_name_which_is_the_id_the_listing_gives(self) -> None:
        clip_id = uuid7()
        clip = self.publish(b"named by clip id" * 50, kind="clip", file_id=clip_id)
        self.assertNotEqual(clip["segment_id"], clip_id)
        status, _h, body = self.get(clip_id, Range="bytes=0-15")
        self.assertEqual((status, body), (206, b"named by clip id"))
        self.assertEqual(self.get(clip["segment_id"], Range="bytes=0-3")[0], 206, "the row's own ID still works")

    def test_a_segment_is_not_found_by_a_file_name_that_is_not_its_id(self) -> None:
        other = uuid7()
        self.publish(b"x" * 100, kind="continuous", file_id=other)
        self.assertEqual(self.get(other)[0], 404)

    def test_an_unlisted_id_is_still_404_for_clips(self) -> None:
        self.publish(b"x" * 100, kind="clip", file_id=uuid7())
        self.assertEqual(self.get(uuid7())[0], 404)


class Refusals(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.item = self.publish(b"x" * 5000)

    def test_only_the_hub_may_read_media(self) -> None:
        status, _h, body = self.get(self.item, client="vision")
        self.assertEqual(status, 403)
        self.assertIn(b"forbidden", body)
        self.assertNotIn(b"xxxx", body)

    def test_no_certificate_or_a_foreign_ca_is_refused_before_the_handler(self) -> None:
        self.assertEqual(self.node.api.call_raw("GET", f"/v1/media/{self.item['segment_id']}", None)[0], 401)
        with self.assertRaises(OSError):
            self.get(self.item, client="other_ca_vision")

    def test_unknown_and_malformed_ids_are_404(self) -> None:
        for media_id in (uuid7(), "not-a-uuid", "..%2f..%2fstorage.toml", "%2e%2e"):
            with self.subTest(media_id):
                self.assertEqual(self.get(media_id)[0], 404)

    def test_an_item_removed_by_retention_is_404_and_the_file_is_not_served(self) -> None:
        self.assertEqual(self.get(self.item)[0], 200)
        self.index.forget(self.item["segment_id"])
        self.item["path"].unlink()
        self.assertEqual(self.get(self.item)[0], 404)

    def test_a_row_whose_file_vanished_or_changed_size_is_404(self) -> None:
        gone = self.publish(b"y" * 100)
        gone["path"].unlink()
        self.assertEqual(self.get(gone)[0], 404)
        short = self.publish(b"z" * 100)
        short["path"].write_bytes(b"z" * 50)
        self.assertEqual(self.get(short)[0], 404)

    def test_an_item_that_is_not_verified_is_not_served(self) -> None:
        for state in ("corrupt", "missing"):
            with self.subTest(state):
                self.assertEqual(self.get(self.publish(b"q" * 100, integrity=state))[0], 404)

    def test_a_path_that_leaves_the_root_is_never_followed(self) -> None:
        outside = self.node.base / "secret.txt"
        outside.write_bytes(b"secret")
        with self.index.lock, self.index.db:
            self.index.db.execute("UPDATE segments SET relative_path=? WHERE segment_id=?",
                                  ("../secret.txt", self.item["segment_id"]))
        self.assertEqual(self.get(self.item)[0], 404)

    def test_a_file_deleted_while_it_is_sent_is_still_complete(self) -> None:
        big = self.publish(os.urandom(2 * 1024 * 1024))
        original = media_route.CHUNK_BYTES
        media_route.CHUNK_BYTES = 32 * 1024
        self.addCleanup(setattr, media_route, "CHUNK_BYTES", original)
        data = big["path"].read_bytes()
        real = media_route._stream

        def unlinking(stream, first, last):
            big["path"].unlink(missing_ok=True)   # retention removes the name after the open
            return real(stream, first, last)

        media_route._stream = unlinking
        self.addCleanup(setattr, media_route, "_stream", real)
        status, _h, body = self.get(big)
        self.assertEqual((status, body), (200, data))


class HlsCompatibility(Fixture):
    """The recorder writes one fragmented MP4 per segment, each with its own initialization part
    and timestamps from zero. A playlist that lists them needs a map and a discontinuity per
    segment; the hub reads the init length from the segment's sidecar."""

    def playlist(self, items: list[dict], *, discontinuity: bool = True) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:3", "#EXT-X-PLAYLIST-TYPE:VOD"]
        for item in items:
            path: Path = item["path"]
            init = media.init_length(path)
            size = path.stat().st_size
            if discontinuity:
                lines.append("#EXT-X-DISCONTINUITY")
            lines += [f'#EXT-X-MAP:URI="{path}",BYTERANGE="{init}@0"', "#EXTINF:3.000,",
                      f"#EXT-X-BYTERANGE:{size - init}@{init}", str(path)]
        return "\n".join(lines + ["#EXT-X-ENDLIST", ""])

    def test_segments_are_independent_fragmented_mp4_that_ffmpeg_plays_through_a_playlist(self) -> None:
        require_ffmpeg(self)
        items = []
        for number in range(3):
            source = make_fragmented_mp4(self.node.base / f"src{number}.mp4", seconds=3.0, fps=10)
            items.append(self.publish(source=source))
        for item in items:
            init = media.init_length(item["path"])
            head = item["path"].read_bytes()[:init]
            self.assertIn(b"ftyp", head)
            self.assertIn(b"moov", head)   # every segment carries its own initialization part
        playlist = self.node.base / "archive.m3u8"
        playlist.write_text(self.playlist(items))
        done = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-protocol_whitelist", "file,crypto",
             "-allowed_extensions", "ALL", "-i", str(playlist), "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        counted = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file,crypto", "-allowed_extensions", "ALL",
             "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0",
             str(playlist)], capture_output=True, text=True, timeout=120).stdout.split()[0]
        # Observed with FFmpeg's own HLS demuxer: it reaches the end, but it drops the first
        # keyframe interval (1 s here) of every segment after the first, because it keeps one
        # MP4 demuxer across segments. A browser player resets per discontinuity instead.
        self.assertGreaterEqual(int(counted), 3 * 30 - 2 * 10)


if __name__ == "__main__":
    unittest.main()
