# Changelog

## Contents

- [Unreleased](#unreleased)
  - [Added](#added)
  - [Changed](#changed)
  - [Removed](#removed)
- [0.8.0 - 2026-11-15](#080---2026-11-15)
  - [Added](#added-1)
  - [Changed](#changed-1)
- [0.7.0 - 2026-11-15](#070---2026-11-15)
  - [Added](#added-2)
  - [Changed](#changed-2)
- [0.6.0 - 2026-11-15](#060---2026-11-15)
  - [Added](#added-3)
  - [Changed](#changed-3)
  - [Notes for operators](#notes-for-operators)
- [0.5.0 - 2026-11-15](#050---2026-11-15)
  - [Added](#added-4)
  - [Notes for operators](#notes-for-operators-1)
- [0.4.0 - 2026-11-14](#040---2026-11-14)
  - [Added](#added-5)
  - [Notes for operators](#notes-for-operators-2)
- [0.3.0 - 2026-11-14](#030---2026-11-14)
  - [Added](#added-6)
  - [Notes for operators](#notes-for-operators-3)
- [0.2.0 - 2026-11-14](#020---2026-11-14)
  - [Added](#added-7)
  - [Notes for operators](#notes-for-operators-4)
- [0.1.0 - 2026-11-13](#010---2026-11-13)
  - [Added](#added-8)
  - [Notes for operators](#notes-for-operators-5)

All notable changes to these contracts. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) for the contract as a
whole; each schema also carries its major version in its `$id`.

## [Unreleased]

### Added

- Hub OpenAPI: `footage.state` of an event can be `unknown`, when the hub did not look the footage up.
  `POST /cameras/{camera_id}/events` states its limits and answers 409 for an ID used on another camera.
- Hub OpenAPI: `DELETE /events/{event_id}` deletes a manual event. The footage stays.
- Vision camera `profile` is optional. It defaults to `sub` for fallback-only cameras and `main` otherwise; explicit values win. Sub capture combines sub-profile video with main-profile mono 48 kHz AAC when available and continues video-only while sound is absent, retrying audio after five minutes and then less often. Storage accepts `main`, `sub` and legacy `secondary` on segment ingest; Vision health reports the selected fallback profile and audio state.
- Hub OpenAPI: `GET /exports/{export_id}/download` answers a `Range` header with 206. `POST /exports` names
  the refusals `export_no_space` (409) and `no_footage` (404), and says that recording gaps are not filled.
- Dual-profile live sessions: `POST /cameras/{camera_id}/live` accepts `profile_preference` (`auto`, `sd` or `hd`) and returns SD and HD MSE paths on one session. SD also has an HLS compatibility path. `POST /live-sessions/{session_id}/upgrade` wakes the shared HD pool; session reads renew the session and report its state. `GET /live-pools` reports per-camera state to administrators, and `GET`/`PUT /settings/live` stores the HD idle timeout (3 hours by default, 0 means never). Both profiles use AAC audio at 48 kHz mono. A new viewer starts from the cached latest GOP when one is available.
- Storage live relay accepts `profile=sd|hd`; absent keeps the HD profile for older hub clients. The SD live profile takes video from the sub stream and AAC audio from the main stream.
- The default `restream.live_relays` capacity is 12, enough for four cameras with SD MSE, HD MSE and SD HLS readers active at once. Increase it for a larger simultaneous live grid; the maximum remains 32.

- Account avatars: `GET`, `PUT` and `DELETE /me/avatar` hold the signed-in user's uploaded picture (a square
  WebP or JPEG, at most 512 px and 256 KB; 415, 422 and 413 refuse the others), and `GET /users/{user_id}/avatar`
  returns it to an administrator. `UserSettings.avatar` (optional in writes, null by default) is the avatar: null
  for the default generated design, `generated:<style>:<seed>` for a chosen design (style `mosaic`, `shapes`,
  `rings` or `orb`), or `image` for the uploaded picture, which needs one stored (422 `avatar_missing` otherwise).
  A design or a removal deletes the stored picture.
- Hub layout: `Layout` (`classic`, `workspace` or `wall`). `Appearance.default_layout` and its write field
  (default `classic`) set the instance layout; `UserSettings.layout` (null follows the instance) is the
  user's choice. Both are optional in writes, and an omitted value keeps the stored one. `locked` covers
  layout too: `PUT /me/settings` refuses a layout with 403 `appearance_locked` while the instance is
  locked. `camera_layout` is unchanged and can always be set.
- Storage OpenAPI, hub OpenAPI and the storage configuration schema: an optional camera setting
  `ptz_profile` (`PtzProfile`: `standard` or `timed-step-ptz`) names the PTZ behavior of a camera.
  `standard` is the default when the setting is absent. Storage `Camera` returns it, `CameraCreate`,
  `CameraPatch`, `CameraTarget` and the `[[camera]]` configuration table accept it, and the hub's
  `PATCH /cameras/{camera_id}` forwards it. `vendor` stays a free-form label and no longer selects any
  behavior.
- Hub density: `Density` (`comfortable` or `compact`). `Appearance.default_density` and its
  write field (default `comfortable`) set the instance density; `UserSettings.density` (null follows the
  instance) is the user's choice. Both are optional in writes, and an omitted value keeps the stored one.
  `locked` covers density too: `PUT /me/settings` refuses a density with 403 `appearance_locked` while the
  instance is locked.
- Storage OpenAPI and hub role: `PATCH /v1/cameras/{camera}` accepts a login, flat as in
  `PUT .../credentials`: `username` and `password` as a pair, or `use_login_of` naming another
  camera of the node. The hub's `PATCH /cameras/{camera_id}` takes the same fields and forwards
  them once. Write-only, never returned or logged.
- Hub `NodeError` (502 `node_error`) and `NodeTimeout` (504 `node_timeout`) responses, next to the
  existing `NodeUnreachable` (503 `node_unreachable`, `node_untrusted`), on every operation that calls a
  storage node. A 404 `unknown_route` from the node is a 502 `node_error`, not a missing camera.
  Additive: no response body or code of an existing answer changes.
- Hub `UserSettings.language` (`Language`: `en` or `pt-BR`; null follows the instance) and
  `Appearance.default_language` (null follows the browser's language). Both are optional in
  writes; an omitted value keeps the stored one. A value outside the list is a 400
  `invalid_request`.
- Hub `UserNotifySettings.categories` (`NotifyCategories`: `camera_offline`, `recording_stopped`,
  `capture_activity`, `node_health`, `account_pending`) says what the user wants to hear about.
  In a write it is optional (`NotifyCategoriesWrite`); an omitted category keeps its stored value.
  A write with `ntfy.enabled` true is refused with 422 `channel_unavailable` while the hub has no
  ntfy server.
- Hub `Motion.follow_system` (`brand`, `recording`, `interface`, all false by default) and
  `MotionOverride.follow_system` (boolean or null) decide whether the browser's
  `prefers-reduced-motion` request turns off the animation switches a user left unset.
  Both are optional in writes; an omitted value keeps the stored one.
- Hub `Motion.brand_pace` (`calm`, `normal` or `lively`, normal when nothing is stored) sets how
  often the logo eye moves. Calm pauses about 40 seconds between movements on average, normal about
  15 and lively about 7. It is optional in writes; an omitted value keeps the stored one.
- Hub `Appearance` carries `time_zone` (an IANA name, default UTC, refused with 422
  `invalid_settings` when the hub's time zone database does not know it) and `capture` with
  `default_part_seconds` (300 to 3600, default 900) and `default_duration_seconds` (5 to 28800,
  default 1800). An omitted value in a write keeps the stored one. `CaptureRequest.duration_seconds`
  is optional; without it the Hub uses the instance default, and it always sends the instance part length.
- Storage OpenAPI 0.9.0 adds PTZ through the storage node, signed emergency identity
  snapshots from the Hub, and an optional source profile for uploaded clips.
- Storage OpenAPI 0.9.0, hub role only: `POST /v1/ptz/{camera}` also takes
  `recall_preset` with a `preset_id`; `GET /v1/ptz/{camera}/capabilities` reports what the
  node's ONVIF probe found (`probed`, `ptz`, `zoom`, `presets`, `max_duration_ms`);
  `GET /v1/ptz/{camera}/presets` lists the camera's presets. Any other role gets 403.
- Preset writes: hub `POST /cameras/{camera_id}/presets` (201) and
  `DELETE /cameras/{camera_id}/presets/{preset_id}` (204) save the camera's current position
  and remove a preset, for users with the ptz grant; the node routes behind them are
  `POST /v1/ptz/{camera}/presets` and `DELETE /v1/ptz/{camera}/presets/{preset}` (hub role only).
  A save that would exceed 256 presets is 409 `presets_full`; a save while the camera moves is 409 `ptz_busy`.
- Storage error codes for PTZ: 409 `ptz_unsupported`, `zoom_unsupported`,
  `presets_unsupported` and `ptz_busy`; 404 `preset_not_found`; 503 `ptz_unavailable`.
  A move ends at its duration, on a stop, on a newer command and at shutdown.
- Hub `POST /cameras/{camera_id}/ptz/control` can answer 409 `ptz_control_held` with
  Retry-After: a controller holds the camera for 15 seconds after its last command against
  users of the same or a lower rank; an admin takes a camera held by a viewer at once.
- Hub `listCameraClips` and `readMedia`: a caller with only `view_live` lists and reads the
  clips that ended within the last 24 hours; `view_archive` (and an admin) reads all of them.
  A clip ID is resolved to its camera once the hub has listed it.
- Hub `listCameraClips` items carry `recorded_by` (`kind`: user, vision, system or unknown, and the
  person's name for a manual recording). Manual recordings are attributed to the account that started them.
- Storage `Camera.capabilities.zoom` (optional), so the camera list carries the probed
  capabilities instead of fixed false values.
- Hub OpenAPI 0.9.0: PTZ move and preset operations target the storage node when no vision
  node is enrolled, and answer 403 without the `ptz` grant and 429 when rate limited.
- Hub PTZ control leases are issued by `POST /cameras/{camera_id}/ptz/control`. Acquiring
  control sends a stop before returning the lease. Hub and storage PTZ command schemas
  require that lease and a strictly increasing sequence.
- Storage `PUT /v1/emergency-identities` accepts a Hub-signed account snapshot over mTLS.
- Hub emergency identity snapshots include generation, issue and expiry times, salted
  scrypt verifiers and per-camera live, archive and PTZ actions.
- Manual capture sessions. Storage OpenAPI, hub role only: `POST`, `GET` and
  `DELETE /v1/capture/{camera}` start, read and stop the camera's session. `CaptureStart`
  carries `request_id`, the `deadline` set by the Hub and `part_seconds` (300 to 3600).
  `CaptureSession` carries the state, the actual and requested profile, `fallback_reason`,
  `stop_reason` and the parts. A repeated `request_id` returns the same session with 200; a new
  session returns 201. `GET /v1/clips` lists clips and clip parts of a camera by category and
  time, with the cursor of the other listings; a manual part carries its `capture_session_id`
  and `part_index`.
- Hub OpenAPI: `POST`, `GET` and `DELETE /cameras/{camera_id}/capture` and
  `GET /cameras/{camera_id}/clips`, for users with the live grant. `CaptureRequest` takes a
  `duration_seconds` from 5 to 28800. The default length and the part interval are node
  settings; this version fixes their bounds only.
- Segment sidecar, format 1, additive: a clip may carry `category` (motion, object, manual or
  segment) and a `capture` block with the manual session, part index, requested profile and
  fallback reason. Continuous segments may not carry either. Uploads that omit them stay valid.
- Error codes: `capture_not_active` (404), `capture_source_unavailable` (503),
  `capture_grant_required` (403) and `capture_duration_out_of_range` (400).
- Storage clip uploads may declare the actual source profile (`main` or `sub`);
  existing producers default to `main`. Vision clip metadata and storage sidecars
  accept either profile.
- Storage OpenAPI 0.9.0, hub role only: `POST /v1/cameras/discover` reports which of a
  fixed table of eight ports on one address are open, and which one answers ONVIF. It
  sends no credential and scans no address range. `CameraDiscovery` and
  `CameraDiscoveryPort` describe the result.
- Storage `POST /v1/cameras/probe` with a bare host runs that discovery first. The
  result carries a nullable `discovery` field, and with no ONVIF port the answer is
  422 `onvif_port_not_found`. An address with a port is probed as before, with
  `discovery` null.
- Hub OpenAPI 0.9.0: `POST /cameras/discover` for admins with a recent sign-in, passing
  the address to the storage node. The hub probe result carries the same `discovery`
  field. A discovery result repeats the address the admin sent, the one exception to the
  hub's rule that no response carries a camera address.
- Schemas `storage/camera-discovery` and `storage/error`, with valid and invalid fixtures
  for the discovery result and for the error bodies `port_required` and
  `onvif_port_not_found`.
- Hub OpenAPI 0.9.0 animation switches. `Appearance.motion` (schema `Motion`) holds the
  master switch, the categories `brand`, `recording` and `interface`, the logo-eye actions
  `glance`, `blink` and `pupil`, and `users_may_change`; all default to true, and a stored
  document without it reads as every switch on. `UserSettings.motion` (schema
  `MotionOverride`, nullable, each field nullable) holds a user's overrides; null follows
  the instance. An omitted `motion` in `PUT /settings/appearance` or `PUT /me/settings`
  keeps the stored value. Schema `hub/appearance` gains the optional `motion`, with valid
  and invalid fixtures.
- Coverage `Interval` (hub and storage OpenAPI) gains the optional `segments` array of
  `IntervalSegment` (`media_id`, `start_utc`, `duration_ms`) for each media ID of a recorded
  interval. It lists the real start and length of the segments that overlap the requested
  window. Answers without it stay valid, and readers keep the equal-division estimate for them.
  The storage node no longer lists in `media_ids` the neighbours that lie outside the window.

- Hub OpenAPI 0.9.0: `LiveSession` gains the optional `playlist_path`, the path of the session's HLS
  playlist (`/api/v1/live-sessions/{session_id}/index.m3u8`). The hub sends it with every live session.
- Hub OpenAPI 0.9.0 declares `GET /live-sessions/{session_id}/{name}`. The name `live.mp4` returns the
  session's fragmented MP4 stream. Any other name returns a file of the HLS playlist. Only the session's
  user or an administrator may read it.

- The hub test suite compares the hub's route list with this document. A route the hub serves that this
  document does not declare fails the test unless the route is listed as internal.
- Hub OpenAPI: the routes that remove access (`PATCH` and `DELETE /users/{user_id}`, `approve`,
  `reject`, `DELETE /users/{user_id}/sessions`, `PUT /users/{user_id}/grants`) can answer 503
  `journal_unavailable`. The change is refused and the database is unchanged. `DELETE /cameras/{camera_id}`
  answers 207 with status `partial` when the storage node removed the camera but the access journal
  cannot record the grant revocations; repeating the request finishes the removal.
- Hub OpenAPI: `POST /users/{user_id}/password-reset` and `PUT /me/password` can answer 503
  `journal_unavailable`. The password is unchanged, and the change is recorded so a restored backup keeps it.
- Hub OpenAPI: `GET /media/{media_id}/video/init` and `GET /media/{media_id}/video`. A video-only playlist
  run (segments with no audio track, or with incomplete audio) names the video init as its EXT-X-MAP and
  the video route as its media. The route streams the fragments with the audio fragments removed. It is
  not byte-range addressable; a Range header is ignored. Additive: no existing route changes.
- Hub OpenAPI: the playlist of `GET /cameras/{camera_id}/playlist` plays one audio run, the consecutive
  segments of one class (complete audio, or video only). When segments of the window follow the run, it
  ends with `#EXT-X-PICKET-NEXT:<ISO 8601 UTC>`, the start of the first of them. The tag is a hub extension
  and is absent when the run reaches the end of the window. Complete-audio runs are unchanged. Additive.
- Storage OpenAPI and hub OpenAPI: `IntervalSegment.audio_complete` (boolean or null). Null when the
  segment has no audio track; true when the audio covers the picture with no gap or shortfall longer than
  0.5 s; false when the track falls short or is not measured yet. Absent in answers of older nodes, which
  clients read as true. Additive.
- Hub OpenAPI: `Camera` carries `ptz_profile` for admins, the PTZ profile the storage node stores for
  the camera, when the node reports one. Additive.

### Changed

- Vision configuration: `motion.enabled` of a camera defaults to `false`.
- `timed-step-ptz` (`PtzProfile`) now describes a camera that turns in fixed steps: the node sends one step per
  400 ms of `duration_ms` (two at most), sends no stop, and adds steps after a change of tilt direction. No field changes.
- Hub OpenAPI: `PATCH /cameras/{camera_id}` that changes the login (`username`, `password` or
  `use_login_of`) needs a recent sign-in, as a change to `address`, `vendor` or `verify` already did.
  Otherwise the answer is 403 `recent_sign_in_required`.
- Hub OpenAPI: a camera login in create, probe, test, credentials and patch must have a username of
  1 to 128 characters without ":" or a line break, and a password of 1 to 256 characters without a
  line break. Other values are refused with 400 `invalid_request`, as the storage node refuses them.
- Storage OpenAPI and hub role: `PATCH /v1/cameras/{camera}` refuses an address whose host
  differs from the stored one (compared case-insensitively) with 422 `login_required` unless
  the request carries a login. The stored login used to be reused on the new host. A port or
  path change keeps the stored login.
- Storage and hub OpenAPI: a camera the node's controller has no PTZ for answers 409 `ptz_unsupported`
  without `Retry-After`, the same answer as a probe that found no PTZ. It answered 503 `ptz_unavailable`
  with `Retry-After`. The 503 stays for a camera whose control connection is down.
- Storage `replaceEmergencyIdentities` description: a snapshot stays in force only until it expires, so a
  verifier from before a hub restore works on the node until a newer snapshot arrives. Description only.
- Storage OpenAPI: a route the node does not serve answers 404 `unknown_route`. It answered `not_found`,
  the code of a camera the node does not have. The `Error` example list names `unknown_route`.
- Hub OpenAPI: the camera probe answer's `suggested` object names its second profile `sub`
  (it was `secondary`), matching `main`. Requests still accept `primary` and `secondary`
  as aliases of `main` and `sub`.
- Storage OpenAPI 0.9.0 and hub role: `POST /v1/cameras` and `PATCH /v1/cameras/{camera}`
  refuse a bare host (an address without a port) with 400 `port_required`. A bare host
  used to be saved with a default port, so a camera on another port looked offline. An
  address with a port is unchanged, and existing cameras are not touched.
- Vision OpenAPI `PtzCommand` requires `lease_id` and `sequence`, so a command without
  them no longer validates.

### Removed

- Vision OpenAPI: the live relay operations (`POST /v1/cameras/{camera}/live`, and `GET`, `PUT` and
  `DELETE` on `/v1/live-sessions/{session}`) and their `LiveSession` and `LiveSessionRequest`
  schemas. The vision node never implemented them and no code calls them; the video comes from the
  storage node's live relay. The vision document stays at version 0.3.0 in this unreleased set.
- Hub `UserNotifySettings.browser.system_notification`. Whether a browser shows notifications is
  chosen on each device, because the permission belongs to the browser.

### Fixed

- Hub OpenAPI: the live session routes describe the flow the hub runs. `GET /live-sessions/{session_id}`
  returns the session as JSON (200) and is no longer a WebSocket upgrade. The video is read from
  `GET /live-sessions/{session_id}/live.mp4` (fragmented MP4 for Media Source Extensions) and the HLS
  playlist from `.../index.m3u8`. The live routes no longer list vision node calls the hub does not
  make; the video comes from the storage node.

## [0.8.0] - 2026-11-15

Live view from a remote storage node and camera removal. Requests and
responses only gain routes, optional fields and one optional configuration key.

### Added

- Storage OpenAPI 0.8.0, hub role only: `GET /v1/cameras/{camera}/live` relays the
  camera's restreamer stream as an unbounded `video/mp4` over the node's mutual-TLS
  listener, so the hub needs no credential and no shared host. Errors: 404 for an
  unknown camera, 503 `live_disabled`, `live_busy` or `live_unavailable`.
- Storage `DELETE /v1/cameras/{camera}` removes the managed entry, stops the recorder,
  deletes the camera's own credential file and keeps recorded media under retention
  (`CameraRemoved`). A camera from the main file is 409 `defined_by_main_file`; an
  operator pin is 409 `defined_by_operator`.
- Storage configuration: `restream.live_relays` (0 to 32, default 4) bounds the relays
  and 0 switches them off. Fixtures: two valid, two invalid.
- Hub OpenAPI 0.8.0: `DELETE /cameras/{camera_id}` answers 207 when the node did not
  remove the camera, and 409 and 422 for the refusals below. The route and its required
  `keep_footage` query were already in the document, marked planned on the node side.
  `keep_footage=false` is 422 `footage_removal_unsupported` until media deletion with a
  camera exists. A camera that the hub's own configuration defines is 409
  `camera_configured`.

### Changed

- `CameraApplied.applied.restreamer_restarted` is false when the node changed the
  restreamer's streams through its control API, which no longer drops the other
  cameras (the field is unchanged; only its meaning is narrower).
- Hub `createLiveSession` and `getStill` list the storage live relay in `x-node-call`
  and say where the video comes from.

## [0.7.0] - 2026-11-15

Camera management through the storage node. Requests only gain optional
fields or relax a required one; responses only gain fields. The storage camera
profile now reads `main` or `sub`, see Changed.

### Added

- Storage OpenAPI 0.7.0, hub role only: `POST /v1/cameras` (create, apply, verify),
  `PATCH /v1/cameras/{camera}`, `PUT /v1/cameras/{camera}/credentials`,
  `POST /v1/cameras/probe` (ONVIF profiles and PTZ, no stream) and
  `POST /v1/cameras/test` (loopback restreamer for a configured camera, one direct
  session for an address). A login is `username` and `password`, or `use_login_of`
  naming another camera on the node, which the node resolves. Writes answer
  `CameraApplied` (`changed`, `recorder_restarted`, `restreamer_restarted`,
  `verified`, `effective: new_segments`). A failed stream test after applying is 422
  `stream_test_failed` with `rolled_back: true`. Conflicts are 409 `camera_exists`,
  `defined_by_operator`, `change_in_progress`, `probe_in_progress` or
  `session_budget`.
- Storage `Camera` gains `vendor`, `managed` and `credential_set`. No response
  carries an address or a credential.
- Hub OpenAPI 0.7.0: `CameraConnection` and `CameraCredentials` take `use_login_of`
  in place of `username` and `password`. `CameraCreate.storage` takes `profile`
  (default `sub`) and `profile_token` becomes optional; `vision` becomes optional for
  storage-only installs; `verify` added. `PATCH /cameras/{camera_id}` takes
  `storage_profile`, `address`, `vendor` and `verify` and calls
  `storage PATCH /v1/cameras/{camera}`. `CameraTestRequest` and `CameraProbeRequest`
  take `camera_id` for a saved camera; the test's `profile_token` becomes optional
  and `profile` is added. `Camera` gains `storage_profile` for admins.
- Storage configuration fixtures for `main`/`sub` profiles and an unknown profile.

### Changed

- Storage configuration and API: `main` and `sub` are the canonical profile names;
  `primary` and `secondary` stay accepted as aliases. Nodes report the canonical
  name, so a consumer of `GET /v1/cameras` must accept all four values.
- The hub's storage node calls for camera create, probe, test and credentials are no
  longer marked planned.

## [0.6.0] - 2026-11-15

Accounts, first-run setup and sign-up in the hub API. Responses only gain fields. Two
request rules are stricter, see Changed.

### Added

- Hub OpenAPI 0.6.0: `GET /setup/state` (no session) says whether setup is open and
  whether sign-up is offered. `POST /setup/admin` (no session) creates the first admin
  with the one-time setup token the hub writes to its data directory, signs them in and
  answers 409 `setup_complete` once any user exists. A wrong token is 403
  `setup_token_invalid`.
- `POST /signup` (no session) asks for an account. It always answers 202
  `{"status": "pending_approval"}`, so it does not reveal whether a name or e-mail is
  taken. It creates a pending viewer with no grants; 403 `registration_disabled` when
  sign-up is off or setup is still open; 429 when throttled.
- `POST /users/{user_id}/approve` (roles and grants) and `POST /users/{user_id}/reject`
  for pending accounts, 409 `not_pending` otherwise.
- `GET` and `PUT /settings/registration`: `approval` (default) or `disabled`.
- User: `email`, `email_verified` (always false for now), `status`
  (`active|pending|disabled`) and `updated_utc`. `enabled` stays and equals
  `status == active`. `GET /users` takes a `status` filter. `PATCH /users/{id}` takes
  `email` and `status`.
- Schemas `NewUserName`, `Email`, `UserStatus`, `Registration`, `SetupState`,
  `SetupAdmin`, `SignUpRequest`, `SignUpAccepted`, `UserApproval`,
  `RegistrationSetting`. Audit action examples for setup, sign-up, approval and the
  registration setting.

### Changed

- `POST /users` requires `email`, and new user names are 3 to 32 characters
  (`NewUserName`). Existing accounts keep their names.
- Pending and disabled accounts get the same 401 at sign-in as a wrong password.
  The last active admin cannot be deleted, demoted or disabled (409 `last_admin`).

### Notes for operators

- No operator action is required. The setup token file appears only on a hub with no
  users.

## [0.5.0] - 2026-11-15

All changes are additive. Every 0.4.0 valid fixture stays valid.

### Added

- Vision configuration: optional `storage.node_id`, the storage node's ID, which the
  node compares with the URI name `urn:picket:node:storage:<node_id>` of the
  storage certificate. The node refuses to start its upload client without it. The
  recording `mode` states its default, `motion`.
- Storage configuration: optional `listen.public_origin` (an https origin) and per
  camera optional `main_path` and `sub_path` (RTSP paths with no host and no `..`),
  as the storage node already reads them. The description states that the node has
  no recording-mode setting and keeps all continuous footage until retention.
- Storage OpenAPI 0.5.0: `GET /v1/media/{id}` is specified for the role hub with a
  single Range (206, suffix and open ranges, 416 with `Content-Range: bytes */n`),
  `Accept-Ranges`, `video/mp4`, an ETag from the sidecar SHA-256 and `If-None-Match`
  (304), 403 for other roles and 404 for unknown or removed items (it replaces the
  410 of 0.4.0). `POST /v1/activity` states the vision-only role (403), the temporary
  `unknown_camera` answer and the rules for refusing a report, as the vision outbox
  client already behaves.
- Hub OpenAPI 0.5.0: `GET /cameras/{camera_id}/playlist` answers an HLS VOD playlist
  (`application/vnd.apple.mpegurl`) over fragmented MP4, one discontinuity, map and
  byte range per segment, and keeps the JSON form for `Accept: application/json`.
  `GET /media/{media_id}` states the `video/mp4` Range relay.
- README: the certificate identity rule, stated once for every component.
- Fixtures for the new configuration fields, with invalid cases for a host in a
  camera path, a `..` segment, an `http` origin and a malformed storage node ID.

### Notes for operators

- No operator action is required. A vision node that already sets `storage.node_id`
  now validates against the schema.

## [0.4.0] - 2026-11-14

All changes are additive. Every 0.3.0 valid fixture stays valid.

### Added

- OpenAPI 3.1 description of the hub API for the browser
  (`openapi/hub.openapi.yaml`, version 0.4.0, base path `/api/v1`): sign-in, sign-out
  and recent-sign-in, session cookie with CSRF token and Origin check, TOTP enrolment
  and verification, password change, users, roles, camera grants, audit query, setup
  checklist, node registry with enrollment by fingerprint, role and instance, node
  health, node settings pass-through with the node schemas and the generation check,
  node alert channels with write-only secrets, metrics and redacted logs, health
  overview, cameras with groups, the add flow (probe, per-node stream test, apply with
  a result per node), write-only credentials, removal with an explicit footage choice,
  stills, live sessions with a grant recheck every 30 seconds, PTZ and presets, archive
  coverage, motion lane, playlist and byte-range media, events, review items, manual
  events, exports with quota, hub notification channels, per-user notification
  settings with ntfy topic rotation, per-user preferences, instance appearance with
  contrast refusal, health and about. Each operation declares `x-access` (role, grant,
  recent sign-in) and `x-node-call` (the node routes it uses).
- Event shape with `sub_label` and its score, `attributes` with score and box,
  `description`, `retain`, `false_positive`, a `source` of detector, motion or manual,
  and review items that group the objects of one camera with the severity alert or
  detection.
- Hub configuration schema, version 1 (`urn:picket:contracts:hub:configuration:1`)
  and appearance schema, version 1 (`urn:picket:contracts:hub:appearance:1`), with
  valid and invalid fixtures.
- Storage OpenAPI 0.4.0: `POST /v1/activity` takes motion, object and event windows per
  camera, with a revision per window, so storage can apply the recording mode to the
  footage it holds.
- The checker verifies the access declarations of every hub operation and that its
  node routes exist in the node documents; tests compare the identifiers, error model,
  pagination, health, coverage and settings schemas across the three documents, check
  that secret fields are write-only, and validate example bodies.

### Notes for operators

- No operator action is required. Existing storage and vision documents and schemas
  are unchanged apart from the new storage route.

## [0.3.0] - 2026-11-14

All changes are additive. Every 0.2.0 valid fixture stays valid.

### Added

- Vision node configuration schema, version 1
  (`urn:picket:contracts:vision:configuration:1`): node identity, listen,
  storage and hub peers, cameras on the main profile with restreamer source and
  credential name, recording modes with pre and post capture, motion sensitivity,
  minimum area and masks, zones, object filters, detection budget and model,
  bounded spool and cache with the headroom rule, event rules and notifications.
  Polygons are normalized to the frame. Credentials are file names only.
- Vision clip metadata schema, version 1
  (`urn:picket:contracts:vision:clip-metadata:1`): the fields storage needs to
  ingest a clip, trigger kind, motion score, optional objects and events, and the
  keyframe alignment of the cut.
- OpenAPI 3.1 description of the vision node routes used by the hub
  (`openapi/vision.openapi.yaml`, version 0.3.0): health, camera list, still,
  live relay sessions, PTZ with presets, settings (schema, values, generation
  check), notify, redacted logs and metrics.
- Valid and invalid fixtures for both schemas, and tests of the conventions the
  two OpenAPI documents share.

### Notes for operators

- No operator action is required. Storage and its schemas are unchanged.

## [0.2.0] - 2026-11-14

All changes are additive. Every 0.1.0 valid fixture stays valid.

### Added

- Configuration schema: optional `restream` table with `port` (1 to 65535,
  default 8554) and optional `media.quarantine_max_bytes`.
- Segment sidecar schema: `source.profile` accepts `main`, and `source.origin`
  (`recorder` or `fallback`, absent means `recorder`). `audio_codec` was already
  allowed and now has fixtures.
- OpenAPI: `PUT /v1/segments/{id}` ingests a continuous segment from a fallback
  producer. It returns 201 on first publication, 200 for the same ID and
  checksum, and 409 for the same ID with a different checksum.
- OpenAPI: coverage intervals may carry `source_node_id` and `origin` for media
  that a fallback producer supplied.
- Fixtures for each addition, valid and invalid.

### Notes for operators

- No operator action is required. A storage node that does not set the new
  options behaves as before.

## [0.1.0] - 2026-11-13

### Added

- Storage node configuration schema, version 1 (`urn:picket:contracts:storage:configuration:1`).
- Storage marker schema, version 1, for the state `FORMAT` file and the media
  root's `.picket-media.toml` (`urn:picket:contracts:storage:marker:1`).
- Segment sidecar schema, version 1, for continuous segments and uploaded clips
  (`urn:picket:contracts:storage:segment-sidecar:1`).
- OpenAPI 3.1 description of the storage node routes used by the hub and vision
  nodes (`openapi/storage.openapi.yaml`, version 0.1.0). Emergency browser routes
  are not included; they arrive with M1.6.
- Valid and invalid fixtures for every schema, and a checker that runs in CI.

### Notes for operators

- No operator action is required; this is the first release of the contracts.
