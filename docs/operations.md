# Operations

## Contents

- [Installing a storage node](#installing-a-storage-node)
- [Vision role](#vision-role)
- [Hub role](#hub-role)
- [Release virtual environments](#release-virtual-environments)
- [The media root](#the-media-root)
- [One recorder per camera](#one-recorder-per-camera)
- [Sound in the continuous archive](#sound-in-the-continuous-archive)
- [The state directory](#the-state-directory)
- [The API after a reboot](#the-api-after-a-reboot)
- [Upgrade and rollback between releases](#upgrade-and-rollback-between-releases)
- [Backup and restore](#backup-and-restore)
- [Coverage and restore drills](#coverage-and-restore-drills)
- [Soak and drills](#soak-and-drills)
- [Release bundles](#release-bundles)

This page covers installing the storage, vision and hub roles with the deploy tool, and
upgrades and rollback of the storage node. Configuration keys are described in each
component's README.

## Installing a storage node

The deploy tool is `deploy/picket-deploy`. It reads a host descriptor, by default
`/etc/picket/host.toml`. `deploy/examples/storage-host.toml` is an example. Keep the real
descriptor outside the repository. `roles` lists the roles a host runs (`storage`, `vision`,
`hub`). Each run converges one role; pass `--role` when the descriptor lists more than one.

Validated hosts: Debian 12 and 13, Ubuntu 24.04 and Arch, with systemd 252 or newer and
Python 3.11 or newer. Preflight warns on other distributions. The pinned go2rtc binary
exists for `linux/amd64` only, so the tool refuses an arm64 host.

The usual order, run as the deploying user:

1. `picket-deploy preflight` runs read-only checks and prints one line per check.
2. `picket-deploy bootstrap` installs what the role needs: packages, and the go2rtc binary
   pinned in `manifest/artifacts.toml`, verified against its SHA-256. A failed run resumes
   where it stopped. `--print-sudoers` prints the one sudoers rule that unattended runs need.
   The rule names `/usr/lib/picket/root-helper`. Install the helper there, owned by root and
   not writable by group or others. The command refuses to print the rule otherwise, and it
   refuses any `--helper` path other than that one.
3. `picket-deploy pki request --role storage ...` on the node creates its key and a signing
   request. `pki sign` on the admin machine signs it. `pki install` on the node verifies the
   result and installs key, certificate and CA certificate. `pki init` creates the CA once.
4. Put the camera logins and the TLS key credential under `/etc/picket/credentials/`, with
   the names the descriptor lists. A camera credential file holds one line,
   `user:password`.
5. `picket-deploy plan` prints what `apply` would change. `apply --start` makes the change:
   system user and group, the media root registered with the root helper, the release
   installed under `/opt/picket/storage/<version>` with `current` pointing at it, the
   configuration skeleton (only when missing), the systemd unit `picket-storage.service`,
   and the media marker. `--print-root-commands` prints the privileged steps as a script and
   changes nothing.
6. `picket-deploy status` shows the installed version, the unit state, a summary of
   `status.json` and certificates that expire within 30 days.

Every privileged step goes through `deploy/picket-root-helper`. See
[security.md](security.md#the-root-helper).

## Vision role

- **Install.** `picket-deploy --role vision apply --start` after `plan`, with a `[vision]` table:
  listen address and port, `node_id`, and the storage peer's `storage_url` and
  `storage_instance_id`. The skeleton `/etc/picket/vision.toml` is written only when missing.
  The TLS key is the credential `vision-tls-key`, which the operator provides. `python = "venv"`
  is accepted, but the vision source has no `requirements.lock` yet, so `plan` reports the venv
  as blocked until the release ships one (see [Release virtual environments](#release-virtual-environments)).
- **Fallback recording.** Set `fallback_only = true` on selected camera entries in
  `/etc/picket/vision.toml`. They stay idle while storage answers and begin recording the sub
  stream after `spool.fallback_after_seconds` of failed health checks, 120 seconds by default.
  For `sub`, the restreamer joins sub-profile video with mono 48 kHz AAC from main when sound is
  available. The raw main profile is also exposed as `<camera-id>_main_raw` (for example,
  `cam01_main_raw`) for `live.fallback_urls`, so HD live playback shares the main camera session
  used for fallback sound. `profile` defaults to `sub` for fallback-only cameras and `main`
  otherwise. Set `profile = "main"` to use the higher-quality stream, about 12 times larger on the
  measured camera (12 GB/day versus 1 GB/day). If main sound is absent or stops, capture keeps the
  sub picture, reports `audio_state` as `waiting`, `with_audio`, `video_only` or `retrying`, and
  retries sound after five minutes, then less often, up to once an hour. Each retry can cost a few
  seconds of picture.
  `fallback_sessions` accepts `0` or `1` and enables or disables the one additional fallback
  capture. A sub fallback reads two camera profiles (sub picture and main sound). When storage
  returns, capture records one more segment for overlap, then stops; spool uploads can finish later.
- Deployed Vision units cut 60-second segments. At the measured sub-stream rate this makes about
  43,200 spool items over 30 days, instead of about 260,000 at the CLI's 10-second default. The
  trade-off is up to one minute before a segment is available for upload and a one-minute recovery
  overlap before fallback capture stops. Manual runs can set another value with `--segment-seconds`.
- **Storage compatibility.** Vision keeps the actual `main` or `sub` profile in its spool
  metadata. For sub-profile segment uploads it sends `secondary`, which older Storage releases
  accept. New Storage releases normalize that legacy wire name to `sub` in the
  published sidecar. This lets Vision upgrade while Storage is offline; no storage-first upgrade
  is required. A spool can contain both profiles and drains them oldest first.
- **Hub health display.** When Vision runs on the same machine as Hub, put its loopback HTTPS URL
  and node ID in the Hub role descriptor as `vision_url` and `vision_node_id`. The Hub health poll
  exposes the Vision snapshot and fallback states under the node routes and node health overview.
  Vision serves `GET /v1/health` over mutual TLS and requires the Hub role certificate.
- **Upgrade and rollback.** As for storage (see below), without a migration step. The backup
  taken before the upgrade holds the configuration, `alerts.json` and the layout marker; the clip
  spool and cache are left out.

## Hub role

- **Install.** `picket-deploy --role hub apply --start` after `plan`, with a `[hub]` table: listen
  address and port, `public_origin`, the storage peer's `storage_url` and `storage_node_id`,
  optional `vision_url` and `vision_node_id`, and `credentials = ["hub-identity-hmac"]`. The skeleton `/etc/picket/hub.toml` is written
  only when missing. The unit runs `/usr/bin/python3`, which must already import the packages in
  `apps/hub/requirements.lock`, unless `python = "venv"` is set in the `[hub]` table. With that
  setting the tool builds a virtual environment for the release from the lock file; see
  [Release virtual environments](#release-virtual-environments).
- **Upgrade and rollback.** As for storage (see below), without a migration step: the hub upgrades
  its database schema itself at start. The backup taken before the upgrade holds the configuration
  and an online copy of `hub.sqlite3`.

Before the first apply, the hub also needs these, as described in
[apps/hub/README.md](../apps/hub/README.md):

- a certificate with role `hub` from the same CA (`picket-deploy pki request --role hub`).
  `pki install` places its key at `/etc/picket/credentials/hub-tls-key`; the Hub unit loads it
  as a systemd credential and the generated config uses that identity for mutual TLS to Storage;
- the credential `hub-identity-hmac` under `/etc/picket/credentials/`, listed in the `[hub]`
  table, with the same key as the storage node's credential of that name;
- a TLS-terminating proxy in front of its plain HTTP listener, and `public_origin` set to the
  exact origin the browser uses;
- the web build (`npm run build` in `apps/web/`) at the path `web_dist` names.

The generated Hub unit now requires every credential named by the descriptor, including
`/etc/picket/credentials/hub-tls-key`. `plan`, `apply`, and `upgrade` stop before changing the
unit if a required credential file is missing. The credentials directory is readable by root only,
so without `sudo` they report such a file as not visible and cannot check it. On an existing installation that still keeps the
Hub identity key at `/etc/picket/tls/hub-client.key`, verify that it matches the Hub certificate,
then copy it to the systemd credential source before the next deployment:

```sh
sudo install -D -o root -g root -m 0600 /etc/picket/tls/hub-client.key \
  /etc/picket/credentials/hub-tls-key
```

Confirm `/etc/picket/hub.toml` uses `/etc/picket/tls/hub.crt` for `client_cert` and
`/run/credentials/picket-hub.service/hub-tls-key` for `client_key`. The deploy tool leaves an
existing config untouched.

The first admin is created in the browser with the one-time token the hub writes to
`<data_dir>/setup-token`, or on the host with `python -m picket_hub.admin --config hub.toml create-user NAME --role admin`.

The web shows times in the instance time zone, UTC until an admin picks another one under
Settings, General, Instance time. The hub checks the name against the host's time zone database,
so the host needs the system `tzdata` package.

## Release virtual environments

By default the hub and vision units run `/usr/bin/python3`. The host must already import the
packages the release needs. Set `python = "venv"` in the `[hub]` or `[vision]` table to give each
release its own virtual environment. Storage does not accept the key.

- **What apply does.** After it installs the release tree and before it switches `current`, the tool
  copies the release's `requirements.lock` into the release directory and runs the root helper's
  `make-venv` verb. The helper creates `<release>/venv` with the system `python3 -m venv`, then
  installs the packages in the lock. The unit then runs `/opt/picket/<role>/current/venv/bin/python`.
- **Network.** The install needs access to the package index, PyPI by default, when `apply` or
  `upgrade` runs. The unit downloads nothing. The build uses no proxy settings and no pip
  configuration file, so a host that reaches the index only through a proxy or mirror cannot use
  this option yet.
- **Lock file.** Each package must be pinned as `name==version` with at least one `--hash=sha256:`
  value. Pip installs wheels only, and it checks every file against its hash. The helper refuses
  option lines such as index URLs and direct references. `apps/hub/requirements.lock` is written by
  `pip-compile --generate-hashes` and was compiled for Python 3.14. A host whose Python has no matching
  wheel for a pinned package fails the build and keeps its previous release. Regenerate the lock for
  that Python version in that case.
- **Ownership.** The service user runs pip and the import check, so package code never runs as root.
  When the build finishes, root owns the venv and the service user cannot change it. The venv is not
  part of the release tree digest, which covers the source tree only. The venv is checked when it
  is built, not again at start.
- **Debian and Ubuntu.** The build needs the `python3-venv` package. `apply` installs it when it is
  missing, under the same rule as the essential packages: `manage_packages` or `--install-missing`.
- **Upgrade and rollback.** Each release has its own venv. An upgrade stops the unit, installs the
  new release, builds its venv and then switches. The unit stays down for the length of the install,
  so a slow index lengthens the downtime. A failed build restores the previous release, as any other
  failed step does. Rollback refuses when the previous release has no venv, because the unit would
  start the missing interpreter.
- **Changing the option.** `apply` writes the new unit but does not restart a running one. Restart
  the unit after changing `python`, and check its state with `picket-deploy status`.
- **Failure.** A failed build removes its partial venv and `apply` stops with the reason. The unit
  file is written after the venv step, so a failed build leaves the unit file unchanged.

## The media root

The storage node writes under one directory, `media.root` in its configuration and
`host.media_root` in the descriptor. The descriptor refuses a path inside a system
directory such as `/etc`, `/var` or `/opt`, and a path that overlaps the install paths. The
first `apply` writes the marker only into an empty directory (`lost+found` is ignored).

The media root can be a bind mount of a subdirectory of an existing disk. This gives the
product its own path without moving data that is already on the disk. `findmnt` reports the
UUID of the underlying filesystem for a bind mount, so `filesystem_uuid` is the UUID of
that disk. The reserve (`reserve_bytes`) is measured against free space on the whole
filesystem, so other data on the same disk counts against it.

## One recorder per camera

Run one recorder for each camera at a time. Do not run a second storage node, or another
recording program, against the same camera while a storage node records it. Most cameras
allow few concurrent sessions, and two recorders would write two archives of the same
period. The storage node does not detect another recorder; this rule is up to the operator.
When moving a camera from another recorder, stop that recorder first, then start the
storage node, and measure the gap from the segment times.

Inside one node, recorders, the live relay and manual capture read the loopback restreamer,
which holds the camera session. `cameras test --direct` opens a camera session of its own
and counts it against the camera's budget in `<state-dir>/camera-sessions.json`.

## Sound in the continuous archive

The continuous archive of a camera recorded with its sub profile takes the picture from the
sub stream and the sound from the main stream. Many cameras send no sound on the sub stream.
The restreamer joins both in one stream, `<camera>_live_sd`, which the live view also uses.

A recording run starts with the picture alone, so it never waits for the sound. A second reader
opens the joined stream for 20 seconds, because a main stream that nobody reads takes about 8
seconds to open and a reader that joins too early keeps the sound off the picture. If the joined stream then has sound, the
recorder closes the segment and records the joined stream instead. The change costs up to one
keyframe interval of picture. A stream without sound is asked again every 300 seconds.

The recorder counts the pictures in each segment. When a segment with sound has less than half
the pictures per second of the last segment without it, the node logs `pictures per second
instead of`, records the picture alone and tries the sound again after 300 seconds.

To check a camera, run `ffprobe` on a recent segment under `continuous/<camera>/`: an audio
stream should be listed. The recorder's command line (`pgrep -af ffmpeg` on the node) reads
`<camera>_live_sd` when the run records sound and `<camera>_sub` when it records picture only.

## The state directory

The node keeps the restreamer's control socket at `<state-dir>/restreamer-api/api.sock`. A
Unix socket path may hold at most 100 bytes here. With a longer path the node prints
`restreamer control socket disabled` at start, live relay answers `503 live_disabled`, and every
camera change restarts the restreamer. Use a state directory short enough for the path to fit.
The default `/var/lib/picket/storage` does.

## The API after a reboot

The node may start before `listen.address` is assigned on its interface, for example a tailnet
address that appears after the VPN daemon connects. The journal then shows `api disabled` with the
error name, and the node records without the API. The node retries the bind on every tick, so the
API starts by itself within a minute of the address appearing and no restart is needed. To confirm,
look for the listener on `listen.port` with `ss -ltn` on the storage node.

The storage unit also checks its configured listen address before starting. If that address has not
arrived yet, `ExecStartPre` fails and systemd retries the unit after five seconds. Check
`systemctl status picket-storage` and `journalctl -u picket-storage` for repeated pre-start failures,
then verify the address with `ip address` and check the network service that assigns it. The unit
still waits for `network-online.target`; the pre-start check covers systems where that target is
reached before the configured address exists.

### Runtime watchdog

The storage host descriptor can opt into the systemd runtime watchdog with
`runtime_watchdog = true` under `[storage]`. Deploy refuses this setting when `/dev/watchdog0` is
absent. When enabled, it writes the Picket-owned manager drop-in
`/etc/systemd/system.conf.d/50-picket-storage-watchdog.conf` with a 30-second timeout and re-execs
systemd to apply it. The watchdog is disabled by default. To roll it back, set the value to `false`
and apply the descriptor; the same drop-in is cleared of its watchdog setting, followed by a systemd
re-exec. This leaves any other system manager watchdog configuration in effect. This is a host-level
reboot watchdog, so enable it only after confirming that the platform watchdog driver is stable.
Verify with `systemctl show --property=RuntimeWatchdogUSec`
and inspect the system journal after a controlled host reboot. This setting is separate from the
service's restart policy.

## Upgrade and rollback between releases

Set `release_version` (and `release_source`) in the descriptor to the new release, then run
`picket-deploy upgrade`. The steps: checks, stop the unit, back up and verify, install the
new release directory, run the component's migration, switch `current`, start, and wait for
a healthy unit (`--health-timeout`, 30 seconds by default). Before the unit stops, `deploy.json`
holds an `upgrading` entry that records whether the unit was running; once the backup is verified,
the entry also names the backup. A failure at any step restores the backup when the migration had
started, switches `current` back and restarts the previous release. The new release directory stays
installed. An existing release directory is reused only while its files still match its
`.tree-sha256` record; otherwise the upgrade is refused before the unit stops.

With `python = "venv"`, the install step also builds the new release's venv while the unit is
stopped; see [Release virtual environments](#release-virtual-environments).

Stopping the unit loses no recording. The unit uses `KillMode=mixed`: systemd signals the
service only, and the service stops each FFmpeg recorder in turn so it writes its open segment,
then stops the restreamer. Anything still running when the service exits, or after
`TimeoutStopSec` (120 seconds), is killed. `upgrade` does not rewrite the unit; when a release
changes it, run `picket-deploy apply` before the upgrade.

`picket-deploy rollback --yes` restores the backup taken before the last upgrade and
switches back to the previous release. It refuses without `--yes`, when no pre-upgrade
backup is recorded, when the link points at neither release of the recorded upgrade, or when the
previous release directory is gone. State written since the upgrade is discarded.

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

Both commands take the deploy lock and append to the deploy history in the deploy state
directory.

## Backup and restore

`picket-deploy [--role ROLE] backup` runs the component's own backup through the root helper,
as the service user. It refuses while the unit runs unless `--online` is given.
`picket-deploy restore --archive PATH [--replace]` restores an archive that lies inside
`/var/lib/picket`. Credentials are never in an archive, only their names, and have to be put
back by hand; a restore lists the missing ones as a warning.
Use the isolated restore drill below to validate an archive before restoring persistent state.

| Role | The archive holds | Left out |
| --- | --- | --- |
| storage | state databases except the media index, configuration, clips named with `--clip` or `--segment-id`, and the media of one camera for a range when `--media-camera`, `--media-start` and `--media-end` are given | the rest of the media; see [services/storage/README.md](../services/storage/README.md#backup-and-restore) |
| hub | online copy of `hub.sqlite3`, the one-time setup token while it exists, the access journal (`access-journal.jsonl`), configuration | `live/` (open live sessions) |
| vision | `alerts.json`, the layout marker, configuration | clip spool and cache, `status.json`, the restreamer configuration |

A media range is for the storage role only. Its times are UTC with a zone, the end is
exclusive, and all three options go together. The range copies every segment that overlaps
it, so the archive can be larger than the range suggests. The backup writes the archive in
a staging directory under `/var/lib/picket` before it copies it to the backup directory, so
that filesystem needs room for about two archives.

```sh
picket-deploy --role storage backup --media-camera cam01 \
  --media-start 2026-12-05T10:00:00Z --media-end 2026-12-05T11:00:00Z
```

A storage restore takes a scratch media root and refuses the live root named in the
archive, and the component's `restore` requires `--media-root` (see the storage README).
The deploy restore of a storage archive makes an empty scratch root inside its private
stage and removes the stage afterwards. **Known limit:** the clips and range media of an
archive are therefore not brought back by the deploy restore. State and configuration are.
To get the media, run the component's `restore` yourself with a scratch root you keep.
A restore that finishes with warnings exits 3, and the deploy rollback accepts that
status. Restoring a clips-only archive into a root with no media also exits 3: state and
configuration come back, and the media waits. An archive with no media exits 0 for a
missing root, because there is no media to wait for. The rollback restores a pre-upgrade archive, which
holds no media, so that restore exits 0.

**Size limit.** The deploy tool stages an archive of at most 8 GiB (8,589,934,592 bytes,
`ARCHIVE_MAX` in `deploy/picket-root-helper`) for `verify` and `restore`. The limit is not
raised for media. A deploy backup whose media range makes an archive above 8 GiB still
writes the archive, then its verify step refuses it, and the backup run reports `failed`.
The archive stays in the backup directory and is not removed or verified by the deploy
tool. Keep a media range below the limit. For a larger archive, run
`python3 -m picket_storage.backup create` and `verify` directly as the service user, which
has no such limit.

## Coverage and restore drills

`python3 tools/drills/coverage.py --index PATH --camera ID [--end ISO8601Z] [--hours 72]
[--gap-seconds 5] [--min-share 0.99] [--json FILE]` reports the covered time of one camera
in a window that ends at `--end` (default now). The index is opened read-only. Exit code 0
means the window passes: verified segments cover at least `--min-share` of it. Exit code 1
means it fails. Uncovered time at either edge of the window counts as a gap.

`python3 tools/drills/restore.py ARCHIVE` restores a backup archive into a temporary
directory, with a new media root, and rebuilds the media index there. Exit code 0 means
the drill passes: the archive verifies, the restore finishes with media intact, and the
rebuilt index has the same row count and segment IDs as the media sidecars inside the
archive. Exit code 1 prints the reason. The archive must hold at least one segment
(`--clip`, `--segment-id` or a media range at backup time), because the manifest records no index snapshot.

## Soak and drills

`tools/drills/soak.py` runs the storage and hub integration check (`tests/integration/ci/check`)
again and again, and writes a log of every cycle. The check starts a storage node and a hub
with one synthetic camera, in temporary directories that the check removes. Nothing in it
contacts a camera or a host.

```sh
python3 tools/drills/soak.py --minutes 60 --log-dir DIR   # default limit: 60 minutes
python3 tools/drills/soak.py --cycles 20 --log-dir DIR    # exactly 20 cycles, unless one fails
python3 tools/drills/soak.py --cycles 3 --log-dir DIR --dry-run   # print the plan, run nothing
```

- `--minutes` and `--cycles` are exclusive. A cycle that starts before the limit runs to its end.
- `--log FILE` names the log file instead of `--log-dir`. The file must not exist yet.
- `--tree PATH` picks the copy of the release to test. The default is the checkout that holds
  the script.
- `--cycle-timeout SECONDS` (default 1800) kills a cycle that runs too long. A killed cycle fails.

**A soak runs on a copy of the release, never on the live node.** Export or check out the release
into its own directory and run the soak there. The tool refuses a tree under `/opt/picket`,
`/var/lib/picket` or `/etc/picket`, and it refuses a log file inside the tree.

**Pass rule.** A cycle passes when the check exits 0 within the cycle timeout. The soak stops at
the first failing cycle. Exit codes: 0 when every cycle passed, 1 when a cycle failed, 2 for a
usage error, 130 when the run was interrupted.

**Logs.** Each run creates one file, `soak-<UTC time>.jsonl`, in `--log-dir`. The file holds one
JSON object per line:

- `start`: the time, the limit, the tree and the command;
- `cycle`: the cycle number, start and finish times, `duration_s`, `result` (`pass` or `fail`),
  and `exit_code`. A failed cycle also has `output_tail`, the last 4000 characters of its output.
  A passing cycle keeps no output;
- `end`: `status` (`pass`, `fail` or `interrupted`), the cycle counts and the total duration.

Unit tests for the loop, the argument parsing and the log format:
`python3 -W error -m unittest discover -s tools/drills/tests -p "test_soak*"`.

A soak of the integration check shows that the storage and hub path keeps passing across
repeated starts. It does not replace a long run on the real host with a real camera, and it does
not replace the coverage and restore drills above.

## Release bundles

`python3 tools/release/build.py --out DIR [--ref REF] [--allow-dirty] [--with-web-build]`
builds one archive per component listed in `manifest/release.toml`. `--ref` defaults to
`origin/dev`. The tool reads the manifest at that ref and builds every component from it. The
`ref` fields in the manifest are not used by this tool.

DIR receives:

- `<component>-<version>.tar.gz`: the tracked files of the component path at the ref. Ignored
  and untracked files are not included.
- `SHA256SUMS`: the SHA-256 of each archive.
- `bundle.json`: the full commit SHA, each component's path, archive name, size and SHA-256,
  and the build time in UTC.
- `web-dist-<version>.tar.gz`: only with `--with-web-build`, which runs `npm ci` and
  `npm run build` on a copy of `apps/web` at the ref. It needs network access and is slow.

`<version>` is the first 12 hex digits of the commit. A top-level `version` key in the
manifest, if set, comes first, as `<version>-<sha>`.

The same ref gives byte-identical archives: entries are sorted, and the tar and gzip headers
carry fixed owner, mode and time values. The build refuses:

- a source tree with uncommitted changes, unless `--allow-dirty` is given. The archives hold
  the committed content either way, and `bundle.json` records `source_tree_dirty`;
- a ref that does not name a commit;
- a component path that is not a directory at the ref.

Check a bundle:

- `cd DIR && sha256sum -c SHA256SUMS` reports every archive as OK.
- The `commit` in `bundle.json` equals `git rev-parse REF^{commit}`, and `source_tree_dirty`
  is `false`.
- A second build of the same ref produces archives that `cmp` equal to the first.

Tests: `python3 -m unittest discover -s tools/release/tests`.
