# Picket NVR

Picket NVR is a self-hosted network video recorder for IP cameras. It records
cameras around the clock to local disks, serves live and recorded video to a
browser, and runs on one machine or across several.

The code is being brought into this repository one component at a time. At this
commit the repository holds no runnable code. Each section below says what
exists today.

## Contents

- [Components](#components)
- [Deployment modes](#deployment-modes)
- [Repository layout](#repository-layout)
- [Status](#status)
- [Development](#development)
- [License](#license)

## Components

| Component | Role | Language |
| --- | --- | --- |
| Storage | Owns the recorded media: continuous recording, clips, retention, the media index, integrity checks, media access and recovery. Also controls PTZ and serves an emergency viewer that works without the Hub | Python, FFmpeg |
| Hub | Accounts, permissions, the browser API, camera administration, and the gateway for live and recorded media | Python (FastAPI) |
| Web | Browser interface, served by the Hub | TypeScript, React |
| Vision | Captures camera streams into a bounded local buffer and uploads them to Storage. Motion and object detection are planned, not built | Python |
| Contracts | OpenAPI and JSON Schema definitions for every service interface | YAML, JSON Schema |

Services talk to each other only through the contracts, over mutual TLS. Each
service installs, runs and upgrades on its own, so sharing one repository does
not make them one program.

## Deployment modes

- **Single host.** Every service on one machine.
- **Distributed.** Storage on the machine that holds the disks, Hub and Web on
  another. Storage keeps recording while the Hub is down.

Several Storage or Vision instances with explicit camera assignment is a design
goal. It is not a current feature.

## Repository layout

```text
apps/hub/           Hub service
apps/web/           Web interface
services/storage/   Storage service
services/vision/    Vision service
contracts/          Service interface definitions and fixtures
deploy/             Install, upgrade and rollback tooling
tools/              Development tools
tests/              Tests that run more than one component
docs/               Architecture, operation and design decisions
```

A directory appears when its component is added.

## Status

| Component | In this repository |
| --- | --- |
| Contracts | Not yet |
| Storage | Not yet |
| Hub | Not yet |
| Web | Not yet |
| Vision | Not yet |
| Deploy tooling | Not yet |

Install instructions will be added with the deploy tooling.

## Development

- `main` holds promoted states. `dev` is the integration branch.
- Changes land on `dev` through reviewed pull requests from topic branches.
- `tools/check` runs the check of every component that is present. A component provides its
  check as the executable `ci/check` in its directory. A listed component without that file
  fails the run. Run `tools/check` before you open a pull request.
- Each component lists its own requirements and test commands in its directory.

## License

Picket NVR is licensed under the GNU Affero General Public License, version 3
or later. See [LICENSE](LICENSE). Third-party code carries its notices next to
it.
