# Operator guide

## Contents

- [Roles](#roles)
- [What each role needs](#what-each-role-needs)
  - [Storage node](#storage-node)
  - [Hub](#hub)
  - [Vision node](#vision-node)
- [Where files live](#where-files-live)
- [First admin of a hub](#first-admin-of-a-hub)
- [Backups](#backups)
  - [Storage node](#storage-node-1)
  - [Hub and vision node](#hub-and-vision-node)
- [Upgrade and rollback](#upgrade-and-rollback)
  - [Steps](#steps)
- [Checking a host](#checking-a-host)
- [Status of the roles](#status-of-the-roles)

This guide is for the administrator of a Picket NVR instance. It describes the roles, what each
one needs, where its files are, how to back it up, and how to upgrade and roll it back.

Installation steps are in [operations.md](operations.md). Daily use of the web interface is in the
[user guide](user-guide.md).

## Roles

An instance has up to three roles. Each role runs on its own host, or several roles share a host.

| Role | What it does |
| --- | --- |
| Storage node | Records each camera around the clock to a media disk. Keeps the media index, applies retention, relays live video and PTZ commands, runs manual capture and serves the emergency viewer. |
| Hub | Serves the web interface and the API under `/api/v1`. Owns accounts, sessions and camera administration. Passes live and recorded media from the storage node to the browser. |
| Vision node | Reads each camera's main stream once through a loopback restreamer and uploads the segments to the storage node. It keeps a spool when the storage node is unreachable. Motion detection is off by default and its results are not shown in the web interface yet. Object detection is not built. |

The deploy tool is not a role. It runs on a host, reads a host descriptor, and installs, upgrades,
backs up and rolls back the storage, vision and hub roles.

Limits of the current release:

- The hub talks to one storage node.
- Several storage nodes or vision nodes with camera assignment are not supported yet.
- Run one recorder for each camera. Do not record the same camera with a second storage node or
  another recorder. The storage node does not detect a second recorder.
- These are not built: one-time codes (TOTP), object detection, a view of detected motion, closed-tab notifications,
  review items, event thumbnails, node enrolment through the hub API, logs and metrics. The hub answers
  `501` for these routes.

## What each role needs

### Storage node

- Python 3.11 or newer, FFmpeg with `ffprobe`, and go2rtc as the restreamer. The deploy tool pins
  go2rtc for `linux/amd64` only.
- `findmnt` from util-linux.
- systemd 252 or newer. Debian 12 and 13, Ubuntu 24.04 and Arch are the validated distributions.
- A media disk or a bind mount of a directory on a disk. The media root must be empty at the first
  apply, apart from `lost+found`. The descriptor refuses system directories such as `/etc`, `/var`
  and `/opt`.
- A certificate from the instance certificate authority, and the shared credential
  `hub-identity-hmac`. The hub needs the same key.
- Camera logins in `/etc/picket/credentials/`. Each camera credential file holds one line,
  `user:password`.

### Hub

- Python 3.11 or newer, FFmpeg with `ffprobe`.
- The Python packages in `apps/hub/requirements.lock`. By default the systemd unit runs
  `/usr/bin/python3`, which must already import them. With `python = "venv"` in the `[hub]` table, the
  deploy tool builds a virtual environment for each release from that lock file, and the host needs
  access to the package index. See [operations.md](operations.md#release-virtual-environments).
- A certificate with the role `hub` from the same certificate authority.
- The shared credential `hub-identity-hmac` in `/etc/picket/credentials/`.
- A TLS-terminating proxy in front of the hub's plain HTTP listener. Set `public_origin` to the exact
  origin the browser uses.
- The web build. Run `npm run build` in `apps/web/` with Node.js 22.22.2 or newer, and point the
  hub's web directory setting at the `dist/` folder.

### Vision node

- Python 3.11 or newer, with `ffmpeg` and `ffprobe` on `PATH`.
- The loopback restreamer, go2rtc by default.
- A certificate for mutual TLS. The storage node's certificate must carry the name
  `urn:picket:node:storage:<node_id>`.
- The credential `vision-tls-key`, which the operator provides.
- The storage node's URL and instance ID in the `[vision]` table of the descriptor.
- Disk space for the spool and the cache. The two directories must not nest.

## Where files live

Paths are the defaults. The host descriptor and the hub configuration decide the rest.

| Role | Configuration | State | Other |
| --- | --- | --- | --- |
| Storage node | `/etc/picket/storage.toml`, drop-ins in `/etc/picket/storage.toml.d/` | `/var/lib/picket/storage`: the media index, the accounts database, the restreamer configuration and its control socket, and `credentials/` | The media root, set by `host.media_root` in the descriptor, holds `continuous/`, `clips/`, `.staging/`, `.quarantine/` and the marker file `.picket-media.toml`. |
| Hub | `/etc/picket/hub.toml` | The `data_dir` set in that file: the SQLite database with accounts, sessions, settings and the audit log. While no user exists, it also holds the setup token file. | The web build directory named by `web_dist`. Logins are in `/etc/picket/credentials/`. |
| Vision node | `/etc/picket/vision.toml` | `/var/lib/picket/vision`: the spool, the cache, and `status.json` | The TLS key is a credential. |
| Deploy tool | The host descriptor, `/etc/picket/host.toml` by default | The deploy state directory and its history | Keep the real descriptor outside the repository. The example is `deploy/examples/storage-host.toml`. |

The hub's example configuration uses a per-user `data_dir`. Set the path you want in your own
`hub.toml`.

The storage node's media root must not sit inside a system directory. Keep the state directory short
enough for its control socket path to fit within 100 bytes. The default `/var/lib/picket/storage` fits.

## First admin of a hub

The first admin is created in the browser. The hub writes a one-time token to `<data_dir>/setup-token`
(mode 0600). The hub logs the path when it starts. Paste the token into the setup page.

You can also create an admin on the host:

```sh
python -m picket_hub.admin --config hub.toml create-user NAME --role admin
```

## Backups

### Storage node

`picket-deploy backup` runs the storage component's backup through the root helper. It refuses
while the unit runs unless you add `--online`.

The archive holds:

- online copies of the state databases, without the media index;
- the configuration file and its drop-ins;
- the clips and segments you named at backup time.

The archive does not hold:

- the rest of the media library. Back up the media disk with your own tools.
- the credentials. Put the camera logins and the TLS key back by hand after a restore.

Follow [Backup and restore](operations.md#backup-and-restore) for the restore commands.
Check recovery in a separate media root with the [coverage and restore drills](operations.md#coverage-and-restore-drills).
The restore drill needs an archive containing at least one selected segment.

### Hub and vision node

`picket-deploy --role hub backup` and `picket-deploy --role vision backup` work as for storage,
and `--online` is safe for the hub: its database is copied with SQLite's online backup.

- The hub archive holds `hub.sqlite3` (accounts, grants, settings, audit log, notification
  settings), the one-time setup token while it exists, the access journal (`access-journal.jsonl`), and the
  configuration. A restore merges the archived journal with the host's copy and replays it, so access removed
  after the backup stays removed and a password changed after the backup keeps its new value.
- The vision archive holds `alerts.json`, the layout marker and the configuration. Clips waiting
  in the spool are not in it: they are uploaded or expire, and a restored node starts with an
  empty spool.
- Neither holds credentials. Put `hub-identity-hmac`, the TLS keys and the camera logins back by
  hand after a restore.

Restore with `picket-deploy --role ROLE restore --archive PATH [--replace]`.

## Upgrade and rollback

The same commands upgrade and roll back every role; add `--role vision` or `--role hub` for those.
Hub and vision have no migration step.

### Steps

1. Set `release_version` (and `release_source`) in the host descriptor to the new release.
2. Run the upgrade:

   ```sh
   picket-deploy upgrade
   ```

   The steps are: checks, stop the unit, back up and verify, install the new release directory, run
   the component's migration, switch `current`, start, and wait for a healthy unit. With
   `python = "venv"`, the install step also builds the new release's virtual environment, which
   needs the package index. The wait is
   `--health-timeout`, 30 seconds by default. Before the unit stops, `deploy.json` holds an
   `upgrading` entry that records whether the unit was running; once the backup is verified, the entry
   also names the backup. A failure at any step restores the backup when the migration had started,
   switches `current` back and restarts the previous release. The new release directory stays
   installed. An existing release directory is reused only while its files still match its
   `.tree-sha256` record; otherwise the upgrade is refused before the unit stops.

3. To roll back to the release before the last upgrade, run:

   ```sh
   picket-deploy rollback --yes
   ```

   The rollback restores the backup taken before the last upgrade and switches back to the previous
   release. State written since the upgrade is discarded. The command refuses without `--yes`, when no
   pre-upgrade backup is recorded, when the link points at neither release of the recorded upgrade, or
   when the previous release directory is gone.

   The storage restore runs against an empty scratch media root. A pre-upgrade archive holds no media,
   so the restore exits 0 without a warning when the credentials it names are still on the host. An archive that carries clips or a media range reports
   `media root missing: clips were not restored` and exits 3, and rollback accepts that as a completed
   restore with a warning.

   If an upgrade stopped before it finished, `upgrade` reports the unfinished upgrade and refuses to
   run again, except in one case. Without a recorded backup no migration ran and the new release directory may exist: a rerun of
   `upgrade` clears the entry, starts the unit again if it was running before the upgrade, and then
   asks for a new run. With a recorded backup, run `picket-deploy rollback --yes` while `current`
   points at either release; it restores the backup and starts the unit if it was running. In any
   other state, check the unit and the data by hand, then remove the `upgrading` entry from
   `deploy.json` in the deploy state directory.

Both commands take the deploy lock and append to the deploy history in the deploy state directory.

## Checking a host

```sh
picket-deploy status
```

The command shows the installed version, the unit state, a summary of `status.json`, and certificates
that expire within 30 days.

## PTZ

The routes, refusal codes and the emergency page's contract are in the
[storage README](../services/storage/README.md#ptz-for-the-hub) and the
[hub README](../apps/hub/README.md). This section covers what an operator sees at run time.

### Limits

- A preset recall makes two camera calls: the camera's preset list, then the recall. Recalls
  from the hub and from the emergency page both do this.
- A move lasts the requested duration, capped at the limit of the camera's PTZ profile. With the
  `timed-step-ptz` profile, a move is one or two fixed steps, about 1.1 s apart. A move that
  arrives before the camera is ready waits for the rest of that time (`settle_ms` shows the wait).
  `interval_ms` shows the spacing wait between two camera calls.
- With the same profile, the first tilt after a change of direction takes about two seconds longer to
  show: the node first sends two steps that only take up the slack in the camera's gears. The node
  forgets the last tilt direction when it restarts, so the first tilt after that can go up to two
  steps too far.
- Volume: the hub passes at most 10 commands per second per user and camera to the node. An
  accepted command writes one line on the hub and one on the node. A request the hub refuses,
  including one held back by the rate limit, writes one hub line and no node line. A single
  press usually writes a few lines.

### Timing logs

The hub writes one INFO line per PTZ call on the `picket_hub.ptz` logger. The line goes to the
hub's standard error, so it appears in the journal:

```
ptz call action=move camera='cam01' request=0c4e9a7b21f85d36 outcome=accepted code=- elapsed_ms=12
```

- `action`: `control` (takes a lease), `move`, `stop`, `recall_preset`, `preset_create` or `preset_delete`.
- `camera`: the configured camera ID, quoted and cut to 64 characters.
- `request`: the hub's request ID, which is also the `X-Request-Id` response header.
- `outcome`: `accepted`, `duplicate`, `saved` or `removed` when the node took the call; `refused`
  for a 4xx answer; `unavailable` for a 5xx answer; `failed` for anything else.
- `code`: the error code that the caller received, or `-`.
- `elapsed_ms`: time spent in the hub handler, including the node call.

The storage node writes one INFO line for each command it handles, whatever the outcome, on the
`picket_storage.ptz_node` logger:

```
ptz command action=move camera='cam01' ptz_profile=timed-step-ptz request=0c4e9a7b21f85d36 claim=accepted outcome=accepted duration_ms=800 settle_ms=0 interval_ms=0 soap_ms=41 stop=-
```

- `ptz_profile`: the camera's PTZ profile (`standard` when none is set), so the journal shows which
  behavior is active.
- `request`: the hub's request ID when the hub sent one, so the line matches the hub line. Otherwise
  the node's own ID.
- `claim`: `accepted`, `duplicate`, or the refusal that the node gave the lease or sequence
  (`ptz_control_expired`, `ptz_control_superseded`, `stale_ptz_command`).
- `outcome`: `accepted`, `duplicate`, `refused` or `failed`.
- `duration_ms`: the duration of a move as sent to the camera, after the profile's cap; `-` for other actions.
- `settle_ms`: time waited until a camera that turns in steps takes the next one.
- `interval_ms`: time waited for the minimum spacing between camera calls.
- `soap_ms`: time spent in camera SOAP calls. A preset recall counts its preset list as well as
  the recall itself.
- `stop`: `ok` or `failed` for an explicit stop, `skipped` when a lease started on an idle
  camera, and `-` otherwise. A `stop=skipped` line before a move is the stop that opens a control
  lease, not one stop per press: the browser sends none before a move, and the node sends nothing
  to an idle camera (`soap_ms=0`).

The `picket_storage.emergency.ptz` logger writes a WARNING when a later step of a move fails
(`ptz step failed camera='cam01' left=1 error=OnvifUnavailable`), and one DEBUG line when the timer of a move sends
its stop: `ptz timer stop camera='cam01' stop=ok soap_ms=18`. The line has no request ID. The
service prints it only when the logger is set to DEBUG, which the default configuration does not do.

The lines never contain a lease ID, a session token, a client or camera address, or a camera
login. A camera appears only by its configured ID.

## Status of the roles

The validation status of each component is in the [roadmap](roadmap.md#component-status). Storage and hub have been installed on real hosts. The vision role still needs a real deployment check.
