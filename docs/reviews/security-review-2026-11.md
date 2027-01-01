# Security review

## Contents

- [Scope and method](#scope-and-method)
- [Findings](#findings)
- [Claims in security.md that match the code](#claims-in-securitymd-that-match-the-code)
- [Not reviewed](#not-reviewed)
- [Follow-up items](#follow-up-items)
- [Resolution](#resolution)

This review checks the claims in [security.md](../security.md) against the tracked code, and
looks for issues the document does not cover. It records what was traced, what was not, and
what should change. It does not change code.

## Scope and method

- The baseline is `origin/dev` at commit `6ed7bfe`. Line numbers refer to that commit.
- The components are the hub (`apps/hub/src/picket_hub`), storage node (`services/storage/src/picket_storage`,
  including the emergency access app), deploy tool (`deploy/picket_deploy`) and root helper
  (`deploy/picket-root-helper`), and web client (`apps/web/src`, non-test files).
- Each claim in `security.md` was traced to the code that implements it. Risky patterns
  were searched across the scope (`shell=True`, subprocess calls, SQL built from strings, HTML
  sinks, path joins, file modes, outbound URLs, `postMessage`, web storage). Each match was read
  in context and classified.
- Classification: **Confirmed** means the code path was read and the defect follows from it.
  **False positive** means the pattern matched but the code prevents the issue. **Unverified**
  means the outcome depends on runtime behavior that was not executed.
- No tests were run, no service was started and no request was sent to a running system.
  Behavior of framework internals was inferred from the code and was not executed.

## Findings

The review found no high-severity issue. It records 2 medium, 4 low and 7 informational items.

| ID | Severity | Finding | File and line | How confirmed | Proposed fix |
| --- | --- | --- | --- | --- | --- |
| F-01 | Medium | A revoked node certificate still authenticates over mTLS. | `deploy/picket_deploy/pki.py:275-299` (revoke writes the list), `:303-325` (the list is read only by `pki install`). Peers: `services/storage/src/picket_storage/server.py:229-238`, `apps/hub/src/picket_hub/storage_client.py:40-58`. | Searched the whole repository for readers of `revoked.json` and of the revocation list. The only readers are in `pki.py`, and they run during `pki install` on a node. Neither the storage node nor the hub consults the list during a handshake. | Have the storage node load the list and refuse listed serials in `peer_from_certificate`, and have the hub check the peer serial in its handshake. Until then, state in `security.md` that `pki revoke` does not stop a leaked key from working, and document the re-key procedure. The default node certificate lasts 365 days (`pki.py:43`). |
| F-02 | Medium | The sudoers rule printed by `bootstrap --print-sudoers` can name a file the deploy user can write. | `deploy/picket_deploy/cli.py:22`, `:34-37` (helper lookup: PATH first, then the checkout copy), `:66-67` (prints the rule), `deploy/picket_deploy/runner.py:42-45`. | No code checks the owner or mode of the helper path in `find_helper`, `sudoers_rule` or bootstrap. The checkout copy sits in the source tree, which the deploy user owns. | Refuse to print the rule unless the helper and each parent directory are root-owned and not writable by group or others. Name a root-owned installed copy in the rule, and update `docs/operations.md:22`. |
| F-03 | Low | Restore uses config file names from the archive manifest without checking them. An absolute name replaces the target directory. | `services/storage/src/picket_storage/backup.py:410-413` (names taken from the manifest), `:501` (`os.replace` to the target), `:505` (`os.rename` of the drop-in directory). `_members` at `:289-299` accepts the member `config//<absolute path>`, because `_safe_relative` at `:83-86` runs only on member names. | Read the code. `pathlib` replaces the base path when the second operand is absolute. The manifest is not signed, so its checksums show only that the archive matches its own manifest. | Validate `config.main` and `config.dropin_dir` as bare names (no `/`, no `..`) with `_safe_relative` before use. The restore runs as the service user through the helper (`picket-root-helper` `verb_run_component`), so the impact is limited to paths that account can write. |
| F-04 | Low | Per-name lockouts let any source block sign-in for a known account, including the only administrator. | Emergency: `services/storage/src/picket_storage/accounts.py:11-13` (docstring), `:61-67` (constants). Hub: `apps/hub/src/picket_hub/app.py:119` (50 failures per 15 minutes per name, from any address), `:361-366` (checked before the password, so a correct password is refused too). | Read the code. The hub check runs before `authenticate`. The emergency docstring says the right password is refused while the name is locked. | Keep the behavior if it is wanted, but say so in `security.md`. Add an administrator unlock path, or limit the per-name lock to the failing source address plus a larger global cap. |
| F-05 | Low | `security.md` says account changes need a recent sign-in. A self-service password change does not. | `docs/security.md` (account changes paragraph). `apps/hub/src/picket_hub/accounts_api.py:243-244` (`PUT /me/password` uses `AnySessionDep` and checks the current password). Admin routes use `RecentAdmin` (`:132-138`). | Read the dependencies of every account-changing route. | Reword the claim: admin account changes need a sign-in in the last 15 minutes, and a password change needs the current password. |
| F-06 | Low | Unhandled-error responses may skip the hub security headers. | `apps/hub/src/picket_hub/app.py:240-261` (headers set in the HTTP middleware), `:280-283` (`Exception` handler). | Unverified. Starlette runs an `Exception` handler in the outer error middleware, outside user middleware, so a 500 response would not pass through `common`. FastAPI is not installed in this environment, so the behavior was not executed. | Write a throwaway app in a scratch directory and check the headers on a 500. If confirmed, set the headers in the handler. Then the claim "every response carries a content security policy" in `security.md` is true. |
| I-01 | Info | The emergency account snapshot holds an offline-guessable scrypt verifier per account. | `apps/hub/src/picket_hub/auth.py:83-92`, created when an account is created (`:181`), its password is reset (`:301`) or set (`:337`), and at sign-in when none is stored (`:353`). | Read the code. `security.md` documents this trade-off. The verifier uses scrypt with n=2^15, not the hub's Argon2id, so the Argon2id protection does not apply to this copy. | No code change. Keep the documented note. Consider a shorter snapshot life or a sealed store as a later step. |
| I-02 | Info | Admin probe, discover and test calls make the storage node open connections to any address the admin gives. These calls write no audit row. | `apps/hub/src/picket_hub/camera_admin.py:351-412`, `services/storage/src/picket_storage/camera_api.py:629-633`, `services/storage/src/picket_storage/portscan.py:73` (fixed port table, one host, no range). | Read the code. Scope is limited to one host and a fixed port table, and the calls need an admin with a recent sign-in. | Write an audit row for each call, or note in `security.md` that these calls are not audited. |
| I-03 | Info | `PUT /me/settings` writes no audit row. | `apps/hub/src/picket_hub/preferences.py:273-274`. | Read the code. | No change needed. Note that the audit claim covers accounts and admin settings only. |
| I-04 | Info | The storage node takes the peer role and node ID from the certificate subject. The hub checks the URI SAN. | `services/storage/src/picket_storage/server.py:71-97`, `apps/hub/src/picket_hub/storage_client.py:62-66`. | Matches `docs/architecture.md:62-78`. The pair is safe only while the CA signs matching subject and SAN, and `pki.py:207-223` checks that at signing time. | No change. Keep the check in `pki sign`. |
| I-05 | Info | The sudoers rule gives the deploying user root-equivalent power through the helper. | `deploy/picket-root-helper`: `verb_install_file` (`:298`), `verb_write_unit` (`:521-530`), `validate_unit` (`:490-520`, `ExecStart` may name `/usr/bin` or `/opt/picket`), `verb_systemctl` (`:942-952`). | Read the verb table. The helper checks each argument, but the verbs can write arbitrary content under `/etc/picket` and `/opt/picket` and can start picket units. | Say in `security.md` that the rule is root-equivalent for its user. The current wording (a fixed verb table) reads as narrower. |
| I-06 | Info | Hub sign-in throttles live in memory and reset on restart. | `apps/hub/src/picket_hub/auth.py:604-648`, `app.py:118-121`. | Read the code. | Note the restart behavior in `security.md`. |
| I-07 | Info | The helper writes `/etc/sysusers.d/<name>.conf` without `O_NOFOLLOW`. | `deploy/picket-root-helper:449-455`. | Read the code. No verb can create a link in that directory, so the write cannot be redirected through the helper. | Use an `O_NOFOLLOW` open or check for a link first, as defense in depth. |

No high-severity issue was found.

## Claims in security.md that match the code

- **Session cookie flags.** `__Host-picket-session` with `Secure`, `HttpOnly` and `SameSite=Strict`
  (`apps/hub/src/picket_hub/app.py:326-328`, `config.py:59-60`). The plain `picket_session` name
  is used only when `secure_cookie` is false (`config.py:212`). The emergency cookie is set at
  `services/storage/src/picket_storage/emergency/app.py:51` and `:212`.
- **Session tokens.** Tokens are 32 random bytes. The database stores SHA-256 of the token
  (`apps/hub/src/picket_hub/auth.py:495-498`, `:513-535`). The emergency store does the same
  (`services/storage/src/picket_storage/accounts.py:164`, `:566-581`).
- **Session expiry.** For the hub, idle time is 12 hours and the absolute limit is 30 days (`config.py:56-57`, checked in
  `auth.py:525`). For the emergency store, idle time is 30 minutes and the absolute limit is 12 hours (`accounts.py:59-60`,
  `:597`).
- **Sign-out.** The hub deletes the row (`app.py:384-395`, `auth.py:537-539`). The emergency store
  deletes the row (`accounts.py:618-625`).
- **Origin and CSRF.** `check_origin` (`app.py:286-288`) runs on sign-in (`:358`), setup and
  sign-up (`accounts_api.py:164`, `:198`). `require_any_session` (`app.py:305-315`) checks Origin
  and the CSRF token for every method except GET, HEAD and OPTIONS. The token comparison uses
  `hmac.compare_digest`. The emergency store checks Origin and CSRF on unsafe routes
  (`emergency/app.py:84-98`, `:161-176`, `accounts.py:628-629`).
- **Argon2id.** The hub hashes passwords with `PasswordHasher()` and no arguments
  (`auth.py:37`). A dummy hash keeps the timing the same for unknown names (`auth.py:94`,
  `:97-107`). The installed library was not available to check its default type, so the
  Argon2id default is taken from the call, not from a test. The project requires
  `argon2-cffi>=23.1` (`apps/hub/pyproject.toml:15`).
- **Rate limits.** Sign-in allows 5 failures per 15 minutes for each name and address pair, and
  5 for each address. Re-authentication allows 5 per name (`auth.py:604-648`, `app.py:118-121`,
  `:357-374`). A name draws its own limit of 50 per 15 minutes from any address (`app.py:119`).
  Setup allows 5 per 15 minutes, and sign-up allows 5 per hour (`app.py:120-121`). The address
  comes from the TCP peer, or from the last `X-Forwarded-For` entry when the peer is loopback or
  `trust_forwarded_for` is set (`app.py:290-299`). The emergency store locks on failures
  (`accounts.py:61-67`).
  The case-variant bypass was checked and is not possible. The sign-in model accepts only
  lowercase names (`app.py:76`), so the keys are normalized.
- **Admin routes.** Every admin mutation uses `RecentAdmin` (`accounts_api.py:132-138`,
  `camera_admin.py:182-189`). Read routes use `Admin`.
- **Hub to node mTLS.** The hub requires the CA chain (`storage_client.py:55-57`). It checks
  that the node certificate has exactly one `urn:picket:node:storage:<id>` URI SAN that matches
  the configured node, at handshake and on each response (`:62-66`, `:96-101`).
- **Node mTLS.** The node verifies client certificates against `listen.client_ca`
  (`server.py:229-238`). Node routes refuse requests without a verified certificate (`:71-79`).
  Each route is limited to the roles it names (`:298-300`).
- **Certificate issuance.** `pki sign` requires the subject and the SAN to name the same node
  (`pki.py:207-223`). The node key is created on the node (`pki.py:178-186`). The CA key must be
  owned by the caller with mode 0600 (`pki.py:146`), and the CA directory is 0700 (`:155-156`).
- **Emergency snapshot.** The node checks the shape, a validity window of at most 24 hours, and
  the HMAC with a constant-time compare (`services/storage/src/picket_storage/identity_snapshot.py:17`,
  `:29-47`). It reads the HMAC key from a credential file and refuses group write, group execute
  and other-user bits (`:85-100`). Refreshes every five minutes were not traced on the hub side.
- **Emergency pages.** User-supplied strings pass through `html.escape` at the point of use
  (`emergency/pages.py:9`). Every interpolation in `pages.py` was read, and none lacked escaping.
  Static files come from a fixed table (`emergency/app.py:293-297`).
- **Path guards.** Live files match a fixed name pattern and are joined to a per-session
  directory (`apps/hub/src/picket_hub/live.py:44`, `:342-349`). Media IDs are validated as UUIDs
  (`app.py:600-606`), and the range header is matched against a fixed pattern (`app.py:47`).
  The web catch-all resolves the path and checks that it stays under the build root
  (`app.py:638-656`). Storage media paths come from the index row, not the request, and the
  resolved path must stay under the root (`services/storage/src/picket_storage/media_route.py:78-87`).
  Emergency segments are opened with `O_NOFOLLOW` and a `relative_to` check
  (`emergency/segments.py:76-88`). Restore checks member and clip paths (`backup.py:83-86`,
  `:89-95`). The manifest media root is used only after its marker matches the archive
  (`backup.py:395-404`). Retention resolves and checks paths (`retention.py:88`), but that code
  was not traced further. Helper paths must be absolute, normalized and free of `..`
  (`deploy/picket-root-helper:199-203`), must resolve under an allowed prefix (`:205-227`), and
  must not be symbolic links (`:224-225`).
- **Ingest identifiers.** Camera IDs are checked against the node configuration, and media IDs are
  UUIDs (`services/storage/src/picket_storage/ingest.py:76-99`). Published paths are built from
  those values (`publish.py:51-53`).
- **Camera credentials.** Credential files are written with mode 0600 (`cameras.py:165`). A
  `use_login_of` value must name an existing camera identifier and credential
  (`camera_api.py:169-170`, `:400-410`). The derived credential name is `camera-<id>`, and the
  ID is validated (`camera_api.py:535`). Error text is redacted with the password and user name
  (`cameras.py:303-305`, `:320-335`). Direct-mode probes pass the address on stdin, not in argv
  (`cameras.py:433-440`).
- **Restreamer.** RTSP listens on 127.0.0.1 only, WebRTC and SRTP are off, and there is no TCP
  control listener (`restreamer.py:131`, `:136-138`). The control socket sits in a directory
  set to 0700 (`:375-382`). The generated config is written with mode 0600 (`:147-152`).
  Camera URLs quote the user name and password (`:101-104`). Recorder sources must be loopback
  restreamer addresses (`services/storage/src/picket_storage/recorder.py:101-105`).
- **Subprocess calls.** No `shell=True` and no `os.system` in `apps/`, `services/` or `deploy/`.
  Every spawn passes an argument list (`cameras.py:418`, `recorder.py:247`, `restreamer.py:403`,
  `capture.py:314`, `alerts.py:67`, whose executable comes from configuration). The helper's
  package and unit actions use allowlists (`deploy/picket-root-helper:71-74`, `:567-575`,
  `:942-952`).
- **SQL.** Hub queries use fixed clause text and bound values (`auth.py:217`, `:254`, `:394`,
  `:482`, `:569`). Storage uses constant identifiers (`index.py:84`, `:88`, `:300`, `:333`). The
  `LIKE` pattern is escaped and its input is a validated UUID (`index.py:302`,
  `media_route.py:81`).
- **Size limits.** Hub: 256 KiB, checked before the request is handled, with 411 for chunked
  bodies (`apps/hub/src/picket_hub/app.py:50-51`, `:241-251`). Storage: 64 KiB default
  (`server.py:47`), with per-route limits (`camera_api.py:58`, 16 KiB; `ptz_node.py:50`, 4 KiB;
  `activity.py:23`, 512 KiB; `ingest.py:43`, 2 GiB). Chunked request bodies are refused
  (`server.py:344-347`).
- **Outbound URLs.** The hub contacts only configured storage node addresses (`storage_client.py:69-78`).
  Request values become path segments, not URLs (`capture.py:113`, `:126-127`, `:140`, `:148`).
  The hub's `source_url` is a constant (`app.py:44`, `:353`). Camera addresses must match a host
  and port pattern (`camera_api.py:62`, `config.py:249-250`).
- **Web client.** No `dangerouslySetInnerHTML`, `innerHTML`, `insertAdjacentHTML`, `eval`,
  `document.write` or `postMessage` listener in non-test code under `apps/web/src`. Outbound links
  use server or constant URLs (`pages/SettingsPage.tsx:75`, `pages/SystemPage.tsx:29`,
  `components/ClipCard.tsx:51`, `components/RecentClips.tsx:43`). The CSRF token is held in module
  memory (`api/client.ts:25-33`) and sent on unsafe methods (`:84`). No token is written to
  `localStorage` or `sessionStorage`. The `localStorage` uses are preference keys only (`audio.ts`,
  `capture.ts`, `sidebar.ts`, `theme.ts`, `ptz.ts`, `motion.ts`).
- **Deploy helper.** The helper refuses to run unless it is root (`deploy/picket-root-helper:965-969`).
  It refuses setuid, setgid and world-writable modes (`:241-247`). Owners and groups must be `root`
  or a `picket-` account (`:60`). Package and go2rtc installs require a SHA-256 from the helper's
  own table (`:431-447`, `:577-583`). Tree installs require a trusted owner (`:368-375`).
  The trusted UID is the sudo caller or root (`:151`).
- **Deploy file modes.** Extra credential sources are copied with mode 0600
  (`deploy/picket_deploy/extra_sources.py:87`). Deploy state is created with mode 0600 or 0700
  (`apply.py:30`, `:56`, `records.py:21-23`).

## Not reviewed

- Hub: `archive.py`, `nodes.py`, `contract_routes.py`, `db.py`, `preferences.py` beyond the audit and
  role checks, and the body of `live.py` beyond the file and grant paths. Hub `ptz.py` and `capture.py`
  beyond their authorization helpers. The hub config validation in `config.py` beyond the session and
  origin fields.
- Storage: `onvif.py` (response parsing), `ptz_node.py`, `live_relay.py`, `emergency/ptz.py`,
  `emergency/live.py`, `ingest.py` and `publish.py` beyond path construction, `index.py`,
  `recovery.py`, `retention.py` beyond path resolution, `state.py`, `service.py`, and most of
  `camera_api.py`.
- Emergency pages. The security headers are defined in `emergency/http.py:43`, but their
  application on every return path was not traced.
- Deploy tool: `descriptor.py`, `plan.py`, `apply.py` beyond file modes, `upgrade.py`, `bootstrap.py`,
  `host.py`, `component.py`, `unit.py`, `packages.py`, `preflight.py`.
- Root helper. Not traced: the body of `verb_install_restreamer`, `install-tree` copying,
  `verb_run_component` for actions other than restore, and media root registration.
- Web. Not traced: the authentication flow in `auth.tsx`, the account pages, React components
  beyond the listed sinks, and the import pages.
- Tests and fixtures were not reviewed, and no test was run.
- Runtime behavior of any of the above, including the TLS configuration of a deployed node, the
  effect of the sudoers rule on a real host, and the Argon2 default in the pinned library.

## Follow-up items

1. Decide the revocation model (F-01). Enforce the list on the storage node and hub, or document
   that a leaked node key stays valid until expiry.
2. Fix the sudoers helper path check and print a root-owned installed path (F-02).
3. Validate manifest names in `restore` (F-03).
4. Decide the per-name lockout policy and document it (F-04).
5. Test the headers on unhandled 500 responses in a scratch app (F-06).
6. Correct the `security.md` wording listed under F-05, I-03, I-05 and I-06.
7. Review the not-reviewed areas above, starting with `archive.py`, `onvif.py` and the helper
   verbs `install-tree` and `install-restreamer`.

## Resolution

Status on the development branch after the review. Line numbers above refer to the baseline
commit, not to the fixed code.

| Finding | Resolution |
| --- | --- |
| F-01 | Revocation list enforced by the storage node and the hub. |
| F-02 | Helper path check fixed; the installed path is root-owned. |
| F-03 | Restore validates the configuration names from the manifest. |
| F-04 | The per-name cap no longer refuses a source address that has not failed for that name. |
| F-05 | `security.md` states which account changes need a recent sign-in. |
| F-06 | Unhandled errors return the security headers. |
| I-01 | Documented trade-off, unchanged. |
| I-02 | Camera probe, discover and test calls write an audit row. |
| I-03 | `security.md` states that personal settings are not audited. |
| I-04 | No change, as recommended. |
| I-05 | `security.md` states that the helper rule is root-equivalent for its user. |
| I-06 | `security.md` states that sign-in throttles reset on restart. |
| I-07 | The helper writes `sysusers` files without following a link. |

Item 7 of the follow-up list, a review of the areas not covered here, is still open.

