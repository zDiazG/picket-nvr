# Architecture

## Contents

- [Components and boundaries](#components-and-boundaries)
- [Storage ownership](#storage-ownership)
- [The node API boundary](#the-node-api-boundary)
- [mTLS identities](#mtls-identities)
- [Contract version header](#contract-version-header)

## Components and boundaries

```text
browser ──HTTPS──> proxy ──HTTP──> hub ──mutual TLS──> storage node ──RTSP──> camera
                                    │                       │
                                 SQLite             media root, state databases,
                                                    go2rtc on loopback
```

- **Storage node** (`services/storage/`). Owns durable recordings and writes the storage media root. It talks to cameras
  directly. It runs go2rtc as a restreamer on loopback, one FFmpeg
  recorder per camera, the media index, retention, the integrity scrub, the node API and
  the emergency pages.
- **Hub** (`apps/hub/`). Owns accounts, sessions, grants, the audit log and appearance
  settings in SQLite. It never contacts a camera and holds no camera login. Live video,
  archive media, PTZ, manual capture and camera changes all go through the storage node's
  API.
- **Web** (`apps/web/`). A static build that the hub serves at `/`. It calls only the hub's
  `/api/v1`.
- **Contracts** (`contracts/`). The OpenAPI documents and JSON Schemas that the components
  implement. A change to an interface starts here.
- **Vision node** (`services/vision/`). Reads each camera's main stream through a loopback
  restreamer, cuts it into segments and uploads them to the storage node over mutual TLS,
  with a bounded spool and a local recording fallback. Motion detection is optional and reports
  activity windows to the storage node. Object detection, snapshots and PTZ are planned; the
  contracts already describe its configuration, clip metadata and routes.

Each component installs and runs on its own. They share a repository, not a process.

## Storage ownership

The storage node owns the media root. Recordings, clips, sidecars, the quarantine and the
index are written only by that node:

- The media root must carry the node's marker file `.picket-media.toml`, with the node's
  instance ID, and must sit on the filesystem whose UUID the configuration names. The node
  checks both at start and refuses to start on a mismatch. Before each maintenance pass it
  checks the marker again and skips retention when it no longer matches.
- A segment or clip counts only when its sidecar JSON exists and matches the media file.
  The index is rebuilt from the sidecars at every start.
- Publication links a new file into place and never overwrites one. An upload that reuses
  an existing ID gets `409` (`checksum_conflict` or `media_exists`).
- Other components read media through `GET /v1/media/{id}` on the node API, never from
  the disk.

## The node API boundary

Components talk to a storage node only through its HTTPS API, defined in
`contracts/openapi/storage.openapi.yaml`. Each route names the roles that may call it:

- `hub`: health, cameras, coverage, the change feed, camera management, media, the live
  relay, PTZ, manual capture, clip listing, and the emergency identity snapshot.
- `vision`: health, cameras, clip and fallback segment upload, and activity windows.

A caller with a valid certificate but a role the route does not allow gets `403`. The
browser API is the hub's `/api/v1`, defined in `contracts/openapi/hub.openapi.yaml`. A
browser never calls the node API. The emergency pages under `/emergency` on the node
listener are the one browser entry on a storage node.

## mTLS identities

The deploy tool runs an internal certificate authority (`picket-deploy pki`). A node's key
is generated on the node and never leaves it; the CA signs its request on the admin
machine. Each certificate carries the identity twice:

- subject `O=Picket, OU=<role>, CN=<node_id>`;
- a SAN URI `urn:picket:node:<role>:<node_id>`, with role `storage`, `vision` or `hub`.

The hub, as a client, trusts only the configured CA and requires the storage node's
certificate to carry exactly the URI `urn:picket:node:storage:<node_id>` of the configured
node. It checks this when the handshake ends, before it sends a request. DNS names in a
certificate locate a node and never identify it.

The storage node, as a server, requires a client certificate that chains to
`listen.client_ca`. It reads the role from the subject OU and the node ID from the CN.
Each must appear exactly once.

## Contract version header

The node API uses the header `X-Picket-Contract-Version`. The storage node sends it on its
responses with the version it implements (0.9.0). A request that carries the header with a
different major version gets `400 unsupported_version`. A request without the header is
accepted. The hub does not send the header yet.

Configuration files name their schema with a top-level `schema` key, and markers and
sidecars with a `version` key. A component refuses a version it does not know.
