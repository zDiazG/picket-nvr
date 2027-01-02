# Vision node

## Contents

- [Status](#status)
- [Code layout](#code-layout)
- [Run](#run)
- [Test](#test)
- [License](#license)

The Picket NVR vision node, in Python. It reads each camera's configured profile once and
hands footage to the storage node. It can detect motion. Object detection, snapshots and PTZ
are not built yet.

Part of Picket NVR; see the repository root for the other components and `docs/` for the
architecture.

## Status

Built and tested:

- **Capture.** A loopback restreamer (go2rtc by default) holds the camera credentials and
  serves each camera's configured profile. Capture reads only that loopback stream and cuts it
  into keyframe-aligned fragmented MP4 segments.
- **Upload.** Closed segments wait in a bounded on-disk spool until storage returns a
  receipt that matches the checksum and size. Segments go to `PUT /v1/segments/{id}` and
  kept clips to `PUT /v1/clips/{id}`. The client uses mutual TLS and requires the storage
  certificate's URI name to be `urn:picket:node:storage:<node_id>`.
- **Activity reporting.** Activity windows (motion, object, event) wait in an outbox beside
  the spool and go to `POST /v1/activity`. Motion windows come from motion
  detection, when a camera enables it. Object and event windows are not created yet.
- **Motion detection.** Off by default; `[camera.motion]` with `enabled = true` turns it on. Each closed
  segment is reduced to 40x22 gray blocks, 5 pictures a second, and compared with a slow average.
  - A window is known after its segment closes, up to a minute late with 60-second segments.
  - `sensitivity` (1 to 100, default 50) sets how much a block must change. `min_area` (default 0.005) is
    the smallest part of the picture that counts. `masks` are polygons where motion is ignored.
  - A change of light over the whole picture is not motion, and neither is a camera move. Insects, rain and
    headlights can be reported as motion.
  - It costs about 1% of one core per 640x360 camera, measured on an i5-9500 with software decoding.
  - It runs beside the recorder. When it falls behind, segments are skipped; `status.json` counts them
    under the camera's `motion`.
  - Windows wait in the outbox for 7 days by default (`[outbox]` `max_age_seconds`). Raise it when the spool
    keeps footage longer. The recording mode does not use the windows yet: every segment is kept.
  - `python3 -m picket_vision.motion --sensitivity 50 FILE...` prints the windows of recorded files.
- **Storage outage recording.** A camera marked `fallback_only = true` remains idle while storage
  answers. Its `profile` defaults to `sub`; other cameras default to `main`. After
  `spool.fallback_after_seconds` of failed health checks, the vision node captures the selected
  profile and writes bounded segments to the existing spool. For `sub`, the restreamer joins
  sub-profile video with mono 48 kHz AAC from main when available. It also exposes the raw main
  profile as `<camera-id>_main_raw` for Hub HD fallback live playback. If sound is absent or stops,
  capture keeps the picture, and health reports `audio_state` as `waiting`, `with_audio`,
  `video_only` or `retrying`; it retries after five minutes, then less often, up to once an hour.
  The measured sub stream is about 1 GB/day; `profile = "main"` selects the higher-quality stream
  at about 12 GB/day.
  Deployed units use 60-second segments to keep a 30-day outage spool near 43,200 items; direct
  CLI runs default to 10 seconds and can override `--segment-seconds`.
  When storage
  returns, it keeps capture open for one segment, then stops it; spool uploads can finish later.
  The per-camera `fallback_sessions` setting accepts 0 or 1 and defaults to 1; it enables or
  disables the one additional fallback capture. A sub fallback opens the sub picture and main
  sound profiles; the main source is shared with HD fallback live playback.
  Vision keeps `sub` in spool metadata but sends the legacy `secondary` spelling on sub-profile
  segment uploads, so an older Storage node does not permanently reject and quarantine the item. New
  Storage releases write `sub` in the sidecar. Main and sub items in the same spool drain in time
  order.
- **A camera that gives no answer.** Before each capture start the node sends the camera one RTSP
  `OPTIONS` request and closes the connection. While there is no answer it opens no stream, asks
  again after 5 seconds and then less often, up to once a minute, and raises `camera-silent`. The
  journal gets one line when the camera goes silent and one when it answers again. Without this
  check the restreamer kept more than 20 unanswered connections open on one camera.
- **Health endpoint.** `GET /v1/health` serves the latest `status.json` snapshot over mutual TLS.
  It accepts a client identity with the `hub` role and exposes fallback state, retry delay,
  spool usage, and open alert count.
- **Local mode fallback.** When storage stays unreachable until the spool is 90 percent
  full by bytes or by age, the node raises `local-mode-fallback` until storage answers.
  Detection is not built, so the fallback keeps every segment in the spool in every mode,
  as mode `all` does; the spool still drops its oldest footage when it is full. Activity-based
  keep or drop decisions come with detection.
- **Missing spool files.** A spooled file that is no longer on disk is logged as a warning
  with its item id and camera, counted as `recording.spool.missing` in `status.json`, and
  dropped from the spool. The upload continues with the next item. The node does not treat
  it as a storage link failure.
- **Spool and cache limits.** Refused items go to a bounded `rejected/` directory. A
  transient `unknown_camera` answer is retried. Low disk space deletes cache footage first,
  at most one hour per tick. The spool is touched only when the cache is empty and the
  space shortage has lasted the grace period. The spool and cache directories may not nest.
- **Status and alerts.** Each tick writes `status.json` to the state directory. Alerts go to
  ntfy over HTTPS and, with `--desktop-alerts`, to the desktop through `notify-send`.

Planned, not built:

- Object detection and snapshots. The detection input is tiled and
  motion-gated. The configuration reads `[detection]` and
  `[snapshots]` sections, but the service uses only the detection frame size and frame rate.
  `detection.enabled = true` passes validation and changes nothing: the node runs without
  detection and `status.json` reports detection as `off`.
- PTZ. Storage handles PTZ until a vision node is enrolled for the camera.
- Enrichment modules, such as plate or face recognition. No code
  exists.
- Event delivery to the hub. The `[hub]` section is parsed, but no code calls the hub.

## Code layout

The code is in `src/picket_vision/`:

- `config.py`: loads and validates the TOML configuration.
- `restreamer.py`: starts the loopback restreamer and builds its configuration from the
  camera credentials.
- `capture.py`: one capture per camera, which cuts segments.
- `recording.py`: segment cache, spool, activity outbox, mode decisions, local mode fallback
  and headroom.
- `motion.py`: motion detection on closed segments, and its command for trying settings.
- `uploader.py`: the HTTPS client for storage (segments, clips, activity).
- `media.py`: probes finished media with `ffprobe` and computes digests.
- `service.py`: start-up order, supervision, the maintenance tick, `status.json` and the
  command-line entry point.
- `health_server.py`: read-only mutual-TLS health endpoint for the hub.
- `alerts.py`: alert state and the desktop and ntfy channels.
- `backup.py`: `create`, `verify` and `restore` of the configuration and the small state
  (`alerts.json`, the layout marker); the spool and cache are left out. The deploy tool runs it
  through the root helper.
- `ids.py`, `timeutil.py`: UUID and UTC helpers.

## Run

Requires Python 3.11 or later (`tomllib`), `ffmpeg` and `ffprobe` on `PATH`, and the
restreamer binary unless `--restreamer-binary none` is given. This component has no package
metadata yet, so run from this directory with `PYTHONPATH=src`:

```sh
PYTHONPATH=src python3 -m picket_vision.service --config /etc/picket/vision.toml \
    --state-dir /var/lib/picket/vision --credentials-dir "$CREDENTIALS_DIRECTORY"
```

The configuration must set `storage.node_id`, the node ID in the storage certificate. The
service refuses to start without it. The node's certificate is `listen.tls_certificate`, and
its key is the credential named by `listen.tls_key_credential`. The same certificate is the
client certificate for storage. `listen.client_ca` is the trust anchor.

Options: `--restreamer-binary` (default `go2rtc`; `none` runs without one),
`--segment-seconds` (default 10), `--hwaccel vaapi --vaapi-device /dev/dri/renderD128`
(off by default; not measured), `--desktop-alerts`. `--help` lists the rest.

Fallback-only example, using the sub profile by default:

```toml
[[camera]]
id = "cam01"
name = "Front door"
onvif = "192.0.2.21:5000"
restreamer_source = "cam01-fallback"
credential = "camera-cam01"
fallback_only = true
```

Set `profile = "main"` in this table when the larger, higher-quality stream is needed.

## Test

```sh
PICKET_REQUIRE_FFMPEG=1 PICKET_REQUIRE_OPENSSL=1 \
    python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

The tests need `ffmpeg`, `ffprobe` and `openssl`. With the `PICKET_REQUIRE_*` variables
set to `1`, a missing tool fails the test. Without them, the test is skipped.

Two tests read other parts of the repository: one issues real certificates with the deploy
tool's `pki` module (`deploy/`), and one compares the copied fixtures under
`tests/fixtures/contracts/` with `contracts/`. `ci/check` runs the suite; `tools/check` at
the repository root runs it with the other components.

## License

AGPL-3.0-or-later. See [LICENSE](../../LICENSE).
