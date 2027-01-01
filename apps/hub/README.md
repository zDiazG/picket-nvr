# Hub

## Contents

- [Status](#status)
- [Run](#run)
  - [First run and accounts](#first-run-and-accounts)
  - [Configuration](#configuration)
- [Backup](#backup)
- [How it works](#how-it-works)
- [Test](#test)
- [License](#license)

The Picket NVR hub. It serves the web interface and the browser API under
`/api/v1`, owns accounts and sessions, turns the camera's live stream from the storage node into
a low-latency MP4 stream and HLS, and plays the 24/7 recording kept by the storage node.

Part of Picket NVR. See [docs/architecture.md](../../docs/architecture.md) and
[docs/operations.md](../../docs/operations.md). The API is
[contracts/openapi/hub.openapi.yaml](../../contracts/openapi/hub.openapi.yaml).

## Status

First usable build, a subset of the API (contract 0.9.0). Implemented: first-run setup with a
one-time token, sign-up with admin approval, sign-in and sign-out, password change,
reauthentication, user and grant administration, the audit log, the registration setting,
cameras and camera management (add, edit, delete, 24/7 profile, login, probe, port discovery, stream test), live
view (low-latency MP4 and HLS), PTZ and presets, manual capture and clip listing, coverage,
archive playlist, media relay, still image, the node list and node health, the system overview,
range exports, manual events and their review, the instance appearance, per-user preferences, browser notification settings, `/health`, `/about`.
Every other operation of the contract answers `501` with the standard error body.

Not in this build: TOTP, the setup checklist (`GET /setup`), node enrolment (`POST`, `PATCH` and
`DELETE /nodes`), detector events, event thumbnails, review items, groups, notification delivery (ntfy, Web Push, mail), node settings,
logs, metrics, camera motion, vision node, audio on the HLS fallback, WebSocket live transport,
sending mail. The hub talks to one storage node.

For service installation and upgrades, use the [deploy tool Hub role](../../docs/operations.md#hub-role).
The steps below run the hub manually.

## Run

Needs Python 3.11 or newer, FFmpeg (with `ffprobe`) and, for the tests, openssl.

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
cp examples/hub.toml hub.toml          # then edit the paths, origin and cameras
.venv/bin/python -m picket_hub.admin --config hub.toml create-user alice --role admin
.venv/bin/python -m picket_hub --config hub.toml
```

The `create-user` line is optional; without it the first admin is made in the browser with the
setup token (see First run and accounts).

The hub listens on plain HTTP and expects a TLS-terminating proxy in front of it. The session
cookie is `__Host-picket-session` (Secure) when `session.secure_cookie` is true, the default, so browsers use it only over HTTPS; `public_origin` must
be the exact origin the browser shows, port included.

### First run and accounts

While no user exists, the hub writes a one-time token to `<data_dir>/setup-token` (mode 0600) and
logs the path at start, never the token. Read it on the hub host and enter it on the setup page;
`POST /api/v1/setup/admin` with the token creates the first admin and signs them in. After that,
setup answers `409` and the file is deleted. A wrong token answers `403` and five wrong tokens in
15 minutes from one address give `429`. `GET /api/v1/setup/state` tells the web interface, without
a session, whether to show setup and whether to offer sign-up.

`POST /api/v1/signup` creates a pending viewer with no grants. It answers `202` whether or not the
name or e-mail address is taken. Every attempt counts: five per address per hour, then `429`. A
password or name that breaks the rules answers `400`. Sign-up answers `403` until the first admin
exists and while an admin has turned it off (`PUT /api/v1/settings/registration`). At most 200
accounts wait for approval at once; more get the same `202` and are dropped. A pending account
cannot sign in. An admin approves it with a role and camera grants, or rejects it, which deletes it.

Names of new accounts from sign-up, first-admin setup and the admin API are 3 to 32 characters: a
lowercase letter or digit, then lowercase letters, digits, dot, dash or underscore. The
`create-user` command accepts up to 64 of the same characters. Names are unique without regard to
case. Passwords are 12 to 256 characters. A password is refused if it is on a short list of common
passwords, uses at most two different characters, or contains a user name of four or more
characters. An account created by an admin, and a password reset through the API, force a password
change at next sign-in. `set-password` on the command line does not.

The Hub is the account authority for the storage node's emergency page. It keeps the Argon2 login
hash and a separate salted scrypt verifier, then sends the active users who do not have to change
their password, with their role and camera actions, in a signed snapshot at startup and every five
minutes. Snapshots omit plaintext passwords, e-mail, display names and Hub sessions. They do include each active account's scrypt verifier, so a compromise of the hub or of the storage node allows offline guessing of those passwords. The minimum length and the common-password check limit the exposure. This trade-off keeps emergency access working without the hub. Storage accepts
a snapshot for at most 24 hours, then refuses federated sign-ins until it receives a fresh one. Each
origin issues its own session cookie. An existing account receives its emergency verifier after its
next successful Hub sign-in; until then, that account is omitted from the storage snapshot because
the Hub cannot derive a scrypt hash from its Argon2 hash.

Emergency sign-in on the storage node follows the last snapshot the node accepted, and a snapshot is valid for
at most 24 hours. After a restore, an old verifier therefore still works on the node until the node receives a
newer snapshot. The hub sends one when it starts, before its first five-minute interval, so a restored hub replaces
the old verifiers as soon as it starts and reaches the node. The restore itself does not contact the node.

The Hub service needs a systemd credential named `hub-identity-hmac`, containing the same random
key as the storage service credential of that name. The key is 32 to 128 bytes. The file must be a
regular file with no group or other permissions. Without it, the Hub remains available but cannot
synchronize emergency identities. The sync is started or skipped at startup, so add the credential
before the hub starts.

User, grant and password changes need a sign-in or reauthentication in the last
`session.recent_sign_in_seconds` (900 by default). The last active admin cannot be deleted, demoted
or disabled. Disabling or demoting a user, and resetting their password, ends their sessions. Every
change is in the audit log (`GET /api/v1/audit`); entries hold no password or token.

Administration from the host (`python -m picket_hub.admin --config hub.toml ...`). Run these commands as the
service user that runs the hub. A command run as another user, such as root, that writes the journal creates it
under that user when the file does not exist yet; the hub then refuses every change that needs the journal until
the file is owned by the service user.

| command | effect |
| --- | --- |
| `create-user NAME --role admin\|viewer [--email ADDRESS]` | new active account; the password comes from the terminal, stdin or `PICKET_PASSWORD_FILE`. The break-glass path when no admin can sign in |
| `set-password NAME` | new password; the user's sessions end. Run it as the service user (see the access journal) |
| `grant NAME CAMERA` | `view_live` and `view_archive` on one camera (admins see every camera); `ptz`, `export` and `review` are granted through the API |

### Configuration

`examples/hub.toml` shows the usual keys with their values. Keys it leaves out, with their
defaults: `storage.timeout_seconds` (15), `live.start_timeout_seconds` (20), `live.ffmpeg` and
`live.ffprobe` (`ffmpeg` and `ffprobe`), `session.recent_sign_in_seconds` (900), `session.idle_seconds` (43200, 12 hours),
`session.absolute_seconds` (2592000, 30 days) and `session.secure_cookie` (`true`; `false` is for plain-HTTP lab use only).
A session ends after `idle_seconds` without a request that renews it, and in any case at
`absolute_seconds` after sign-in. Background checks, such as a stream asking again for its session, do not renew it.

On stop, the hub waits up to 10 seconds for open requests, such as a live stream a browser still
reads, then cancels them and stops its FFmpeg children. A stop therefore ends well inside the unit's
stop timeout even while someone is watching.

The storage node is reached over mutual TLS with the
hub certificate issued by the deploy tool (role `hub`). The hub trusts only the configured CA and
requires the server certificate to carry exactly one node URI,
`urn:picket:node:storage:<node_id>`; DNS names are not used for identity. The hub checks that
name when the TLS handshake ends, before it sends the request, so a camera login in a request body
never reaches another node.

The hub also refuses a storage node whose certificate serial is in `revoked.json` in the directory
of `storage.ca`, the list `pki revoke` writes. It checks the list at each handshake and on each
response, and reads it again when the file changes, so a revoke needs no restart; a connection
already open to that node carries at most one more request. Without the file nothing is revoked. A
file that cannot be read or parsed refuses the node and logs the reason.

An optional `[vision]` table enables polling one vision node over the same mutual-TLS identity and
CA as storage:

```toml
[vision]
base_url = "https://127.0.0.1:18690"
node_id = "vision-hub"
timeout_seconds = 15
```

The node identity must be `urn:picket:node:vision:<node_id>`. Its last health snapshot, including
per-camera fallback state and spool bounds, appears under `/api/v1/nodes` and
`/api/v1/nodes/{node_id}/health`. The health overview includes its alert count for the existing
node health notifications. Omit `[vision]` when no vision node is configured.

## Backup

`python3 -m picket_hub.backup create --config hub.toml --state-dir DATA_DIR --output FILE` writes
one tar archive: an online SQLite copy of `hub.sqlite3`, the one-time setup token while it exists, the access journal,
the configuration and its drop-ins, and a manifest with each file's SHA-256 and the names, never
the contents, of the credential files given with `--credentials-dir`. `live/` is left out. A
running hub can be backed up. `verify ARCHIVE` checks the manifest and every checksum. `restore
ARCHIVE --state-dir DIR --config-dir DIR [--replace]` refuses a damaged archive or a non-empty
target without `--replace`, and moves existing state aside rather than deleting it. Exit codes:
0 ok, 3 restored with warnings (missing credentials), 2 refused. The deploy tool runs these
through the root helper (`picket-deploy --role hub backup|restore|upgrade|rollback`).

### Access journal

The hub appends each revocation and each password change to `access-journal.jsonl` beside
`hub.sqlite3`. A revocation is a grant removed (including the grants of a deleted camera), an account
demoted from admin, set to a status other than active, or deleted, or sessions ended by an
administrator. A password change is a password set by an administrator, changed by the user, or set by
the `set-password` command. Grants given are not recorded. Each line is one JSON object with `at` (UTC
time), `kind` and the fields below. The hub writes an entry before the change it describes is
committed, and fsyncs it. The journal is kept no more open than the database file; a journal more open than the database file
refuses the change, and so does a journal the process user does not own or a symlink at its path.

- `{"kind": "grant", "user_id", "camera_id", "action"}`: a grant removed.
- `{"kind": "user", "user_id", "role"}` or `{"kind": "user", "user_id", "status"}`: an account demoted
  from admin, or set to a status other than active.
- `{"kind": "user", "user_id", "deleted": true}`: a deleted or rejected account.
- `{"kind": "sessions", "user_id"}`: an administrator ended the account's sessions.
- `{"kind": "password", "user_id", "password_hash", "emergency_verifier", "must_change_password"}`: a
  password was set or changed. The hash and the verifier are the stored values, so the journal holds
  them; the file is private for that reason. A restore sets the account's hash, verifier and flag to these.

A backup includes the journal. A restore never overwrites the host's copy. It merges the archive's copy
with the host's copy, keeps only the last password entry of each account and drops the password entries of a
deleted account, replays the entries in order on the restored database, and ends every session, so each browser
signs in again. Sessions are not replayed.

The journal fails closed. Access removed after the backup stays removed, and a password changed after the
backup keeps its new value, so a password that leaked before the backup stops working after the restore.
A grant given after the backup is lost, so the restored account can have less access than it had on the
host. If the hub stops after it writes an entry and before it commits the change, the restore removes
access that the database still had, or sets a password the database never had. An administrator grants
that access again, and the user sets the password again.

If the hub cannot write the journal (the file cannot be opened, written or synced, is a symlink, is owned by
another user, or is more open than the database file), it refuses the change with `503` `journal_unavailable`
and leaves the database as it was. A password change refused this way keeps the old password. A partial line
from the failed write is cut off when possible; a crash in the middle of a write can leave one, and a restore
skips a last line that was cut off.

If a password change fails after its entry is written, the hub writes a compensating entry with the previous
hash, verifier and must-change flag, read in the same transaction as the change. This is best effort: when that
entry cannot be written either, the journal keeps the new password, and a restore sets it although the database
kept the old one. The administrator or the user then sets the password again. Deleting a camera that the storage node has already removed answers `207` with status `partial`:
the camera and its grants stay listed until the same request is repeated and the journal can record the
revocation. An entry written before a failed change, such as the first of several grant removals, stays in
the journal; a restore then removes that access, which fails closed.

## How it works

- **Accounts.** Argon2id hashes, sessions, settings and the audit log in SQLite under `data_dir`. A
  database from an earlier build is upgraded in place at start. Only a hash of the session
  token is stored, so a database copy cannot sign in. Sign-out deletes the session on the server.
  Each session has its own random CSRF token, returned by sign-in and `GET /me`. Requests that change
  state need that token in `X-CSRF-Token` and an `Origin` equal to `public_origin` (or `extra_origins`).
  Failed sign-ins are counted in memory, in 15-minute windows, and give `429` with `Retry-After`:
  five per (user name, source address) pair, five per source address whatever the name, and 50 per
  user name from any address. A device that guesses wrong passwords for a known user locks out only
  its own address. The 50-failure cap stops guessing spread over many addresses; it refuses only
  addresses that already failed for that name, so the real user still signs in from a clean
  address. A hub restart clears every counter. The source address is the TCP peer. When the peer is
  loopback, or `trust_forwarded_for` is true, it is the last entry of `X-Forwarded-For`, the one the
  proxy wrote. Set `trust_forwarded_for` when the proxy runs on another host, and only if nothing
  else can reach the hub's port, because a direct client could then name any address.
- **Limits and file modes.** A request body over 256 KiB gets `413`. A request that sends its body
  with `Transfer-Encoding` and no `Content-Length` gets `411`. The hub sets `data_dir` to mode 0700
  and creates the database 0600, since the directory holds password hashes and live video.
- **Nodes and system health.** The storage node in `[storage]` is the hub's only node. Every
  `nodes.poll_seconds` (30 by default) the hub reads its `GET /v1/health` and keeps the last answer in
  SQLite, with the time it was observed and the SHA-256 of the certificate the node presented. Three
  polls in a row without a usable answer make the node `unreachable`; an answer with `ready: false`
  is `not_ready`; a certificate from another CA or one that names another node is `refused`. A failed
  poll never erases the snapshot: `GET /nodes/{id}/health` keeps returning it with its
  `observed_utc` and `stale: true` once it is older than one minute, and an answer that lacks the
  contract's fields or types is treated as a failed poll. After a connection to the node fails, the
  hub holds other calls to it for 30 seconds and fails them at once, without waiting for the connect
  timeout. The poll still probes the node during the hold, and its first successful answer ends the
  hold. A short outage can therefore fail requests for up to 30 seconds after the node is back. `GET /health/overview` (admin) lists the
  node with its free bytes against the reserve and its open alert count, and each camera with the
  state taken from the same snapshot. In an outage those camera states are the last known ones, with
  `node_reachable: false`, `stale: true`, `as_of_utc` of the last good poll and `offline_since_utc`.
  `GET /cameras` takes the camera list from the configuration and the hub's own camera table. Each
  camera's state comes from the node health snapshot, cached for 5 s. Its PTZ capabilities come from
  the node's camera list, cached for 10 s.
- **Appearance and preferences.** `GET /settings/appearance` (any signed-in user) returns the instance
  default theme, scale, density (`default_density`, `comfortable` or `compact`), page layout (`default_layout`,
  `classic`, `workspace` or `wall`), the accent, the lock
  and the custom palettes; before an admin saves anything it is Graphite at 100 %, comfortable, no accent,
  unlocked, no palettes. `PUT /settings/appearance` (admin, audited)
  replaces it. The hub computes the WCAG 2.x contrast of every palette (text, muted, accent, danger and ok
  against bg, surface and raised, and the accent label against the accent) and refuses the whole request
  with `422` `contrast_too_low` and one violation per failing pair when any is below 4.5:1. A default theme
  naming a missing palette is `422` `unknown_palette`. The accepted document is stored with the contrast
  report and the check time. `GET` and `PUT /me/settings` keep a user's theme, scale, density (`comfortable`
  or `compact`), page layout (`layout`) and camera layout; null means the instance default. While the instance
  is locked, a request that sets a theme, scale, density or page layout is `403` `appearance_locked`, and the
  camera layout can still change. An omitted density or layout keeps the stored one. A document stored before
  density existed reads as comfortable, and one stored before layouts existed reads as classic. A user theme that names a palette an admin has since
  removed reads as null. Groups do not exist yet, so a layout `group_id` is `422` `unknown_group`.
  `default_language` (the appearance, null for the browser's language) and `language` (`/me/settings`, null
  follows the instance) take `en` or `pt-BR`. Any other value is `400` `invalid_request`. A write that omits
  one keeps the stored value, and a document stored before the field reads as null. The hub does not
  translate anything.
- **Notification settings.** `GET` and `PUT /me/notifications` keep what a user wants to hear about:
  `categories` (`camera_offline`, `recording_stopped`, `node_health` and `account_pending` on,
  `capture_activity` off by default), `camera_ids` (empty means every camera the user may see),
  `quiet_hours` and `browser.toast`. One row per user in `user_notify` (schema 9); a document stored
  before a category existed reads it with its default, and a write without `categories`, or without
  one of them, keeps the stored value. A camera without a grant is `422` `unknown_camera`, an unknown
  quiet-hours time zone `422` `invalid_settings`, and `ntfy.enabled` true `422` `channel_unavailable`.
  The hub sends nothing: the browser watches camera and node state through the routes it already
  reads and shows the notifications itself.
- **Animation switches.** The appearance carries `motion`: a master switch, the categories `brand`,
  `recording` and `interface`, the logo-eye actions `glance`, `blink` and `pupil`, and `users_may_change`,
  all true by default and for documents stored before the field existed, and `follow_system`, the
  categories that obey the browser's reduced-motion request (all false by default). `/me/settings`
  carries the user's `motion` overrides, each nullable (null follows the instance), stored as given,
  including `follow_system` (true, false or null). A write that omits `motion`, or a `motion` without
  `follow_system`, keeps the stored value. The hub only stores the switches; the browser applies them.
  The instance `motion` also carries `brand_pace` (`calm`, `normal` or `lively`) for the logo eye's rhythm:
  `normal` by default and for documents stored before the field existed, kept by a write that omits it,
  and refused with `400` `invalid_request` when it is any other value, as for the other switches.
- **Instance time and capture defaults.** The appearance also carries `time_zone`, the IANA zone the web
  shows times in (default `UTC`), and `capture` with `default_duration_seconds` (5 to 28800, default 1800)
  and `default_part_seconds` (300 to 3600, default 900). The hub looks the zone up in the system time zone
  database (`zoneinfo`) on each write and refuses an unknown one with `422` `invalid_settings`. A malformed
  name or an out-of-range default is `400`. A write that omits either keeps the stored value, and a
  document stored before they existed reads as the defaults.
- **Live.** `POST /cameras/{id}/live` creates a session (`201`; `200` when the session ID already
  exists) and returns SD and HD paths on one session. `profile_preference` is `auto` by default;
  `sd` keeps HD idle, and `hd` asks for HD. `GET /live-sessions/{id}` returns the current HD state.
  `POST /live-sessions/{id}/upgrade` wakes HD when a viewer requests it. The old `connect_path` and
  `playlist_path` fields still point to the session status and SD HLS paths. Creating a session
  starts the SD MSE pool but not the HLS packager; HLS starts on its first playlist or segment request.
  A session is renewed while its viewer plays. It ends 30 s after the last renewal
  (`live.session_ttl_seconds`), or at `DELETE /live-sessions/{id}`. A user holds at most 32 sessions;
  more get `429`. Every request for a session checks the camera grant again, and an open stream checks
  the browser session and the grant every 30 seconds (`recheck_seconds`). A closed browser session,
  a disabled account or a revoked grant ends the stream and the live session.
  SD and HD each have one shared fragmented MP4 reader per camera. New viewers receive the cached GOP
  that starts at the latest keyframe, then follow the live edge. A viewer that falls 256 fragments
  behind is dropped and its player reconnects. The hub opens the SD pool of each camera when it starts
  and keeps it open. After a source failure it retries, first after 5 s and then at most 60 s apart. The HD pool starts in auto mode and stops after the configured idle period.
  `GET /live-pools` reports pool states to administrators. `GET /settings/live` reads the HD idle
  timeout, and `PUT /settings/live` changes it with a recent admin sign-in. The default is 3 h;
  `0` keeps HD open without an idle timeout.
  `GET /live-sessions/{id}/sd/live.mp4` and `/hd/live.mp4` are the MSE paths. One reader per profile
  calls storage's `GET /v1/cameras/{id}/live?profile=sd|hd` over mutual TLS. Storage provides SD video
  with AAC audio from the main camera profile, and HD video with AAC audio from the main profile.
  `GET /live-sessions/{id}/sd/index.m3u8` is the HLS compatibility path for browsers that need it.
  It copies the storage SD video's AAC audio into HLS. The hub never contacts a camera. A configured
  `live.fallback_urls.<camera>` RTSP source opens only when Storage is unreachable. Storage's own
  `503 live_busy` and `503 live_disabled` responses do not open the fallback. The hub shares one
  fallback reader per camera and does not enforce a camera-session budget. The session reports
  `source: hub_direct` and `degraded_reason: storage_unreachable`; if the fallback source refuses or
  cannot produce video, HD reports `storage_down_budget_exhausted`. Without a configured fallback,
  an unreachable Storage node returns `503 camera_offline`.
  `GET /cameras/{id}/still` takes one frame from the same source as FFmpeg, so each still holds one
  relay slot on the node for a moment. `restream.live_relays` defaults to 12, enough for SD MSE, HD
  MSE and HLS readers on four cameras. At most two stills are made at once, and a frame is reused
  for 5 s.
- **Archive.** `GET /cameras/{id}/coverage` relays storage coverage for a window of at most 31 days.
  `GET /cameras/{id}/playlist?from&to`
  (at most 24 h) returns an HLS VOD playlist of one audio run (see Audio runs), or the contract's JSON
  object when the request says `Accept: application/json`. Storage keeps independent fMP4 segments, each with its own initialization
  part and timestamps starting at 0, so every entry has `EXT-X-DISCONTINUITY`, its own `EXT-X-MAP`
  (`BYTERANGE init@0`), an `EXT-X-BYTERANGE` for the fragments and an `EXT-X-PROGRAM-DATE-TIME`.
  Wall-clock time is per segment, so a gap in the footage never shortens the timeline. The JSON form adds
  `gaps` (wall-clock holes between segments). `GET /media/{id}` relays storage with `Range`.
  The hub keeps a table from media ID to camera, filled when it serves coverage, a playlist or a clip
  listing, to check the grant; an ID it has never listed is `404`. A row that nobody has listed for
  seven days is removed when a session opens.
- **Segment times.** The coverage answer from storage lists each segment of a recorded interval with
  its start and length (`segments`). The playlist takes the duration and the program date time of
  each segment from them. A storage node that does not send `segments` gets the older estimate: the
  interval is divided evenly across its media IDs. That split is exact for equal segments and off by
  up to a few seconds at the end of a run. Playback is unaffected either way, since the media carries
  its own timestamps.
- **Audio runs.** A browser source cannot switch track sets inside one playlist, and a segment whose
  audio stops before its picture stalls playback. A playlist therefore covers one run of consecutive
  segments of one audio class: complete audio (`audio_complete` true, or the field missing, as older
  nodes answer), played as stored with byte ranges; or video only (`audio_complete` false, or null when
  the segment has no audio track). A video-only segment is served through `GET /media/{id}/video/init`
  (its initialization part with the audio track removed) and `GET /media/{id}/video` (its fragments,
  with the audio fragment of each moof removed, streamed; `Range` is ignored). A video-only run declares
  no `mp4a`. When segments of the window follow the run, the playlist ends with
  `#EXT-X-PICKET-NEXT:<ISO 8601 UTC>` before `EXT-X-ENDLIST`, the start of the first of them; a client
  requests the next playlist from that time. The playlist lists only the run.
- **Storage node failures.** Each route that calls the storage node reports a failure with one code:
  - `503` `node_unreachable`: the connection was refused, so the node received nothing. Retry in 5 seconds.
  - `504` `node_timeout`: the node did not answer in time. It may still have applied the request, so check
    the camera before you retry.
  - `503` `node_untrusted`: the node did not prove its identity, so the hub ignored its answer. An
    administrator checks the node's certificate and its node ID.
  - `409` `node_conflict`: the node refused the change because it conflicts with its current state. Reload
    and try again.
  - `502` `node_error`: the node reported an error or sent an answer the hub cannot read. Check the node's log.
    A connection the node drops after it was made gives this code too. The node may have applied the
    request, so check the camera before you retry.

  Where a route passes on a code the node defines for a refusal, such as `ptz_unavailable` or
  `port_required`, the hub sends that code instead.
- **Camera management.** `POST /cameras`, `PATCH /cameras/{id}`, `PUT /cameras/{id}/credentials`,
  `POST /cameras/probe`, `POST /cameras/discover` and `POST /cameras/test` need the admin role and call
  the storage node's camera routes over mTLS. All of them except `PATCH` also need a recent sign-in.
  `PATCH` needs one only when it changes `address`, `vendor`, `verify` or the login (`username`, `password`
  or `use_login_of`); a change to the name, group, profile or `ptz_profile` does not. Without it the answer is
  `403` `recent_sign_in_required`. `ptz_profile` (`standard` or `timed-step-ptz`) is forwarded to the node.
  `POST /cameras/discover` takes `{"address"}`, a host or `host:port`, and returns the node's open ports
  for that one host (the fixed list the node tries, no range scan; no login is sent). Probe, discover
  and test each write an audit row (`camera.probe`, `camera.discover`, `camera.test`) with the camera,
  or the address when no camera is named, as the target. The hub passes a
  bare host (no port) to the node unchanged, so the node refuses it with `port_required` on create and
  PATCH; probe with a bare host finds the ONVIF port first and returns it in `discovery`. A login in the body is
  forwarded once and never stored, logged, audited or returned; `use_login_of` names another camera
  whose login the node reuses. The hub stores only ID, name, group, storage node and the reported 24/7
  profile (`main` or `sub`) in its `cameras` table; the camera list is the configured cameras plus
  these. `DELETE /cameras/{id}?keep_footage=true` (admin, recent sign-in, audited) removes the camera
  on the storage node, which keeps its footage under retention, then drops the camera's row, grants and
  live stream here. A node that does not answer gives `207` with `status: failed` and changes nothing.
  `keep_footage=false` is `422 footage_removal_unsupported`. A camera in the hub's own `[[cameras]]`
  is `409 camera_configured`; the node's `defined_by_main_file` and `defined_by_operator` pass through
  as 409. The contract's "removing" state is not built: a failed removal is repeated by the admin.
- **PTZ**. `POST /cameras/{id}/ptz` (`move`, `stop`, `recall_preset`), `GET /cameras/{id}/presets`,
  `POST /cameras/{id}/presets` (save the current position) and `DELETE /cameras/{id}/presets/{preset_id}`
  need the `ptz` grant (admins hold it): a camera the caller cannot see is
  `404`, a visible one without the grant `403`. The hub holds no camera login and never contacts a
  camera; it forwards the command to the storage node over mutual TLS, which probes the camera over
  ONVIF and bounds every move. A vision node would come first, but the hub knows none yet. The node's
  refusals keep their code: `409` `ptz_unsupported`, `zoom_unsupported`, `presets_unsupported`,
  `ptz_busy`, `presets_full` (a save would exceed 256 presets), and the lease codes `ptz_control_expired`, `ptz_control_superseded` and `stale_ptz_command`; `404` `preset_not_found`; `503` `ptz_unavailable` (the control connection is down, with `Retry-After`) or `node_unreachable`. `capabilities` (`ptz`, `zoom`, `presets`) in camera bodies come from the node's
  camera list, cached for 10 seconds. After a failed refresh the last list is kept for 60 seconds, then
  the capabilities read false. Commands are limited to 10
  per second and 100 per minute per user and camera (`429`, `Retry-After`). `POST /cameras/{id}/ptz/control`
  grants one browser session control of that camera for 30 seconds. Taking control sends a stop first.
  The controller holds the camera for 15 seconds after its last command: another user of the same or a
  lower rank gets `409` `ptz_control_held` with `Retry-After`, an admin takes a camera held by a viewer at
  once, and the same user may take it from another tab. A node that does not answer a command within
  20 seconds is `504` `node_timeout`, so it cannot keep the camera's command queue waiting.
  Commands carry a lease and increasing sequence; the hub and node reject commands from replaced leases
  and delayed lower sequences. `ptz.move` is audited once per movement start: a move that arrives before
  the previous one would have ended continues it and writes no row; `ptz.stop` and `ptz.preset` are audited each time,
  and a save or removal of a preset as `ptz.preset_create` or `ptz.preset_delete`. The row of an accepted
  move, stop or recall is written after the answer, so a slow disk does not delay the next command. Saves and
  removals share the move rate limit. Each PTZ call writes one INFO line to the hub log; see the
  [operator guide](../../docs/operator-guide.md#ptz).
- **Manual capture** (contract 0.9.0, not yet released). `POST`, `GET` and `DELETE /cameras/{id}/capture`
  start, read and stop the camera's manual recording for a user with the live grant. The hub sets the
  deadline from `duration_seconds` (5 to 28800; the instance `default_duration_seconds` when the request
  omits it) and relays the session to the storage node, which owns it and writes the parts (the instance
  `default_part_seconds` each, 15 minutes unless an admin changed it, main profile). A start while a session is active returns that
  session with `200`. A start the node accepts returns `201`. The hub does not pass the node's status
  through, so a repeated `request_id` that the node answers with `200` still gets `201`.
  `GET /cameras/{id}/clips` lists the camera's clips and manual parts from the node. Each clip carries
  `recorded_by`, an object with `kind` and, for `user`, `name`: `user` is the account that started a
  manual recording (recorded from this version on; a manual part made earlier, whose starter is not known,
  has `unknown`), `vision` is a motion or object clip, and `system` is any other clip. The live grant lists
  the clips of the last 24 hours and plays each until 24 hours after it ends. The archive grant lists and
  plays all of them, and an admin holds both. Listing a clip teaches the hub its camera, so
  `GET /media/{clip_id}` plays the clips of the last listing (404 for one it has not listed, for a camera
  the caller cannot see, or, with only the live grant, for one that ended more than 24 hours ago). Each
  start and stop is audited.

- **Exports.** `POST /exports` joins the recordings of a camera between two times into one MP4 file. It needs
  the `export` grant on the camera, and an admin holds it on every camera. One job runs at a time, oldest
  first. The hub copies the segments from the storage node to its own disk and joins them with FFmpeg. The
  picture is not transcoded. Recording gaps are skipped, so the file can be shorter than the range. When only
  some segments have complete sound, the others are silent; when none has, the file has no audio track.
  - `[exports]` sets `directory` (`exports` inside `data_dir`), `quota_bytes` (10 GiB), `max_range_seconds`
    (3600) and `retention_seconds` (86400, one day). Under the systemd unit, a directory outside the
    state directory needs its own `ReadWritePaths`.
  - The quota counts finished files and the expected size of waiting jobs. While a job runs, its copies of the
    segments take about as much space again, so a job is refused (`409` `export_no_space`) unless twice its
    size plus 2 GiB is free.
  - `failure_code` is `source_expired` (footage removed), `storage_unavailable`, `no_space`, `interrupted`
    (the hub stopped during the job) or `export_failed`. Waiting jobs survive a restart.
  - Exported files are not part of a hub backup.

- **Events.** `POST /cameras/{camera_id}/events` marks a moment or a range of up to 24 hours on a camera, with
  a label, a severity (`alert` or `detection`) and an optional description. The hub keeps these events in its own
  database, so they work while the storage node is down and are part of a hub backup.
  - `review` on the camera creates, edits, deletes and reviews events. `view_archive` or `review` lists and reads them.
    An admin holds both on every camera.
  - Whether an event is reviewed is kept per user. Creating, editing and deleting an event is audited.
  - `footage.state` is `unknown`: the hub does not look up whether the recording still exists. `retain` is recorded
    and shown, and does not hold the footage yet.

- **Web.** `web_dist` is served at `/` with a fallback to `index.html` for page routes. Every response
  carries a strict content security policy (`script-src 'self'`; inline style attributes only).

Differences from contract 0.9.0:

- The cookie is named `__Host-picket-session` when `session.secure_cookie` is true (the default); without it, `picket_session`.
- Live sessions are not a WebSocket. The hub serves the low-latency stream at `connect_path` followed by
  `/live.mp4`, and HLS at `playlist_path`. `/live` responses carry both paths.
- The JSON playlist is not paged and carries `gaps`. `allow_cached` on coverage is accepted and ignored.
- The roles are `admin` and `viewer`, one per user; `operator` answers `422` `unsupported_role`.
  Grants hold `view_live`, `view_archive`, `ptz`, `export` and `review`, and name
  a known camera (`422` `unknown_camera`).
- The accent is checked at 3:1 against the page and card colors of the three built-in themes, not
  4.5:1. No color can reach 4.5:1 on all six at once (it needs a luminance of at least 0.22 against the
  dark card and at most 0.17 against the light one), so the contract rule would refuse every accent.
  The label on the accent and every palette pair keep 4.5:1. The reported ratios can therefore be
  below the 4.5 the schema allows for `accent.contrast`.
- The contract uses `PUT` for `/settings/appearance` and `/me/settings`; the hub follows it.
- A node the hub has never reached shows the all-zero instance ID and fingerprint, because the
  contract requires both. Once seen, both are recorded as last observed and not pinned, so a renewed
  certificate does not lock the node out. Identity stays the URI name in the certificate.
- `GET /health/overview` is admin only, because the role `operator` does not exist yet. The hub raises
  no alert of its own, so `open_alerts` is the count the node reports. The health snapshot has no
  total disk size or retention figures because the node does not report them.
- Adding a camera with `vision` set reports the vision node as `refused` `not_supported`, so the
  answer is `207` `partial`.

## Test

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-dev.lock
.venv/bin/python -m pytest -q
```

The suite uses real HTTP through the ASGI app, real Argon2 and SQLite, FFmpeg against a synthetic RTSP
camera, and a stub storage node over real mutual TLS (certificates from openssl). Tests skip when
FFmpeg or openssl is missing, unless `PICKET_REQUIRE_FFMPEG=1` or `PICKET_REQUIRE_OPENSSL=1` is set.
The component check `ci/check` stops before the suite when FFmpeg, ffprobe or openssl is
missing, then runs the commands above.

Dependencies are pinned with hashes. Regenerate after changing `pyproject.toml`:

```sh
pip-compile --generate-hashes --strip-extras -o requirements.lock pyproject.toml
pip-compile --generate-hashes --extra dev -o requirements-dev.lock pyproject.toml
```

## License

AGPL-3.0-or-later. See [LICENSE](../../LICENSE).
