# Integration test: storage node and hub

## Contents

- [Run](#run)
- [What it covers](#what-it-covers)
- [What it does not cover](#what-it-does-not-cover)
- [Notes](#notes)

Runs the storage node and the hub together, with one synthetic camera, and plays the
camera's live stream and its archive through the hub.

## Run

```sh
tests/integration/ci/check
```

The check needs `ffmpeg`, `ffprobe` and `openssl`. It creates `tests/integration/.venv` from
the hub's locked runtime dependencies and runs the suite. The run takes about ten seconds once
the virtualenv exists.

Set `PICKET_INTEGRATION_WORKDIR=<dir>` to keep the run's files (the hub log, the certificates,
the recorded segments and the FFmpeg inputs) after it ends. Without it, they are removed.

## What it covers

1. The hub lists the camera and the node records it with one recorder.
2. The hub's live view returns a fragmented MP4 that FFmpeg decodes as H.264 video.
3. Archive segments that the hub relays have the byte length the playlist declares, decode as
   H.264 and last longer than one second.
4. A byte range of a segment answers `206` with the requested length.
5. The HLS archive playlist lists the same segments as the JSON playlist, ends with
   `#EXT-X-ENDLIST`. The test downloads each listed segment and points a copy of the playlist
   at those local files; FFmpeg plays the copy. The hub's own URLs need an FFmpeg option that
   differs between releases, so they are not handed to FFmpeg directly.
6. The archive answers `401` without a session.

The hub reaches the node over mutual TLS. The node's server certificate carries the URI
`urn:picket:node:storage:storage-01`, and the hub checks it. The certificates come from a
throwaway CA made for each run.

## What it does not cover

- A real camera. The camera is a file that FFmpeg plays in real time, looped. ONVIF, PTZ and
  the camera login are not exercised; the node logs that ONVIF is unavailable and carries on.
- Sound. The source has an audio track, but the test does not assert it.
- Browser playback. Media Source Extensions and hls.js are not run.
- The storage node as a service. It runs in the test process with the same `Service` class the
  command line starts. Its filesystem UUID is supplied by the test.
- The live relay's real source. The restreamer is the storage suite's test double. It serves a
  file as the camera's main stream, then keeps the connection open and sends filler bytes that
  are not MP4. The live path therefore never sees an end of stream, but the test reads only the
  first fragments of it.
- Emergency access, notifications and retention.

## Notes

The restreamer's control socket lives under the node's state directory. Its path must fit the
100-byte Unix socket limit. The test uses a short state directory for this reason. With a longer
path the node prints `restreamer control socket disabled` at start and runs without the socket, and
live view fails.
