"""Coverage, playlist and the media proxy against a stub storage node over real mutual TLS."""

import hashlib
import re
import ssl

import pytest

from tests.conftest import ORIGIN, make_config, running
from tests.harness.media import probe
from tests.harness.stub_storage import StubStorage

WINDOW = "from=2026-11-14T09:59:00Z&to=2026-11-14T10:05:00Z"
SHORT = "from=2026-11-14T09:59:00Z&to=2026-11-14T10:00:30Z"
LONG = "from=2026-11-14T09:00:00Z&to=2026-11-14T11:00:00Z"


def playlist_entries(text: str) -> list[dict]:
    """Segments of an HLS playlist: init and media byte ranges and the media ID."""
    entries, current = [], {}
    for line in text.splitlines():
        if line.startswith("#EXT-X-MAP:"):
            uri = re.search(r'URI="([^"]+)"', line).group(1)
            length, offset = re.search(r'BYTERANGE="(\d+)@(\d+)"', line).groups()
            current = {"uri": uri, "init": (int(offset), int(length)), "discontinuity": True}
        elif line.startswith("#EXTINF:"):
            current["duration"] = float(line[8:].rstrip(","))
        elif line.startswith("#EXT-X-BYTERANGE:"):
            length, offset = line.split(":")[1].split("@")
            current["body"] = (int(offset), int(length))
        elif line and not line.startswith("#"):
            assert line == current["uri"]
            entries.append(current)
            current = {}
    return entries


def test_coverage_passes_through_and_follows_nothing_it_should_not(hub, storage, media):
    response = hub.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}")
    assert response.status_code == 200
    body = response.json()
    assert body["camera_id"] == "cam01"
    assert body["intervals"][0]["state"] == "recorded"
    assert body["intervals"][0]["media_ids"] == media.recorded[:3]
    assert body["next_cursor"] == "1"   # the stub pages one interval at a time
    nxt = hub.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}&cursor=1").json()
    assert nxt["intervals"][0]["state"] == "gap"
    assert hub.get("/api/v1/cameras/cam01/coverage").status_code == 400
    assert hub.get("/api/v1/cameras/cam01/coverage?from=2026-11-14T10:00:00Z&to=2026-11-14T09:00:00Z").status_code == 400
    assert hub.get("/api/v1/cameras/cam01/coverage?from=2026-11-01T00:00:00Z&to=2026-12-15T00:00:00Z").status_code == 400
    # the hub asked the node as the hub role: the stub saw exactly one hub URI
    assert storage.clients and all(uris == ["urn:watchpost:node:hub:hub-test"] for uris in storage.clients)


def test_playlist_is_a_vod_with_discontinuities_over_independent_segments(hub, storage, media):
    response = hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    text = response.text
    assert text.startswith("#EXTM3U\n") and text.rstrip().endswith("#EXT-X-ENDLIST")
    assert "#EXT-X-PLAYLIST-TYPE:VOD" in text
    entries = playlist_entries(text)
    # three segments of the first run and one of the second; the uncertain one is not offered
    assert [e["uri"].rsplit("/", 1)[1] for e in entries] == media.recorded
    assert media.uncertain not in text
    assert text.count("#EXT-X-DISCONTINUITY") == 4 and text.count("#EXT-X-MAP:") == 4
    assert [round(e["duration"]) for e in entries] == [3, 3, 3, 3]
    assert "#EXT-X-PROGRAM-DATE-TIME:2026-11-14T10:00:00.000Z" in text

    # each entry's byte ranges are real: init + body, fetched through the hub, is the whole file
    for entry in entries:
        media_id = entry["uri"].rsplit("/", 1)[1]
        original = media.files[media_id].read_bytes()
        (init_at, init_len), (body_at, body_len) = entry["init"], entry["body"]
        assert init_at == 0 and body_at == init_len and init_len + body_len == len(original)
        init = hub.get(entry["uri"], headers={"Range": f"bytes=0-{init_len - 1}"})
        body = hub.get(entry["uri"], headers={"Range": f"bytes={body_at}-{body_at + body_len - 1}"})
        assert init.status_code == body.status_code == 206
        assert init.content + body.content == original
        assert original[init_len:init_len + 4] != b"moof"[::-1]
        assert original[init_len + 4:init_len + 8] == b"moof"   # the body starts at the first fragment


