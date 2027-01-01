# Storage node

## Contents

- [Status](#status)
- [Requirements](#requirements)
- [Configuration](#configuration)
- [Running the service](#running-the-service)
- [Setting up a node](#setting-up-a-node)
- [Recording](#recording)
- [Media layout and index](#media-layout-and-index)
- [Retention and recovery](#retention-and-recovery)
- [Alerts](#alerts)
- [Restreamer](#restreamer)
- [Live relay](#live-relay)
- [Manual capture](#manual-capture)
- [Camera commands](#camera-commands)
- [Camera management API](#camera-management-api)
- [PTZ for the hub](#ptz-for-the-hub)
- [Node API](#node-api)
- [Media route](#media-route)
- [HLS playback check](#hls-playback-check)
- [Emergency access](#emergency-access)
- [Backup and restore](#backup-and-restore)
- [Tests](#tests)
- [License](#license)

The Picket NVR storage node, in Python. It records each camera around the clock
from the profile its configuration names (normally the sub stream), applies
retention, accepts clips and fallback segments from the vision node and verifies them.
It also runs manual capture sessions, relays live video and PTZ commands to the hub,
and serves break-glass access with cached Hub identities while the Hub is down.

Part of Picket NVR. See [docs/architecture.md](../../docs/architecture.md) and
[docs/operations.md](../../docs/operations.md).

## Status

Implemented and tested: the recorder, index, retention and alerts, camera commands,
the node API, the live relay, break-glass access, backup and restore. Manual capture
and PTZ for the hub follow contract version 0.9.0, which is not released yet.

The deploy tool installs, upgrades and rolls back this service. The Hub identity cache
needs the shared systemd credential `hub-identity-hmac` on both sides.

## Requirements

- Python 3.11 or newer. The floor is `tomllib` (3.11); a scan of the source found nothing newer, and
  a test checks that every file parses as 3.11 syntax. The test suite itself runs on Python 3.14 only.
- FFmpeg and ffprobe, for recording, probing and the media tests. FFmpeg 9.0.2 was used.
- go2rtc as the restreamer. The default executable name is `go2rtc`. Behavior of its
  control API was checked against go2rtc 1.9.15. The test suite does not run go2rtc.
- `findmnt` from util-linux, for the media filesystem check.
- `notify-send`, only when desktop alerts are on.
- openssl, for the TLS tests.

## Configuration

The service reads the main TOML file, by default `/etc/picket/storage.toml`. It
then reads every `*.toml` in `/etc/picket/storage.toml.d/` and in
`<state-dir>/config.d/`, in name order. A later file overrides an earlier key. Tables
merge key by key. The `camera` list merges by camera `id`. Other lists are replaced
whole. For the same file name, the copy in the state directory applies last.

The file must set `schema = 1`, `instance_id` (a lowercase UUID), and the tables
`media`, `retention` and `listen`. The tables `restream`, `notify` and `camera` (an
array of tables) are optional. The keys:

- `media`: `root` (absolute path), `filesystem_uuid`, `reserve_bytes`,
  `segment_seconds` (10 to 3600), and optionally `quarantine_max_bytes`.
- `retention.continuous`: `max_age_days`, `max_bytes_per_camera`.
- `retention.clips`: `max_age_days`, `max_bytes`.
- `listen`: `address`, `port`, `tls_certificate`, `client_ca` (absolute paths),
  `tls_key_credential` (a credential name), and optionally `public_origin`, an https
  origin.
- `restream`: `port` (default 8554), `live_relays` (default 12, 0 to 32; 0 switches the
  live relay off).
- `camera` (an array): `id`, `name`, `vendor`, `onvif` (`host:port`), `profile` (`main`
  or `sub`; `primary` and `secondary` are accepted aliases), `credential` (a credential
  file name), and optionally `main_path` and `sub_path`, RTSP paths that start with `/`, and
  `ptz_profile` (`standard`, the default, or `timed-step-ptz`; see
  [PTZ for the hub](#ptz-for-the-hub)). `vendor` is a free-form label and changes no behavior.
- `notify.ntfy`: `server` (https), `topic`, `token_credential`.

The configuration names credential files and never holds their contents. A credential
file holds one line, `user:password`. The service looks for it first in
`<state-dir>/credentials/`, where the API writes logins, and then in the directory
named by `--credentials-dir` or by `$CREDENTIALS_DIRECTORY`.

## Running the service

```
python3 -m picket_storage.service --config /etc/picket/storage.toml
```

Options:

- `--state-dir` (default `/var/lib/picket/storage`).
- `--restreamer-binary` (default `go2rtc`). The value `none` runs without a restreamer,
  for tests and direct sources.
- `--restream-port` overrides `restream.port`.
- `--desktop-alerts` turns on desktop alerts.

The process runs with umask 027. Media, sidecars, databases and the status file are
not readable by other users. The `picket-read` group keeps read access.

Start-up runs in this order, and each step refuses to continue on failure. The media
root must carry this instance's marker and sit on the configured filesystem. The state
format is written on the first start. Tombstones from interrupted removals are finished.
The index is rebuilt from the sidecars. The restreamer starts, then one recorder per
camera, then the scrub and the HTTPS API. A maintenance tick runs every 60 seconds.
The service stops on SIGTERM or SIGINT, after it has published the open segments.
A refused start exits with status 78.

The service writes its log to standard error at INFO level. The level has no setting. PTZ
command lines are INFO. The emergency timer-stop line is DEBUG and does not appear by default.
The PTZ lines are described in the [operator guide](../../docs/operator-guide.md#ptz).

The HTTPS API starts only when the certificate, the client CA and the key credential
exist. Otherwise recording continues and the reason is printed. If the listener cannot
bind `listen.address` and `listen.port` at start, for example because a tailnet address is
not assigned yet, the node prints `api disabled` with the error and retries the bind on
every tick (60 seconds by default). Recording continues in the meantime.

## Setting up a node

- `python3 -m picket_storage.root init --root PATH --instance-id UUID [--release R]`
  writes the media marker `.picket-media.toml` (mode 0640, written atomically) into
  an empty directory. It refuses a directory that has any entry or a marker. The
  service never creates a marker. `root show --root PATH` prints it.
- `<state-dir>/FORMAT` records the state format, currently 1. The service writes it at
  the first start. It refuses a FORMAT that is newer than the code understands, or one
  that belongs to another instance.
- `src/picket_storage/LAYOUT` holds the media layout version, currently 1. It has to
  ship with the code. The component has no packaging metadata; the deploy tool copies
  the release tree, `LAYOUT` included, and reads it before an upgrade.
- `python3 -m picket_storage.migrate --config PATH --state-dir DIR` runs between
  installing a release and starting it. It changes nothing for format 1, or for a
  state directory the service has not started in yet. It exits with status 2 for a
  FORMAT that is newer, belongs to another instance or cannot be read. It exits with
  status 78 when the configuration is refused.

## Recording

- One FFmpeg child per camera reads a loopback restreamer stream. Camera credentials
  never reach the recorder or its arguments.
- Video is copied. Audio is encoded to AAC at 48 kb/s. A camera without sound records
  video only.
- FFmpeg writes fragmented MP4 segments of `media.segment_seconds` into a private
  staging directory and lists each closed segment in a CSV file. A segment is published
  only after it is listed.
- Sound for a sub-profile recording comes from the `<id>_main` restream as a second
  input. Some cameras send no sound on the sub stream. Both inputs are timed by arrival,
  so picture and sound keep their order. A short ffprobe (20 seconds at most) decides
  whether the main stream has sound. A run with sound restarts after two segments
  without sound. A run without sound asks again every 300 seconds. A failed probe means
  no sound for that run. The picture is never held back for sound.
- A published segment whose audio track holds no sample (the track is declared, but the
  audio input stalled) logs a warning with the camera and the segment, and the camera's
  child is restarted so the audio input reconnects. Restarts in a row for this are limited
  to three; a segment with sound resets the count. The check counts packets with ffprobe
  after each publication.
- A child is restarted when no new bytes arrive for two segment lengths plus 30
  seconds. The picture has its own clock: when the picture of the segment being written
  does not advance for 90 seconds, the child is restarted even if sound keeps the file
  growing. Two such restarts in a row with sound run the next child without sound. The
  RTSP socket timeout is 15 seconds. A child that exits is restarted after
  a wait that starts at 1 second and doubles up to 30 seconds. A child that ran for 60
  seconds or more resets the wait to 1 second.
- Before each child starts, the service asks the camera itself: one RTSP `OPTIONS` on port
  554, without a login, closed after at most 6 seconds. Any RTSP answer counts. While the
  camera gives none, no stream is requested and the service asks again after 5 seconds,
  doubling up to 60. `last_error` says `camera gave no answer`. This keeps the restreamer
  from piling up connections on a camera whose RTSP service hangs. The change to the
  joined stream with sound does not ask, and neither does a service without a restreamer.
- Stopping sends SIGINT, so FFmpeg closes the open segment. SIGKILL follows after 30
  seconds. Each child runs in its own process group, and the group is reaped on every
  exit path.
- A recorder that raises is restarted with a backoff from 1 to 30 seconds. A recorder that ran
  60 seconds or more before it raised starts the backoff over at 1 second. After a
  failed run, the staging leftovers that play are published.
- Each camera's counts, restarts and last error appear in `status.json`.

Publication follows this order. The staged file is probed and hashed. It is flushed
and moved to its final place. The sidecar `<id>.json` is written to a temporary file,
flushed and renamed into place. The sidecar is the commit record. A segment counts
only when its sidecar exists and matches its media.

## Media layout and index

```
<media-root>/continuous/<camera>/YYYY/MM/DD/<segment-id>.mp4
<media-root>/clips/<camera>/YYYY/MM/DD/<clip-id>.mp4
```

Each file has its sidecar `.json` beside it. The window of a continuous segment is its
picture: it starts where the file starts (the sound's length counted back from the close)
and lasts as long as the video track. Sound that runs past the picture stays in the file
but outside the window. The day folders come from the start time of the item. Staging is in `<media-root>/.staging/<camera>/`. Items that fail
verification move to `<media-root>/.quarantine/` with a `.reason.txt` file. Nothing is
deleted there. The quarantine is bounded by `media.quarantine_max_bytes`, 1 GiB by
default.

Sidecars written before the window followed the picture can carry a window longer than
their picture. `python3 -m picket_storage.windows --root DIR check` lists them and writes
nothing. `python3 -m picket_storage.windows --root DIR apply --yes` sets `end_utc` and
`duration_ms` to the picture length and changes nothing else. Restart the service afterwards
so the index is rebuilt from the corrected sidecars.

The index is `<state-dir>/index.sqlite3`. The service rebuilds it from the sidecars at
each start. It trusts the sidecar and the file size at that point. It answers the
coverage and gap queries and records the integrity state.

After a start, a background scrub checks the SHA-256 of every file at 32 MiB/s, about
3.5 hours for 400 GiB. It marks each file `verified`, `missing` or `corrupt`. The
progress is in `status.json`.

## Retention and recovery

Every 60 seconds the service applies retention in this order. Continuous footage
expires by age, then by bytes per camera. Then, while free space is under the reserve,
the oldest continuous segment on any camera is removed. Clips follow their own limits.
Clips older than `retention.clips.max_age_days` are removed. Then the oldest clips are
removed while all clips together exceed `retention.clips.max_bytes`. The reserve step
never removes a clip.

A segment under a backup pin is skipped by every step. A pinned clip still counts
toward the clip byte limit. A pin expires after `--pin-max-age` seconds, six hours by
default. Every removal is first written as a tombstone. A tombstone left by a crash is
finished at the next start.

After a restart, the media root is reconciled before recording starts. A playable
staging leftover is published, and FFmpeg's probe decides what plays. Anything else in
staging is quarantined. So is a media file without a sidecar, a sidecar without media,
and a sidecar that disagrees with its media. Nothing is deleted.

## Alerts

The node raises three conditions:

- `recorder-stopped:<camera>`: no segment has been published for more than three
  segment lengths. A camera that has not published yet is judged from the service start.
- `restreamer-stopped`: the restreamer has been down for more than three segment
  lengths.
- `reserve-exhausted`: free space on the media filesystem is under `reserve_bytes`.

Each condition alerts once when it opens. It repeats at most every six hours while it
holds, and it sends one recovery notice when it clears. Open conditions are kept in
`<state-dir>/alerts.json`, so a restart does not resend an open alert. The channels are
the desktop (`--desktop-alerts`, through `notify-send`) and ntfy (`notify.ntfy`, with
the token read from the credential file the configuration names). A failing channel
does not stop the others.

## Restreamer

`restreamer.py` writes `<state-dir>/restreamer.yaml` with mode 0600. It writes the file
again at each start and removes it on stop. The configuration listens for RTSP on
`127.0.0.1` only, at `restream.port`. WebRTC and SRTP are off. The RTSP listener has no authentication in this configuration: any account on the storage host that can connect to the loopback port can read the streams. The trust boundary is the host's local accounts. Enabling RTSP authentication needs the configuration keys of the pinned restreamer version and is tracked as follow-up work. The control API listens
on a Unix socket, `<state-dir>/restreamer-api/api.sock`, in a directory that only the
service user can enter (mode 0700). The API listens on no TCP port.

Each configured camera has three streams:

- `<id>_main`: the main profile with its video copied and its sound encoded to AAC. The
  recorders and the live relay read this name.
- `<id>_main_raw`: the main profile with the camera login. Only the `<id>_main` encoder
  reads it, over loopback.
- `<id>_sub`: the sub profile, with the camera login. The sub recorder reads it over
  loopback.

The camera path is `main_path` or `/onvif1` for the main profile. It is `sub_path` or
`/onvif2` for the sub profile. The ONVIF probe does not fill these paths yet. They
have to be set by hand, or the defaults apply.

The supervisor starts the child as `<binary> -config <file>` and nothing else. Its
stderr is read, redacted and kept as one short line. The child counts as healthy after
10 seconds of running.

A stream change does not have to restart the child. With the control API, the node adds,
replaces or removes one camera's streams through `PUT` and `DELETE /api/streams`.
Other cameras keep their streams and their recorders. The child restarts only when the
API does not answer or when the socket path is longer than 100 bytes. The answer of a
camera change says which of the two happened (`restreamer_restarted`).
When the path is too long the node prints `restreamer control socket disabled` at start,
live relay answers `503 live_disabled`, and every camera change restarts the child. Use a state
directory short enough for `<state-dir>/restreamer-api/api.sock` to fit.

## Live relay

`GET /v1/cameras/{camera}/live` is for the hub role only. The node asks the restreamer
for `stream.mp4` of the camera's `main` stream and copies the bytes out as `video/mp4`,
with no Content-Length. The node does no transcoding. The relay never switches to
`sub`. It shares the `main` source with the other readers and adds no camera session.

`restream.live_relays` bounds the readers at once. These answers are 503:

- `live_busy`: every slot is in use.
- `live_disabled`: the limit is 0, or the node has no restreamer API.
- `live_unavailable`: the stream gives no byte within 20 seconds of the request, or
  gives no byte for 20 seconds while it runs.

## Manual capture

Manual capture sessions belong to the node. They read the `<id>_main` stream through
the restreamer, so they open no camera session.

- `POST /v1/capture/{camera}` starts a session. The body has `request_id` (a UUID),
  `deadline` (a UTC time with a zone), `part_seconds` (300 to 3600) and optionally
  `requested_profile`, which must be `main`. The answer is 201 for a new session.
  It is 200 when the request ID is known or the camera already has an active session.
  The active session is returned unchanged. A deadline that has passed is 400.
- `GET /v1/capture/{camera}` returns the active session. `DELETE` stops it. Without an
  active session, both answer 404 `capture_not_active`.
- Each part is a clip with category `manual`. A part covers `part_seconds` from the
  session start. A tail shorter than five seconds is discarded and never published.
  The deadline is the limit. A stop ends the part being written, and that part is
  published up to the stop.
- Three failed attempts in a row end a session with the state `failed`.
- A restart marks active sessions and their writing parts `interrupted`. Sessions are
  never resumed.
- Filling an interval from the `sub` archive when `main` is down is not in this version.

`GET /v1/clips` lists published clips of one camera. The query takes `camera`, and
optionally `category` (`motion`, `object`, `manual` or `segment`), `from`, `to`,
`limit` (1 to 500, default 100) and `cursor`. A clip whose sidecar cannot be read is
not listed. A page holds `limit` listed clips whenever that many match, including under
a `category` filter, and `next_cursor` is null when no listed clip follows the page.

## Camera commands

`python3 -m picket_storage.cameras` has four subcommands:

- `probe` lists the ONVIF profiles and whether the camera has PTZ. `--extended` also
  reads the encoder and PTZ configurations. The target is a configured camera
  (`--camera`) or an ad hoc camera (`--onvif host:port [--ptz-profile NAME]`). The login comes
  from `--credential-file` or `--credential-stdin`.
- `test` reads a stream for a few seconds with ffprobe through the loopback
  restreamer. `--direct` opens one camera session. That session is counted against the
  camera's session budget in `<state-dir>/camera-sessions.json`. The command refuses,
  with exit status 3, when the camera is at its recorded limit.
- `add` and `remove` rewrite the generated `90-ui.toml` drop-in atomically. `remove`
  takes `--purge-credential`.

Credentials are stored as `user:password` files and never printed or passed as
arguments.

## Camera management API

These routes are for the hub role only: `POST /v1/cameras`,
`PATCH /v1/cameras/{camera}`, `PUT /v1/cameras/{camera}/credentials`,
`DELETE /v1/cameras/{camera}`, `POST /v1/cameras/probe`, `POST /v1/cameras/discover` (a port scan of
the node's host, used while a camera is added) and `POST /v1/cameras/test`.
Any other role gets 403.

The service cannot write `/etc`. It keeps the cameras it manages in
`<state-dir>/config.d/90-ui.toml`, rewritten atomically with the previous generation
kept as `.prev`. Their logins are in `<state-dir>/credentials/` (directory 0700, files
0600). A camera in a later `/etc` drop-in that an operator pinned cannot be changed
through the API (409 `defined_by_operator`). A camera from the main file is copied into
the managed drop-in when it changes. `use_login_of` points a camera at another camera's
credential on this node.

A `PATCH` that changes the host of the address (compared case-insensitively) needs a login
in the same request: `username` and `password`, or `use_login_of`. Without one it answers 422
`login_required` and writes nothing, because the stored login is never sent to a new host. A
port or path change keeps the stored login. A login in a `PATCH` is applied with the address,
so a failed read rolls back both.

A change restarts only that camera's recorder, and the open segment is published
first. The node then updates the camera's streams and reads the loopback stream. If the
read fails, the node restores the previous files and answers 422 `stream_test_failed`
with `rolled_back: true`. A request with `verify` set to false skips the read. One change
runs at a time.

`DELETE` removes the camera from the managed drop-in and stops its recorder. It removes
the camera's streams, its stored PTZ login, and its credential file unless another
camera, the ntfy token or the TLS key uses that file. Only files named `camera-*` in the
credentials directory are deleted. After each successful change the node also deletes the
`camera-*` files that nothing names any more. Media and sidecars stay and follow retention.
A camera from the main file is 409 `defined_by_main_file`. An unknown camera is 404.

## PTZ for the hub

Until a vision node is enrolled, the hub sends PTZ commands to this node. The routes
are `POST /v1/ptz/{camera}` (`move`, `stop` or `recall_preset`),
`GET /v1/ptz/{camera}/capabilities`, `GET /v1/ptz/{camera}/presets`, `POST /v1/ptz/{camera}/presets`
(save the current position; the name is 1 to 100 characters) and `DELETE /v1/ptz/{camera}/presets/{preset}`.
All of them are for the hub role only. A recall makes two camera calls: the camera's preset list, then the
recall. A save is refused with 409 `presets_full` at 256 presets and with 409 `ptz_busy` while the camera moves.

The node probes each camera over ONVIF at start, after a camera change, and then every
60 seconds while the camera does not answer. A camera without PTZ is probed every ten
minutes. `zoom` is true only when the camera advertises a continuous zoom velocity.
`presets` is true only when the camera answers `GetPresets`.

A move takes `pan`, `tilt` and `zoom`, each from -1 to 1, not all zero. It also takes
`duration_ms`, from 1 to 5000. The duration is sent as the ONVIF timeout, so the camera
ends the move itself. A node timer sends an explicit stop at the same time (not with `timed-step-ptz`, see below). A stop, a
newer command or shutdown also ends the move. A PTZ profile can shorten a move; the
node timer, the audit row and the emergency page's answer then use the shortened time.

A camera picks its PTZ behavior with the `ptz_profile` setting. The `vendor` label is never
read for behavior. A camera without a `ptz_profile`, or with `standard`, follows the ONVIF
specification.

The profile `timed-step-ptz` is for cameras that turn one fixed step per move, whatever speed and
duration they are given. Its values are fields of `Quirks` in `onvif.py`:

- The duration becomes steps: one per 0.4 seconds, two at most. The first is sent before the answer,
  and a timer sends the second. A newer move or a stop drops the step that is left.
- A step waits until 0.9 seconds after the camera answered the last one. The camera answers an
  earlier command and does not perform it.
- No stop is sent. The camera stops by itself, and it would drop the next move for the stop.
- After a change of tilt direction, two extra steps take up the slack in the gears.
- Moves carry WS-Addressing headers, and calls are at least 0.4 seconds apart.
- A move with both pan and tilt turns the pan only. That is the camera's behavior, not the node's.

The API takes `ptz_profile` on camera create and
change, and returns it with the camera. The configuration refuses any other name.

Cameras tested with this node:

| Camera | `ptz_profile` | Notes |
| --- | --- | --- |
| Yoosee-branded low-cost PTZ camera | `timed-step-ptz` | One step is about a tenth of the picture. Tilt gears have one and a half to two steps of slack. |

Each command carries `command_id` (a UUID), `lease_id` (a UUID) and `sequence`.
A lease starts with a `stop`. That stop reaches the camera only while the camera is
moving. The node records the newest lease and sequence before it talks to the camera.
A repeated `command_id` is answered `duplicate` and is not run again. A lease that has
been idle for 30 seconds expires. Commands from a retired lease are refused with 409
`ptz_control_superseded`. A lower sequence gets 409 `stale_ptz_command`. One command runs
per camera at a time, and a second one gets 409 `ptz_busy`.

Refusals:

- 409 `ptz_unsupported`, `zoom_unsupported` or `presets_unsupported`. The camera is not
  sent anything. `ptz_unsupported` also answers when the controller has no PTZ for the camera; that
  does not clear by waiting, so there is no `Retry-After`.
- 404 `preset_not_found`.
- 503 `ptz_unavailable`, with `Retry-After: 5`, when the camera has not answered the
  probe or its control connection fails.
- 400 `no_movement` for a move with all axes at zero. Other bad input gets 400
  `invalid_field`, `unknown_field` or `invalid_body`.

Each distinct move is written to the audit table of the emergency accounts database.
One row is kept per distinct move within two seconds.

## Node API

Routes and the roles that may call them. A role other than the listed ones gets 403.

| Method and path | Role | Purpose |
| --- | --- | --- |
| `GET /v1/health` | hub, vision | role, instance, readiness, recorders, reserve, open alerts |
| `GET /v1/cameras` | hub, vision | configured cameras and their PTZ capabilities |
| `GET /v1/coverage` | hub | coverage and gaps |
| `GET /v1/changes` | hub | change feed of published and deleted items |
| camera management routes | hub | see Camera management API |
| `PUT /v1/clips/{id}` | vision | clip upload |
| `PUT /v1/segments/{id}` | vision | fallback segment upload |
| `POST /v1/activity` | vision | activity windows |
| `GET /v1/media/{id}` | hub | media, see Media route |
| `GET /v1/cameras/{camera}/live` | hub | live relay |
| `/v1/ptz/...` | hub | PTZ |
| `/v1/capture/{camera}`, `GET /v1/clips` | hub | manual capture and clip listing |
| `PUT /v1/emergency-identities` | hub | Hub identity snapshot |

`server.py` is the HTTPS listener. It accepts TLS 1.2 or newer, listens on
`listen.address` only, and closes an idle connection after 60 seconds. Request bodies
are capped before they are read. The node checks the client certificate against
`listen.client_ca`. The role is the subject OU (`hub` or `vision`), and the node ID is
the subject CN. The server key is read from the credential named by
`listen.tls_key_credential`, never from an argument.

The node refuses a client certificate whose serial is in `revoked.json` in the directory
of `listen.client_ca`, the list that `pki revoke` writes and `pki install --revoked` places
there. It checks the list after each handshake and on each request, and reads it again when
the file changes, so a revoke needs no restart. Without the file nothing is revoked. A file
that cannot be read or parsed refuses every client certificate and logs the reason until it
is fixed. Browser routes without a client certificate are not affected.

Clip uploads take the `Content-SHA256` header and the query parameters `camera`,
`start`, `end`, `producer_id` and `profile` (`main` or `sub`, default `main`). The node
refuses media whose duration differs from the declared window by more than 2 seconds.
Segment uploads take `profile` (`main` or `secondary`, required) and `init_byte_length`.

Activity windows carry an ID and a revision. The node keeps the highest revision of
each window in `state.sqlite3` (tables `activity` and `activity_reports`). An equal or
lower revision counts as ignored. A repeated `report_id` gets the stored receipt. A
report is checked as a whole and written in one transaction. An unknown camera is 404
`unknown_camera`, which the vision node retries. The windows are stored for later use.
They are not used for decisions yet, and they are not in the change feed. Windows older
than the longest retention plus a day are pruned.

Upload receipts and the change journal are kept in `state.sqlite3` too.

## Media route

`GET /v1/media/{id}` is for the hub role. Other roles get 403. The ID is the one the
listings give: a segment ID, or the clip ID that names a clip file. The index row of a
clip also has a segment ID, and that works too.

The body streams from disk in 256 KiB chunks. The ETag is the SHA-256 from the sidecar,
so `If-None-Match` answers 304 without reading the file. One range is honored in the
forms `a-b`, `a-` and `-n`. The answer is 206 with `Content-Range`. A range that starts
at or after the end is 416 with `Content-Range: bytes */length`. Several ranges, or
another unit, get the whole file. An unknown ID, a removed item, a missing file, a file
of another size, and an item the scrub marked `missing` or `corrupt` are all 404. A file
that retention unlinks while it is being sent is still delivered whole, because the
route holds the open file.

## HLS playback check

A playlist over the segments plays in FFmpeg 9.0.2, with the limits below. Each segment
is an independent fragmented MP4 with its own `ftyp` and `moov`. `init_byte_length` in
the sidecar gives the length of that initialization part. `-reset_timestamps 1` starts
the timestamps at zero. A playlist over the segments needs, for each segment,
`#EXT-X-DISCONTINUITY`, `#EXT-X-MAP:URI=<media>,BYTERANGE="<init>@0"`, `#EXTINF`, and
`#EXT-X-BYTERANGE:<size-init>@<init>` on the same URI. It ends with `#EXT-X-ENDLIST`.
`ffmpeg -i playlist.m3u8 -f null -` reaches the end with exit code 0.

FFmpeg's HLS demuxer keeps one MP4 demuxer across segments. It prints "Found duplicated
MOOV Atom" and "DTS 0 < ... out of order", and it drops the first keyframe interval of
each segment after the first. In a three-segment check it dropped 20 of 272 frames.
That limit is in FFmpeg's demuxer. `-reset_timestamps 0` does not change it, because
the MP4 muxer rebases each file to zero. Playback in a browser with hls.js is not
verified here. `tests/test_media_route.py` builds such a playlist from real segments
and runs FFmpeg over it.

## Emergency access

The break-glass pages are mounted under `/emergency` on the node listener. The
sign-in, the day and hour archive picker, playback of segments with Range support, a
live view and PTZ with a server-side stop are all served from there. Browsers need no
client certificate. The pages use one CSS and one JS file from the same origin, under
a strict Content-Security-Policy. A POST body over 16 KiB gets 413.

The live view has two sources. The first is the newest verified segment from the index.
The page plays segments one after the other, so the picture is about one segment
length behind. This source works with the restreamer down. The second is a same-origin
proxy of the loopback restreamer's MP4 stream. The proxy stays off until go2rtc's HTTP
API is enabled, and the generated configuration does not enable it.

PTZ targets come from the background ONVIF probe. A camera without a probe answer shows
no PTZ.

The page recalls a preset with `POST /emergency/api/ptz/{camera}/preset`, body
`{"preset": TOKEN}`. A token that the camera does not list gets 404 with the code
`preset-not-found`. The camera receives no recall, and a move in progress keeps running.
The page lists the camera's presets before it recalls one, so a recall makes two camera
calls, as a hub recall does.

Local accounts are kept in `<state-dir>/accounts.sqlite3`. Until the first Hub snapshot
arrives, they are the only accounts. Create one with:

```
python3 -m picket_storage.accounts create --state-dir DIR --username NAME \
    --role viewer|operator|admin [--camera ID] [--network CIDR] [--password-file FILE]
```

`--camera` and `--network` may be repeated. Without `--camera`, the account may use all
cameras.

The password comes from a prompt, from stdin or from a file with mode 0600. The
`list`, `passwd`, `disable` and `enable` subcommands are there too. Once federation
starts, the local CLI refuses every change to accounts. The first snapshot is refused
while local accounts exist, so the migration has to be explicit.

The Hub sends signed snapshots to `PUT /v1/emergency-identities` (hub role, over mTLS).
A snapshot carries an HMAC-SHA-256 signature. The key is the systemd credential named
`hub-identity-hmac`, which holds 32 to 128 bytes. The node checks the signature, the
generation (it must be newer than the last one) and the validity. A snapshot may be
valid for at most 24 hours. The node then applies it atomically. Federated accounts are
refused once the last accepted snapshot has expired. The Hub and the storage node
issue separate browser sessions. Provisioning the key is a host deployment step.

`listen.public_origin` sets the origin the pages accept. Without it, a request's Host
header has to match its Origin. The pages send `Referrer-Policy: same-origin`, because
under `no-referrer` a browser hides the origin of the sign-in form.

## Backup and restore

`python3 -m picket_storage.backup create --config PATH --state-dir DIR --output FILE`
writes one tar archive. It holds:

- online copies of the state databases. The media index is not copied.
- the configuration file and its drop-ins, including the managed `config.d/`.
- the clips named with `--clip` and the segments named with `--segment-id`. They are
  copied under pins (`--pin-max-bytes`, `--pin-max-age`).
- the continuous media of one camera for a time range, given with `--camera`, `--start`
  and `--end` (UTC with a zone, end exclusive). Every segment that overlaps the range is
  copied with its sidecar. No pins are written, because pins live in the media root. A
  selected segment that is removed during the backup, or whose copy does not match its
  sidecar, refuses the archive and leaves no archive file behind. A range is not combined
  with `--clip` or `--segment-id` (exit 2). The sidecars outside the range are not checked,
  so a damaged one elsewhere does not refuse the archive.
- `manifest.json` with the SHA-256 and size of every file, the instance ID, the creation
  time, the format version, and the names of the credential files.

Credential contents are never read. Recording and retention keep running during a
backup.

A range archive, for example one hour of one camera:

```sh
python3 -m picket_storage.backup create --config /etc/picket/storage.toml \
  --state-dir /var/lib/picket/storage --credentials-dir /etc/picket/credentials \
  --camera cam01 --start 2026-12-05T10:00:00Z --end 2026-12-05T11:00:00Z \
  --output /var/lib/picket/backup/cam01-range.tar
```

`--camera`, `--start` and `--end` go together. The output must not exist. `create` copies
the selected media into a staging directory beside `--output` and writes the archive
there too, so that filesystem needs room for about twice the archive size during the
backup.

`python3 -m picket_storage.backup verify ARCHIVE` checks the manifest and every
checksum. The manifest detects damage and partial copies. It is not a signature.

`python3 -m picket_storage.backup restore ARCHIVE --state-dir DIR --config-dir DIR --media-root DIR`
restores into a scratch media root. `--media-root` is required. A restore into the live
root named in the archive is refused with exit 2, and nothing is written. So is a target inside
that root, or a target that contains it, compared by path and by device and inode. The command
also refuses a damaged archive, an archive from another instance's media root, and a busy
target. `--replace` moves the existing state and configuration aside with a timestamp.
Nothing is deleted.

```sh
python3 -m picket_storage.backup restore /var/lib/picket/backup/cam01-range.tar \
  --state-dir DIR/state --config-dir DIR/etc --media-root DIR/media
```

Exit status is 0 for success, 3 for a restore with warnings and 2 for a refusal. A root
with no media marker, or a root that does not exist, is not refused. The state and the
configuration are restored and the media is skipped. The exit status is 3 when the archive holds
media, which includes a clips-only archive restored into a root with no media. An archive with no
media exits 0 in that case, unless credentials are missing. Skipped media is
counted in `clips_not_restored` and `continuous_not_restored`. The deploy tool accepts
exit 3 from a restore.

Credentials are reported missing after a restore, and they have to be entered again.

The media index is rebuilt from the sidecars when the service starts, so start the
service after a restore. This version has no separate reindex command.

## Tests

The suite runs with the command CI uses:

```
python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

Some tests need FFmpeg and ffprobe for media, and openssl for TLS. Set
`PICKET_REQUIRE_FFMPEG=1` or `PICKET_REQUIRE_OPENSSL=1` to fail instead of
skipping when they are missing. The harnesses in `tests/harness/` include a fake camera
(RTSP, and ONVIF with fault modes), a fake restreamer executable, and a live RTSP source
for the kill test.

The quota tests mount a size-limited tmpfs inside an unprivileged user namespace. They
skip where the host does not allow that. Set `PICKET_REQUIRE_FS=1` to fail instead.
The project's CI does not set it, and its runners do not allow user namespaces, so these tests
skip there. Run them with `PICKET_REQUIRE_FS=1` on a host that allows it.

The test that records a real camera next to the synthetic one needs a loopback
restreamer URL in `PICKET_RESTREAM_URL`. Without it, the test is skipped.

The component check `ci/check` stops when FFmpeg, ffprobe or openssl is missing, then
runs the command above.

## License

The code and this README are licensed under AGPL-3.0-or-later. See
[LICENSE](../../LICENSE).
