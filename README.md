# Picket NVR

Self-hosted network video recorder for IP cameras.

A storage node records each camera around the clock to a local disk. A hub serves live and
recorded video, accounts and camera administration to a browser. Storage keeps recording when the
hub is down, and has an emergency viewer of its own.

> **Status: pre-release.** Storage and hub have run together with a physical camera. Archive
> playback and recording continuity still have open acceptance checks. The hub expects a TLS
> proxy on a private network. There is no signed release yet.

## Contents

- [Features](#features)
- [Components](#components)
- [Get started](#get-started)
- [Documentation](#documentation)
- [Development](#development)
- [License](#license)

## Features

- 24/7 recording with a media index, retention and integrity checks. Storage backups include
  state and explicitly selected media. See the [backup scope](docs/operations.md#backup-and-restore).
- Live view (low-latency MP4, HLS fallback) with sound, archive playback on a timeline, and a
  Media page that lists clips and 24/7 recording by hour.
- Manual recording in FHD or SD, clip listing and download.
- PTZ with control leases and saved positions.
- Accounts with admin approval, per-camera grants, an audit log, and camera administration
  (add, probe, port discovery, stream test).
- Browser notifications while a Picket tab is open: camera offline, 24/7 recording stopped,
  manual recordings, node health and pending accounts. Off until each user turns them on.
- Interface in English and Brazilian Portuguese, chosen per account or by an instance default.
- Emergency viewer on the storage node that works without the hub.
- A deploy tool that installs, upgrades, backs up and rolls back each role through a restricted
  root helper.

What is planned and not built is in the [roadmap](docs/roadmap.md).

## Components

| Component | Directory | Role |
| --- | --- | --- |
| Storage | [`services/storage/`](services/storage/) | Records cameras, keeps media and index, applies retention, relays live video and PTZ, runs manual capture, serves the emergency viewer. Python, FFmpeg, go2rtc. |
| Hub | [`apps/hub/`](apps/hub/) | Accounts, sessions, the browser API under `/api/v1`, camera administration, the gateway for live and recorded media. Python. |
| Web | [`apps/web/`](apps/web/) | The browser interface, served by the hub. TypeScript, React. |
| Vision | [`services/vision/`](services/vision/) | Reads each camera once and uploads segments to storage, with a spool and a local fallback. Detection is planned. |
| Contracts | [`contracts/`](contracts/) | JSON Schemas and OpenAPI documents for every interface between components. |
| Deploy tool | [`deploy/`](deploy/) | Host descriptors, install, upgrade, backup and rollback. |

Storage and hub run on one host or on two. The hub talks to exactly one storage node; several
storage or vision nodes with camera assignment are not supported yet.

## Get started

For a local UI preview with sample data, run `npm ci` and `npm run dev:mock` in
[`apps/web/`](apps/web/). To play the synthetic video, first run `npm run mock:media` with
FFmpeg installed. For real cameras, follow the [storage setup](docs/operations.md#installing-a-storage-node),
then the [hub setup](docs/operations.md#hub-role) and [first admin setup](docs/user-guide.md#first-admin-setup).

## Documentation

| For | Read |
| --- | --- |
| Using the web interface | [User guide](docs/user-guide.md) |
| Running an instance | [Operator guide](docs/operator-guide.md), then [Operations](docs/operations.md) for installation |
| How it fits together | [Architecture](docs/architecture.md), [Security](docs/security.md) |
| Everything else | [docs/](docs/README.md) |

Each component directory has a README with its configuration, commands and tests.

## Development

Requires Python 3.11+, Node.js 22+ with npm, FFmpeg with ffprobe, and openssl. The deploy check
also needs `shellcheck`.

```sh
tools/check       # every component's ci/check, plus the storage and hub integration test
deploy/ci/check   # deploy tool and root helper
```

`dev` is the integration branch and `main` holds promoted states. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

GNU Affero General Public License, version 3 or later. See [LICENSE](LICENSE). Code adapted from
other projects is recorded under [provenance/](provenance/).
