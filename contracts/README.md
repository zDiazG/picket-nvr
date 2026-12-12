# Contracts

## Contents

- [What is here](#what-is-here)
- [Validate locally](#validate-locally)
- [Versioning](#versioning)
- [What JSON Schema does not check](#what-json-schema-does-not-check)
- [Certificate identity rule](#certificate-identity-rule)
- [Known limits](#known-limits)
- [License](#license)

Versioned contracts between Picket NVR components: JSON Schemas for files and
configuration, and OpenAPI 3.1 documents for node-to-node HTTP. Components
validate their configuration and files against these schemas, and test their
providers and consumers against the same fixtures.

Part of Picket NVR. See [docs/architecture.md](../docs/architecture.md) for how the
components use these contracts.

## What is here

| Path | Content |
| --- | --- |
| `schemas/storage/configuration.schema.json` | Storage node TOML configuration, schema 1 |
| `schemas/storage/marker.schema.json` | Identity marker: state `FORMAT` file and `.picket-media.toml` |
| `schemas/storage/segment-sidecar.schema.json` | Commit record of one continuous segment or uploaded clip |
| `schemas/storage/camera-discovery.schema.json` | Open ports of one camera address from the fixed table, and the ONVIF port among them |
| `schemas/storage/error.schema.json` | Error body of the storage node: a stable code, a message and the request ID |
| `schemas/vision/configuration.schema.json` | Vision node TOML configuration, schema 1 |
| `schemas/vision/clip-metadata.schema.json` | Metadata a vision node writes for each clip before upload, including its actual `main` or `sub` source profile |
| `openapi/storage.openapi.yaml` | Storage node HTTP routes, OpenAPI 3.1: signed emergency identity sync, fallback segment ingest, activity windows, camera management and port discovery, live relay, PTZ, manual capture sessions and clip listing, for the hub and vision nodes |
| `openapi/vision.openapi.yaml` | Planned vision node HTTP routes for the hub: still, live relay, PTZ, settings, logs, metrics (not served yet) |
| `schemas/hub/configuration.schema.json` | Hub TOML configuration, schema 1: listeners, internal TLS, database, node registry bootstrap, sessions, TOTP issuer, exports, tunnel (off by default) |
| `schemas/hub/appearance.schema.json` | Instance appearance: default theme, scale, accent, lock and custom palettes with contrast metadata |
| `schemas/hub/emergency-identity-snapshot.schema.json` | Signed account and per-camera action snapshot used by storage emergency sign-in |
| `openapi/hub.openapi.yaml` | Hub HTTP API for the browser under `/api/v1`: first-run setup, sign-up, sessions, users and grants, nodes, cameras, live, PTZ and PTZ control leases, manual capture, clip listing, archive, events, exports, settings, appearance, health |
| `fixtures/<schema>/valid/` | Documents that must validate |
| `fixtures/<schema>/invalid/` | Documents that must be refused, each for one reason |
| `tools/check_contracts.py` | Checks every schema, fixture and OpenAPI document |
| `tests/` | Tests of the checker and a check that every schema has fixtures |

PTZ commands carry a Hub-issued lease and an increasing sequence. The Hub and storage node
reject expired, replaced and out-of-order commands. The Hub, storage and vision documents
share the same command shape so routing can move to vision without changing the contract.

Schema `$id` values are `urn:` identifiers, so they do not name a host.

## Validate locally

```sh
python3 -m venv .venv
.venv/bin/pip install --requirement requirements-check.txt
.venv/bin/python3 tools/check_contracts.py
.venv/bin/python3 -m unittest discover -s tests -v
```

The component check `contracts/ci/check` runs the same commands with `ResourceWarning`
as an error. The repository check `tools/check` calls it. The versions in
`requirements-check.txt` are pinned.

## Versioning

- A schema's major version is in its `$id`. A breaking change creates a new
  `$id` and a new fixture set; the old one stays until no component reads it.
- Configuration files name their schema version with a top-level `schema` key. Markers and
  clip and sidecar metadata name it with a `version` key. A component must refuse a
  document whose version it does not know, without changing anything on disk.
- Node requests and responses carry the header `X-Picket-Contract-Version`, set to the
  `info.version` of the OpenAPI document the sender implements. The storage node sets it on
  every response and refuses a request whose header names another major version. The hub
  does not send it yet.
- Additive changes that old components can ignore are minor releases of this
  repository. Everything else is a major release.
- Release tags follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
  The changes are listed in [CHANGELOG.md](CHANGELOG.md).

## What JSON Schema does not check

Some rules need code. The tests of the consuming components cover them:

- a segment's end is after its start, and `duration_ms` matches the interval;
- `init_byte_length` is no larger than `byte_length`;
- camera IDs are unique within a configuration;
- the drop-in directory overrides the main file in name order;
- hub: every operation's `x-access` and `x-node-call` are checked by the checker; the hub's tests cover the cross-field rules of its configuration (unique node IDs, `idle_seconds` not above `absolute_seconds`, the product origin first in `allowed_origins`), that contrast values equal the ones computed from the palette colors, and that a default theme `palette:<id>` names a palette;
- vision configuration: camera and zone IDs are unique, `alert_zones` name zones of
  the same camera, `min_fps` is not above `target_fps`, and the `min` of a filter
  is not above its `max`;
- vision clip metadata: the interval, duration and sizes agree as for the sidecar,
  and the aligned edges equal the requested edges moved by the shifts.

## Certificate identity rule

Every client of a Picket server uses one rule. It verifies the
certificate chain to the internal Picket CA, then requires the certificate's URI
name to equal `urn:picket:node:<role>:<node_id>` for the node it means to reach,
by exact string comparison. The role is `storage`, `vision` or `hub`. A DNS name
locates a node and never identifies one. The certificate also names the role and node ID
in its subject (`OU=<role>`, `CN=<node_id>`). The storage node reads them from there and
decides what a role may call: `GET /v1/media/{id}` needs the role `hub`, `POST /v1/activity`
needs `vision`. A role that is valid but not allowed gets 403. Clients that connect by
address may skip host name checking, and then the URI check is the only identity check.

## Known limits

- The hub and storage documents are version 0.9.0 and the vision document is 0.3.0.
  The 0.9.0 changes are not released yet; [CHANGELOG.md](CHANGELOG.md) lists them.
- Browser routes for emergency access are not in the storage document.
- `duration_ms` is an integer, so no floating point is stored.
- The hub document marks with `(planned)` the node routes that the nodes do not
  have yet: the vision node's camera probe, stream test, add, remove and
  credentials, the storage node's settings, logs and metrics, and a notification
  test on the storage and vision nodes. Storage camera routes are implemented. Event
  delivery from nodes to the hub is planned and not in the hub document. The event,
  review item and activity shapes are fixed now, so adding those routes needs no
  breaking change.
- The hub document describes camera add as stateless: the probe, the stream tests
  and the save each carry the address and credentials, and the hub keeps them
  nowhere between calls.
- The `notify` shape is repeated in the storage and vision schemas, because a
  schema file cannot reference another by `urn:` without a shared registry.
  Tests keep the OpenAPI copies equal.
- The hub sends no mail yet, so `email_verified` is always false.
- The state `FORMAT` file uses the marker schema, which is TOML.

## License

AGPL-3.0-or-later. See [LICENSE](../LICENSE).