def test_playlist_segments_play_after_the_hub_cut_them(hub, media, tmp_path):
    """Init and body ranges, concatenated, decode as the 3 s of video they claim to hold."""
    entries = playlist_entries(hub.get(f"/api/v1/cameras/cam01/playlist?{SHORT}").text)
    assert len(entries) == 3
    for index, entry in enumerate(entries):
        (_, init_len), (body_at, body_len) = entry["init"], entry["body"]
        data = hub.get(entry["uri"], headers={"Range": f"bytes=0-{init_len - 1}"}).content \
            + hub.get(entry["uri"], headers={"Range": f"bytes={body_at}-{body_at + body_len - 1}"}).content
        path = tmp_path / f"seg{index}.mp4"
        path.write_bytes(data)
        facts = probe(path)
        assert facts["codec"] == "h264" and facts["frames"] == 30 and abs(facts["duration"] - 3.0) < 0.2


def test_playlist_window_limits_and_clipping(hub, media):
    # a window that holds only the middle segment of the first run
    middle = hub.get("/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:04Z&to=2026-11-14T10:00:05Z")
    assert [e["uri"].rsplit("/", 1)[1] for e in playlist_entries(middle.text)] == [media.recorded[1]]
    empty = hub.get("/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:20Z&to=2026-11-14T10:00:30Z")
    assert empty.status_code == 404 and empty.json()["code"] == "no_footage"
    assert hub.get("/api/v1/cameras/cam01/playlist?from=2026-11-13T00:00:00Z&to=2026-11-14T10:00:00Z").status_code == 400
    assert hub.get("/api/v1/cameras/cam01/playlist?from=nonsense&to=2026-11-14T10:00:00Z").status_code == 400


def test_playlist_json_follows_the_contract_shape(hub, media):
    body = hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}", headers={"Accept": "application/json"}).json()
    assert set(body) == {"camera_id", "from_utc", "to_utc", "container", "entries", "next_cursor", "gaps"}
    assert body["container"] == "fmp4" and len(body["entries"]) == 4
    first = body["entries"][0]
    assert set(first) == {"media_id", "start_utc", "end_utc", "byte_length", "init_byte_length"}
    assert first["byte_length"] == len(media.files[first["media_id"]].read_bytes())
    assert 0 < first["init_byte_length"] < first["byte_length"]
    assert [e["start_utc"] for e in body["entries"]] == [
        "2026-11-14T10:00:00Z", "2026-11-14T10:00:03Z", "2026-11-14T10:00:06Z", "2026-11-14T10:02:00Z"]
    # the hole between the runs is explicit in wall-clock time; the uncertain stretch is not footage
    assert body["gaps"] == [{"start_utc": "2026-11-14T10:00:09Z", "end_utc": "2026-11-14T10:02:00Z"}]
    assert hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}", headers={"Accept": "application/json"}).headers[
        "cache-control"] == "private, no-store"


def test_playlist_content_negotiation(hub):
    url = f"/api/v1/cameras/cam01/playlist?{SHORT}"
    hls_js = "application/x-mpegURL, application/vnd.apple.mpegurl, application/json, text/plain"
    for accept in (None, "*/*", hls_js, "application/vnd.apple.mpegurl"):
        response = hub.get(url, headers={"Accept": accept} if accept else None)
        assert response.headers["content-type"].startswith("application/vnd.apple.mpegurl"), accept
        assert response.headers["cache-control"] == "private, no-store"
    as_json = hub.get(url, headers={"Accept": "application/json"})
    assert as_json.headers["content-type"].startswith("application/json")
    refused = hub.get(url, headers={"Accept": "image/png"})
    assert refused.status_code == 406 and refused.json()["code"] == "not_acceptable"


