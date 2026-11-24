# Picket NVR

Picket NVR is a self-hosted network video recorder for IP cameras. A storage node
records each camera around the clock to a local disk. A hub serves live and recorded
video, accounts and camera administration to a browser.

## Components

| Component | Directory | Role |
| --- | --- | --- |
| Storage | `services/storage/` | Records cameras, keeps the media and its index, applies retention, relays live video and PTZ, runs manual capture, and serves an emergency viewer that works without the hub. Python, FFmpeg, go2rtc. |
| Hub | `apps/hub/` | Accounts, sessions, the browser API under `/api/v1`, camera administration, and the gateway for live and recorded media. Python. |
| Web | `apps/web/` | The browser interface. The hub serves its build. TypeScript, React. |
| Contracts | `contracts/` | JSON Schemas and OpenAPI documents for every interface between components. |
| Vision | `services/vision/` | Reads each camera once through a loopback restreamer and uploads segments to the storage node, with a spool and a local fallback. Python, FFmpeg, go2rtc. Detection is planned. |
| Deploy tool | `deploy/` | Installs, upgrades, backs up and rolls back a storage node from a host descriptor, through a restricted root helper. |

## What is built and what is planned

Built:

- Continuous recording, the media index, retention, integrity checks, backup and restore
  on the storage node.
- Live view (low-latency MP4 and HLS), archive playback, PTZ with control leases, manual
  capture and clip listing, through the hub and the web interface.
- Accounts with admin approval, camera grants, the audit log, and camera administration
  (add, edit, remove, probe, port discovery, stream test).
- The emergency viewer on the storage node, with accounts the hub signs and sends.
- The deploy tool for the storage role, and its internal certificate authority.

Planned, not built:

- Motion detection and object detection in the vision node. The node records and uploads
  today; the contracts describe the detection interfaces.
- Notifications to users.
- TOTP, events and review items, exports, groups, notification settings, node settings, logs
  and metrics, the setup checklist, and node enrolment through the hub API. The hub answers
  `501` for these routes.

## Deployment modes

The configuration supports two layouts:

- **Single host.** Storage and hub on one machine. The hub reaches the storage node over
  mutual TLS on a local address.
- **Distributed.** Storage on the machine that holds the disk, the hub on another. Storage
  keeps recording while the hub is down.

A first two-host installation runs: one storage node and one hub on separate machines.
The hub talks to exactly one storage node. Several storage or vision nodes with camera
assignment are not supported yet.

## Repository layout

```text
apps/hub/           Hub service
apps/web/           Web interface
services/storage/   Storage service
services/vision/    Vision node
contracts/          Interface definitions, fixtures and their checker
deploy/             Deploy tool, root helper, example descriptor
manifest/           Component versions of a release and pinned third-party binaries
provenance/         Records of code adapted from other projects
tools/              Repository check and its tests
docs/               Architecture, operation and security
```

## Documentation

- [User guide](docs/user-guide.md): step-by-step use of the web interface, from sign-in to clips and PTZ.
- [Operator guide](docs/operator-guide.md): roles, requirements, file locations, backups, upgrades and rollback for the instance administrator.
- [Architecture](docs/architecture.md): components, boundaries and node identity.
- [Operations](docs/operations.md): installing a storage node and a hub, upgrade and rollback.
- [Security](docs/security.md): trust boundaries and what each one protects.
- Each component directory has a README with its configuration, commands and tests.

## Development

Required tools: Python 3.11 or newer, Node.js 22 or newer with npm, FFmpeg with ffprobe,
and openssl.

`tools/check` at the repository root runs the check of each listed component: `contracts`,
`apps/hub`, `apps/web`, `services/storage`, `services/vision` and `tests/integration`. Each component provides its
check as the executable `ci/check` in its directory. A listed component without that file fails
the run, and a listed directory that does not exist is skipped. `tests/integration` runs the
storage node and the hub together with a synthetic camera; see its
[README](tests/integration/README.md). The deploy tool has its own `deploy/ci/check`, which
`tools/check` does not call; it also needs `shellcheck`.

```sh
tools/check
deploy/ci/check
```

`main` holds promoted states and `dev` is the integration branch.

## Status

| Component | State |
| --- | --- |
| Contracts | Hub and storage documents at 0.9.0, vision at 0.3.0. 0.9.0 is not released. |
| Storage | Implemented and tested. Runs on a real host with one physical camera. |
| Hub | First usable build. Part of the contract answers `501`. Talks to one storage node. |
| Web | Built and served by the hub. Some pages are checked only against a mock hub. |
| Deploy tool | Storage, vision and hub roles. Vision and hub are tested on a fake host only. Their upgrade and rollback refuse until they have a backup command. |
| Vision | Capture, upload, spool and local fallback are implemented and tested. Detection is not built. Not part of the hub and storage integration test. |

## License

Picket NVR is licensed under the GNU Affero General Public License, version 3 or later.
See [LICENSE](LICENSE). Code adapted from other projects is listed under
[provenance/](provenance/).
