# Security

## Contents

- [Browser to hub: sessions and CSRF](#browser-to-hub-sessions-and-csrf)
- [Node mTLS](#node-mtls)
- [Emergency access on the storage node](#emergency-access-on-the-storage-node)
- [Loopback RTSP without authentication](#loopback-rtsp-without-authentication)
- [The root helper](#the-root-helper)

This page lists the trust boundaries in the code as it is, and what each one does and does
not protect. Details and limits are in the component READMEs. The code-level check of these claims, with its findings, is in [2026-11 security review](reviews/security-review-2026-11.md).

## Browser to hub: sessions and CSRF

- The hub listens on plain HTTP and expects a TLS-terminating proxy in front of it.
- The session cookie is `__Host-picket-session`, `Secure`, `HttpOnly` and `SameSite=Strict`.
  `session.secure_cookie = false` drops `Secure` and renames it `picket_session`; that is
  for lab use without TLS.
- The database stores only a hash of each session token. Sign-out deletes the session on the
  server. A session ends after `session.idle_seconds` (12 hours) without a request that renews it,
  and at `session.absolute_seconds` (30 days) after sign-in. Background checks do not renew it.
  Disabling or demoting an account, resetting its password and an administrator ending its sessions
  end them at once.
- Each session has its own CSRF token. A request that changes state needs that token in
  `X-CSRF-Token` and an `Origin` equal to `public_origin` or one of `extra_origins`.
- Failed sign-ins are limited in 15-minute windows: 5 per user name and address, 5 per
  address, and 50 per user name from all addresses. The per-name cap refuses only addresses
  that already failed for that name, so guessing from other devices cannot lock the owner out
  of a clean address; each new address gets one more try after the cap. While a limit applies,
  the right password is refused too. The counters live in memory, so a hub restart clears
  them.
- The client address is the TCP peer, or the last `X-Forwarded-For` entry when the peer is
  loopback or `trust_forwarded_for` is set. Set that option only when nothing but the proxy
  can reach the hub's port.
- Passwords are stored as Argon2id hashes. Admin changes to accounts, grants and sign-up
  registration need a sign-in in the last 15 minutes. A user's own password change needs the current
  password instead. Account and admin changes are in the audit log, and so are the admin's camera
  probe, discover and stream test calls. A user's own display preferences and notification choices
  are not audited.
- The access journal (`access-journal.jsonl`, private to the service user) records revocations and
  password changes so that a restored backup keeps them. It holds the stored password hashes and
  emergency verifiers, not plaintext passwords.
- An open live stream asks again every 30 seconds whether its viewer may still watch. A revoked
  grant, a disabled account or a signed-out session ends the stream within that time.
- Every response carries a content security policy with `script-src 'self'`.

## Node mTLS

Every call between hub and storage node uses mutual TLS with certificates from the internal
CA. The hub accepts a storage node only when its certificate carries the exact URI
`urn:picket:node:storage:<node_id>`. The storage node accepts a client only when its
certificate chains to `listen.client_ca`, and then allows each route to named roles only.
See [architecture.md](architecture.md#mtls-identities).

The CA key stays on the admin machine with mode 0600, and `pki sign` refuses to run on a
node. A node's key is generated on the node and is never printed. `pki revoke` adds a
certificate to a deny list, `revoked.json` beside the CA certificate. The storage node and the hub
read that list from the directory of their CA certificate, refuse a listed peer at the next
handshake or request, and refuse every peer while the list cannot be parsed. A revoke reaches a
node once the new list is in place there, for example by running `pki install --revoked` again.

## Emergency access on the storage node

The storage node serves break-glass pages under `/emergency` so footage stays reachable
while the hub is down. Browsers need no client certificate there. State-changing requests
need a session cookie (`__Host-picket-emergency`, `Secure`, `HttpOnly`,
`SameSite=Strict`), a matching `Origin` and the session's CSRF token.

The hub sends the node a signed snapshot of active accounts at start and every five minutes.
The signature is HMAC-SHA-256 with the systemd credential `hub-identity-hmac`, shared by hub
and node. The node accepts a snapshot for at most 24 hours, then refuses federated sign-ins
until a fresh one arrives.

The snapshot holds no plaintext passwords, e-mail addresses, display names or hub sessions.
It does hold a salted scrypt verifier for each account (n=2^15), which is cheaper to attack than
the hub's Argon2id hash. Anyone who reads the hub database or the node's state directory can
therefore guess those passwords offline. The password rules
(at least 12 characters, a common-password list) limit the exposure. This is the price of
emergency sign-in without the hub.

## Loopback RTSP without authentication

go2rtc on the storage node serves RTSP on `127.0.0.1` only, and without authentication. Any
local account on the storage host that can connect to the loopback port can read every
camera stream. The trust boundary is the set of local accounts on that host. Its control API
is a Unix socket in a directory only the service user can enter, and it opens no TCP port.
WebRTC and SRTP are off.

Camera logins never appear in recorder arguments. They live in credential files of mode 0600
and reach go2rtc only through its configuration file, also mode 0600.

## The root helper

`deploy/picket-root-helper` performs every privileged step of the deploy tool. Its rules:

- It accepts one verb from a fixed table, with positional arguments it validates before it
  changes anything. It never takes a shell command.
- Every path must resolve under `/etc/picket`, `/opt/picket`, `/var/lib/picket` or a media
  root registered in `/etc/picket/root-helper.toml`, with no symlink that leads out.
- Content to install is read once from a staged file owned by root or the sudo caller.
- Accounts it creates are always named `picket-<name>`.
- A component command (backup, verify, restore, migration) runs the module of the role whose
  release directory is named, `/opt/picket/<storage|hub|vision>/<version>`, as that role's
  service user with no new privileges, inside a private staging directory. For hub and vision it
  uses the release's `venv/bin/python` when the release has one.
- `make-venv` builds a hub or vision release's virtual environment. Root creates it with the
  system's venv module. The service user then runs pip, with `--require-hashes`, `--only-binary :all:`
  and `--no-deps`, against the release's `requirements.lock`, and an import check. Root then makes the
  venv root-owned and not writable by others, so package code never runs as root and the service
  cannot change its own packages. The lock must pin each package with SHA-256 hashes, and the helper
  refuses option lines in it. A release source may not carry its own `venv`.
- A hub or vision unit may run `/opt/picket/<role>/current/venv/bin/python` and nothing else under
  `/opt/picket`.
- Package files and the go2rtc binary are installed only when their SHA-256 matches the
  helper's own table, after the deploy tool has checked the same digest.
- It runs with `python3 -I` and the standard library only.
- Exit status is 0 when done, 2 when refused and 1 on failure.

Unattended runs need one sudoers rule: the deploying user may run the helper as root without
a password, and nothing else (`picket-deploy bootstrap --print-sudoers`). The rule names the
root-owned copy `/usr/lib/picket/root-helper`, never a file in the source tree or on `PATH`.

The verb table is fixed, but it is not a sandbox. The verbs write arbitrary content under
`/etc/picket` and `/opt/picket`, install units whose `ExecStart` points there, and start them.
Treat the sudoers rule as root-equivalent for the deploying user, and give it only to an account
you would trust with root.