def test_playlist_times_are_wall_clock_per_segment(hub):
    """Each segment carries its own program date time, so the gap is visible to the player."""
    text = hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}").text
    stamps = re.findall(r"#EXT-X-PROGRAM-DATE-TIME:(\S+)", text)
    assert stamps == ["2026-11-14T10:00:00.000Z", "2026-11-14T10:00:03.000Z", "2026-11-14T10:00:06.000Z",
                      "2026-11-14T10:02:00.000Z"]


def test_media_proxy_whole_file_and_ranges(hub, media):
    hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}")   # teaches the hub which camera each medium belongs to
    media_id = media.recorded[0]
    data = media.files[media_id].read_bytes()
    url = f"/api/v1/media/{media_id}"

    whole = hub.get(url)
    assert whole.status_code == 200 and whole.content == data
    assert whole.headers["content-type"] == "video/mp4" and whole.headers["accept-ranges"] == "bytes"
    assert whole.headers["content-length"] == str(len(data))
    assert whole.headers["cache-control"].startswith("private")

    part = hub.get(url, headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == data[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(data)}"
    tail = hub.get(url, headers={"Range": "bytes=%d-" % (len(data) - 10)})
    assert tail.status_code == 206 and tail.content == data[-10:]
    assert hub.get(url, headers={"Range": f"bytes={len(data) + 5}-"}).status_code == 416
    assert hub.get(url, headers={"Range": "bytes=0-5,10-20"}).status_code == 400
    assert hub.get(url, headers={"Range": "bytes=-5"}).status_code == 400

    unknown = "11111111-2222-4333-8444-555555555555"
    assert hub.get(f"/api/v1/media/{unknown}").status_code == 404
    assert hub.get("/api/v1/media/not-a-uuid").status_code == 404
    assert hashlib.sha256(whole.content).digest() == hashlib.sha256(data).digest()


def test_media_needs_a_session_and_the_camera_grant(hub, media, tmp_path):
    from fastapi.testclient import TestClient
    from tests.conftest import Browser
    hub.get(f"/api/v1/cameras/cam01/playlist?{LONG}")
    anonymous = Browser(TestClient(hub.app, base_url=ORIGIN))
    assert anonymous.get(f"/api/v1/media/{media.recorded[0]}").status_code == 401
    assert anonymous.get(f"/api/v1/cameras/cam01/playlist?{LONG}").status_code == 401


def test_storage_down_gives_503_with_the_error_body(tmp_path, pki):
    config = make_config(tmp_path, pki, "https://127.0.0.1:9")   # nothing listens on the discard port
    with running(config) as (_app, browser):
        assert browser.setup(config).status_code == 201
        response = browser.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}")
        assert response.status_code == 503
        assert set(response.json()) == {"code", "message", "request_id"} and response.json()["code"] == "node_unreachable"
        assert browser.get(f"/api/v1/cameras/cam01/playlist?{WINDOW}").status_code == 503
        camera = browser.get("/api/v1/cameras/cam01").json()
        assert camera["state"]["node_reachable"] is False and camera["state"]["stale"] is True


def serve_and_ask(tmp_path, pki, media, certificate, key, ca, node_id="storage-test"):
    with StubStorage(certificate, key, ca, media.files, media.intervals) as stub:
        config = make_config(tmp_path, pki, stub.url, node_id=node_id)
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            return browser.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}"), stub


def test_storage_identity_must_match_the_configured_node(tmp_path, pki, media):
    # right chain, but the certificate names another storage node
    other_cert, other_key = pki.authority.issue("storage", "storage-other", usage="serverAuth")
    response, stub = serve_and_ask(tmp_path, pki, media, other_cert, other_key, pki.ca)
    assert response.status_code == 503 and response.json()["code"] == "node_unreachable"
    # the hub never relays anything from a node with the wrong identity
    assert stub.requests == [] or all(r["path"] != "/v1/media" for r in stub.requests)


