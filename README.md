<p align="center"><img src="apps/web/public/brand/helm-globe/helm-globe-boat.svg" alt="Picket NVR logo" width="140"></p>
<h1 align="center">Picket NVR</h1>
<p align="center">Self-hosted network video recorder for IP cameras.</p>
<p align="center"><a href="docs/quick-start.md">Quick start</a> · <a href="docs/user-guide.md">User guide</a> · <a href="docs/operator-guide.md">Operator guide</a> · <a href="docs/architecture.md">Architecture</a> · <a href="docs/roadmap.md">Roadmap</a></p>

A storage node records each camera around the clock to a local disk. A hub serves live and
recorded video, accounts and camera administration to a browser. Storage keeps recording when the
hub is down, and has an emergency viewer of its own.

> [!WARNING]
> **Pre-release.** Storage and hub have run together with a physical camera. Archive
> playback and recording continuity are not yet verified in regular use. The hub expects a TLS
> proxy on a private network. There is no signed release yet.

## Contents

- [Features](#features)
- [Components](#components)
- [Get started](#get-started)
- [Install from a release archive](#install-from-a-release-archive)
- [Documentation](#documentation)
- [License](#license)

## Features

- 24/7 recording with a media index, retention and integrity verification. Storage backups include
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
FFmpeg installed. For a clean Debian host with one camera, use the [quick start](docs/quick-start.md).
The [operations guide](docs/operations.md) covers role-specific installation and maintenance.

## Install from a release archive

A release archive will be `git archive` of a promoted commit. No release archive exists yet.
When available, it will hold the components, deploy tool and documentation. Development material
stays in the repository; see
[CONTRIBUTING.md](CONTRIBUTING.md) for a clone.

Requirements to run the components: Python 3.11+, Node.js 22+ with npm for the web interface,
FFmpeg with ffprobe for storage and vision, and openssl for the certificates.

## Documentation

| For | Read |
| --- | --- |
| Using the web interface | [User guide](docs/user-guide.md) |
| Running an instance | [Operator guide](docs/operator-guide.md), then [Operations](docs/operations.md) for installation |
| How it fits together | [Architecture](docs/architecture.md), [Security](docs/security.md) |
| Everything else | [docs/](docs/README.md) |

The Storage, Hub, Web, Vision and Contracts directories have READMEs with their configuration
and commands. Deployment instructions are in [Operations](docs/operations.md).

## License

GNU Affero General Public License, version 3 or later. See [LICENSE](LICENSE).