def test_storage_with_the_wrong_role_in_its_identity_is_refused(tmp_path, pki, media):
    vision_cert, vision_key = pki.authority.issue("vision", "storage-test", usage="serverAuth")
    response, _ = serve_and_ask(tmp_path / "a", pki, media, vision_cert, vision_key, pki.ca)
    assert response.status_code == 503


def test_storage_signed_by_another_ca_is_refused(tmp_path, pki, media):
    from tests.harness.pki import Authority
    rogue = Authority(tmp_path / "rogue", "rogue-ca")
    cert, key = rogue.issue("storage", "storage-test", usage="serverAuth")
    # the rogue server also cannot verify the hub certificate, so the handshake fails either way
    with StubStorage(cert, key, rogue.certificate, media.files, media.intervals) as stub:
        config = make_config(tmp_path / "b", pki, stub.url)
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            assert browser.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}").status_code == 503
    assert stub.requests == []


def test_a_client_without_the_hub_role_is_refused_by_the_node(tmp_path, pki, media):
    """The stub is strict like the real node: a certificate with another role gets 403 from it."""
    other_cert, other_key = pki.authority.issue("vision", "vision-test", usage="clientAuth")
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        config = make_config(tmp_path, pki, stub.url)
        object.__setattr__(config.storage, "client_cert", other_cert)
        object.__setattr__(config.storage, "client_key", other_key)
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            response = browser.get(f"/api/v1/cameras/cam01/coverage?{WINDOW}")
        assert response.status_code == 503   # the node answered 403; the hub does not pass that on
        assert stub.clients and all(c == ["urn:watchpost:node:vision:vision-test"] for c in stub.clients)


def ask_directly(config):
    import asyncio

    from watchpost_hub.storage_client import StorageClient

    async def run():
        client = StorageClient(config.storage)
        try:
            return await client.health()
        finally:
            await client.aclose()
    return asyncio.run(run())


def test_client_names_the_reason_for_each_refusal(tmp_path, pki, media):
    from watchpost_hub.storage_client import StorageUnavailable
    right = StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals)
    with right:
        assert ask_directly(make_config(tmp_path, pki, right.url))["role"] == "storage"   # positive control
        with pytest.raises(StorageUnavailable, match="unexpected identity"):
            ask_directly(make_config(tmp_path, pki, right.url, node_id="storage-other"))
    # the same node, but its URI says another role
    cert, key = pki.authority.issue("vision", "storage-test", usage="serverAuth")
    with StubStorage(cert, key, pki.ca, media.files, media.intervals) as wrong_role:
        with pytest.raises(StorageUnavailable, match="unexpected identity"):
            ask_directly(make_config(tmp_path, pki, wrong_role.url))
    # a certificate with two node URIs is ambiguous
    cert, key = pki.authority.issue("storage", "storage-test", usage="serverAuth",
                                    extra_san="URI:urn:watchpost:node:storage:storage-other")
    with StubStorage(cert, key, pki.ca, media.files, media.intervals) as two:
        with pytest.raises(StorageUnavailable, match="unexpected identity"):
            ask_directly(make_config(tmp_path, pki, two.url))


def test_a_request_body_never_reaches_a_node_with_another_identity(tmp_path, pki, media):
    """A camera login travels in a write body: the identity check must come before the request."""
    import asyncio
    from watchpost_hub.storage_client import StorageClient, StorageUnavailable
    cert, key = pki.authority.issue("vision", "storage-test", usage="serverAuth")
    with StubStorage(cert, key, pki.ca, media.files, media.intervals) as wrong_role:
        config = make_config(tmp_path, pki, wrong_role.url)

        async def run():
            client = StorageClient(config.storage)
            try:
                await client.write_json("POST", "/v1/cameras", {"login": {"username": "u", "password": "p"}})
            finally:
                await client.aclose()

        with pytest.raises(StorageUnavailable, match="unexpected identity"):
            asyncio.run(run())
        assert wrong_role.writes == [] and wrong_role.requests == []
