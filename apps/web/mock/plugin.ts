// Mock hub for `npm run dev:mock`. It answers the MVP subset of /api/v1 in memory so the
// interface runs without the hub. Data is synthetic; nothing here is a real credential.
import { randomBytes, randomUUID } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { join } from 'node:path';
import type { Plugin } from 'vite';
import * as fx from './fixtures.ts';
import { Accounts, Refusal, publicUser, type MockUser, type MockSession, type Role } from './accounts.ts';

const MEDIA_DIR = join(import.meta.dirname, 'media');
const SEG_COUNT = 30;
const SEG_SECONDS = 2;
const LIVE_CACHED_GOP_CHUNKS = 250;
const LIVE_FRAGMENT_INTERVAL_MS = 1000 / 62;
const LIVE_CHUNKS_PER_FRAGMENT = SEG_SECONDS * 62;
const RETENTION_MS = 30 * 24 * 3600_000;
const LIVE_HD_JOIN_DELAY_MS = 1200;

const DEMO_USER = 'demo';
const DEMO_PASSWORD = 'demo-password-123';

// PICKET_MOCK_ROLE=viewer|operator|admin picks the demo user's role (default admin).
// PICKET_MOCK_UNAVAILABLE=events,exports answers 501 for those routes, to see the
// "Not available yet" state. Names: events, exports, ptz, users, nodes, health-overview,
// about, notifications, appearance. The timeline markers and the Recent clips list use
// events and exports; the movement panel uses ptz (the Garage camera reports PTZ).
// PICKET_MOCK_FIRST_RUN=1 starts with no account; the setup token is printed at start.
// PICKET_MOCK_REAUTH=1 makes every admin change ask for the password first.
// Camera management: a password of "wrong-password" is refused by the probe, an address
// starting with 192.0.2.99 fails the stream test, and the camera ID "partial-demo" is
// accepted by the storage node only (207 with the vision node unreachable). Removing
// "partial-demo" answers 207 failed (the storage node did not answer, the camera stays),
// and an ID that starts with "pinned" is refused with 409 defined_by_operator.
// Port discovery: "Find ports" answers 554 rtsp and 5000 onvif for any host; an address starting
// with 192.0.2.98 has no open port, so its probe answers 422 onvif_port_not_found. A bare host
// (no port) is refused on save with port_required, as the storage node does.
const ROLE = ['viewer', 'operator'].includes(process.env.PICKET_MOCK_ROLE ?? '') ? process.env.PICKET_MOCK_ROLE! : 'admin';
const UNAVAILABLE = new Set((process.env.PICKET_MOCK_UNAVAILABLE ?? '').split(',').map((x) => x.trim()).filter(Boolean));
const liveMp4Cache = new Map<string, { init: Buffer; fragments: Buffer[] }>();

function mp4Boxes(data: Buffer) {
  const boxes: Array<{ offset: number; size: number; type: string }> = [];
  for (let offset = 0; offset + 8 <= data.length;) {
    let size = data.readUInt32BE(offset);
    const type = data.toString('ascii', offset + 4, offset + 8);
    if (size === 1) {
      if (offset + 16 > data.length) break;
      size = Number(data.readBigUInt64BE(offset + 8));
    } else if (size === 0) size = data.length - offset;
    if (size < 8 || offset + size > data.length) break;
    boxes.push({ offset, size, type });
    offset += size;
  }
  return boxes;
}

function loadLiveMp4(file: string) {
  let cached = liveMp4Cache.get(file);
  if (cached) return cached;
  const data = readFileSync(file);
  const boxes = mp4Boxes(data);
  const firstMoof = boxes.find((box) => box.type === 'moof');
  if (!firstMoof) throw new Error('The mock live MP4 has no media fragments.');
  const fragments: Buffer[] = [];
  let start = firstMoof.offset;
  for (const box of boxes) {
    if (box.type === 'moof' && box.offset > start) {
      fragments.push(data.subarray(start, box.offset));
      start = box.offset;
    }
  }
  if (start < data.length) fragments.push(data.subarray(start));
  if (fragments.length === 0) throw new Error('The mock live MP4 has no media fragments.');
  cached = { init: data.subarray(0, firstMoof.offset), fragments };
  liveMp4Cache.set(file, cached);
  return cached;
}

function resequence(fragment: Buffer, sequence: number) {
  const copy = Buffer.from(fragment);
  const moof = mp4Boxes(copy).find((box) => box.type === 'moof');
  if (!moof) return copy;
  const nested = mp4Boxes(copy.subarray(moof.offset + 8, moof.offset + moof.size));
  const mfhd = nested.find((box) => box.type === 'mfhd');
  if (mfhd) copy.writeUInt32BE(sequence, moof.offset + 8 + mfhd.offset + 12);
  return copy;
}

// Camera management changes this list in memory. Logins are never stored: the mock only
// remembers that one was set.
const CAMERAS: { id: string; name: string; profile: 'main' | 'sub'; ptz?: boolean; vendor?: string }[] = [
  { id: 'cam01', name: 'Front door', profile: 'sub' },
  { id: 'cam02', name: 'Garage', profile: 'sub', ptz: true },
];

/** Command IDs of PTZ requests, so a repeat answers "duplicate" as the contract says. */
const seenPtz = new Set<string>();

/** The fixed answer of the mock's port discovery; see the header for the silent host. */
function mockDiscovery(address: string) {
  const ports = address.startsWith('192.0.2.98')
    ? []
    : [
        { port: 554, protocol: 'rtsp', function: 'RTSP stream control', detail: 'RTSP/1.0 200 OK' },
        { port: 5000, protocol: 'onvif', function: 'ONVIF device service', detail: '' },
      ];
  const onvif = ports.find((p) => p.protocol === 'onvif');
  return { address, onvif_port: onvif?.port ?? null, ports };
}

const ALL_ACTIONS = ['view_live', 'view_archive', 'export', 'ptz', 'review'];

/** Admins and operators see every camera; a viewer sees the cameras it has grants for. */
function visibleCameras(u: MockUser) {
  if (!u.roles.includes('viewer')) return CAMERAS;
  return CAMERAS.filter((c) => u.grants.some((g) => g.camera_id === c.id));
}

function cameraBody(c: { id: string; name: string; profile?: string; ptz?: boolean }, u: MockUser) {
  const isAdmin = u.roles.includes('admin');
  const actions = u.roles.includes('viewer') ? (u.grants.find((g) => g.camera_id === c.id)?.actions ?? []) : ALL_ACTIONS;
  return {
    id: c.id,
    name: c.name,
    group_id: null,
    capabilities: { ptz: c.ptz === true, zoom: c.ptz === true, presets: c.ptz === true },
    state: {
      capture: 'capturing',
      recording: 'recording',
      detection: 'off',
      node_reachable: true,
      offline_since_utc: null,
      last_segment_utc: new Date().toISOString().replace(/\.\d+Z$/, 'Z'),
      as_of_utc: new Date().toISOString().replace(/\.\d+Z$/, 'Z'),
      stale: false,
    },
    actions,
    ...(isAdmin ? { storage_profile: c.profile ?? 'sub' } : {}),
    ...(isAdmin ? { nodes: { vision_node_id: 'vision-1', storage_node_id: 'storage-1' } } : {}),
  };
}

const iso = (ms: number) => new Date(Math.floor(ms / 1000) * 1000).toISOString().replace('.000Z', 'Z');

/**
 * Synthetic coverage: hours with h%5==2 lose minutes 12-31, hours with h%7==3 are uncertain at 40-50.
 * Recorded time carries one segment per span with its audio flag: hours with h%4==1 have short audio
 * (false), hours with h%9==6 have no audio track (null), the rest is complete.
 */
export function coverage(fromMs: number, toMs: number) {
  const HOUR = 3600_000;
  const MIN = 60_000;
  const edge = Date.now() - RETENTION_MS;
  type Seg = { media_id: string; start_utc: string; duration_ms: number; audio_complete: boolean | null };
  const out: { start_utc: string; end_utc: string; state: string; segments?: Seg[] }[] = [];
  const push = (s: number, e: number, state: string, audio?: boolean | null) => {
    s = Math.max(s, fromMs);
    e = Math.min(e, toMs);
    if (e <= s) return;
    const last = out[out.length - 1];
    const seg = audio === undefined ? undefined : { media_id: `mock-${s}`, start_utc: iso(s), duration_ms: e - s, audio_complete: audio };
    const sameAudio = last?.segments ? last.segments[last.segments.length - 1]?.audio_complete === (audio ?? null) : audio === undefined;
    if (last && last.state === state && last.end_utc === iso(s) && sameAudio) {
      last.end_utc = iso(e);
      if (seg) last.segments?.push(seg);
    } else out.push({ start_utc: iso(s), end_utc: iso(e), state, ...(seg ? { segments: [seg] } : {}) });
  };
  const audioOf = (hour: number): boolean | null => (hour % 4 === 1 ? false : hour % 9 === 6 ? null : true);
  for (let h = Math.floor(fromMs / HOUR) * HOUR; h < toMs; h += HOUR) {
    const hour = Math.floor(h / HOUR);
    const a = audioOf(hour);
    if (h + HOUR <= edge) {
      push(h, h + HOUR, 'gap');
    } else if (hour % 5 === 2) {
      push(h, h + 12 * MIN, 'recorded', a);
      push(h + 12 * MIN, h + 32 * MIN, 'gap');
      push(h + 32 * MIN, h + HOUR, 'recorded', a);
    } else if (hour % 7 === 3) {
      push(h, h + 40 * MIN, 'recorded', a);
      push(h + 40 * MIN, h + 50 * MIN, 'uncertain');
      push(h + 50 * MIN, h + HOUR, 'recorded', a);
    } else {
      push(h, h + HOUR, 'recorded', a);
    }
  }
  return out;
}

/**
 * HLS playlist over the looping test clip (30 segments of 2 s). The clip repeats, so a
 * discontinuity marks each wrap. Program date times anchor the segments to wall clock:
 * the live window uses the real clock, the archive window starts at `startMs`.
 */
function m3u8(first: number, count: number, opts: { live: boolean; startMs?: number }) {
  const lines = ['#EXTM3U', '#EXT-X-VERSION:3', `#EXT-X-TARGETDURATION:${SEG_SECONDS}`, `#EXT-X-MEDIA-SEQUENCE:${first}`];
  if (opts.live) lines.push(`#EXT-X-DISCONTINUITY-SEQUENCE:${Math.ceil(first / SEG_COUNT)}`);
  for (let k = first; k < first + count; k++) {
    if (k % SEG_COUNT === 0 && k !== first) lines.push('#EXT-X-DISCONTINUITY');
    const pdt = opts.startMs !== undefined ? opts.startMs + (k - first) * SEG_SECONDS * 1000 : k * SEG_SECONDS * 1000;
    lines.push(`#EXT-X-PROGRAM-DATE-TIME:${new Date(pdt).toISOString()}`);
    lines.push(`#EXTINF:${SEG_SECONDS}.0,`, `/api/v1/mock-media/seg${k % SEG_COUNT}.mpegts`);
  }
  if (!opts.live) lines.push('#EXT-X-ENDLIST');
  return lines.join('\n') + '\n';
}

export function mockHub(): Plugin {
  const accounts = new Accounts(
    process.env.PICKET_MOCK_FIRST_RUN === '1' ? null : { user: DEMO_USER, password: DEMO_PASSWORD, role: ROLE as Role },
    process.env.PICKET_MOCK_REAUTH === '1',
  );
  const liveReaders = new Map<string, Set<ServerResponse>>();
  const liveSessions = new Map<string, Record<string, unknown>>();
  let liveHdIdleSeconds = 10800;
  if (ROLE === 'viewer') {
    const demo = accounts.users[0];
    if (demo) demo.grants = CAMERAS.map((c) => ({ camera_id: c.id, actions: ['view_live', 'view_archive'] }));
  }

  function send(res: ServerResponse, status: number, body?: unknown, headers: Record<string, string> = {}) {
    res.statusCode = status;
    for (const [k, v] of Object.entries(headers)) res.setHeader(k, v);
    if (body === undefined) return res.end();
    res.setHeader('Content-Type', typeof body === 'string' ? 'application/vnd.apple.mpegurl' : 'application/json');
    res.end(typeof body === 'string' ? body : JSON.stringify(body));
  }
  const err = (res: ServerResponse, status: number, code: string, message: string) =>
    send(res, status, { code, message, request_id: randomBytes(4).toString('hex') });

  async function readJson(req: IncomingMessage): Promise<Record<string, unknown>> {
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    try {
      return JSON.parse(Buffer.concat(chunks).toString('utf8')) as Record<string, unknown>;
    } catch {
      return {};
    }
  }

  function sessionOf(req: IncomingMessage): { token: string; session: MockSession } | null {
    const m = /(?:^|; )mock-session=([^;]+)/.exec(req.headers.cookie ?? '');
    const token = m?.[1];
    const session = token ? accounts.sessions.get(token) : undefined;
    return token && session ? { token, session } : null;
  }

  const cookie = (token: string) => ({ 'Set-Cookie': `mock-session=${token}; HttpOnly; SameSite=Strict; Path=/` });

  return {
    name: 'picket-mock-hub',
    apply: 'serve',
    configureServer(server) {
      server.config.logger.info(
        accounts.setupRequired
          ? `  mock hub: first-run mode, setup token ${accounts.setupToken}`
          : `  mock hub: sign in as "${DEMO_USER}" with password "${DEMO_PASSWORD}"`,
      );
      if (!existsSync(join(MEDIA_DIR, 'seg0.mpegts'))) {
        server.config.logger.warn('  mock hub: no test video yet, run `npm run mock:media` (needs ffmpeg)');
      }

      server.middlewares.use('/api/v1', (req, res, next) => {
        void (async () => {
          const url = new URL(req.url ?? '/', 'http://mock');
          const path = url.pathname;
          const method = req.method ?? 'GET';
          try {
            await route(req, res, url, path, method);
          } catch (e) {
            if (e instanceof Refusal) return err(res, e.status, e.code, e.message);
            throw e;
          }
        })().catch(next);
      });

      async function route(req: IncomingMessage, res: ServerResponse, url: URL, path: string, method: string) {
      if (path === '/health') return send(res, 200, { ready: true });

      if (path === '/setup/state' && method === 'GET') {
        return send(res, 200, {
          setup_required: accounts.setupRequired,
          registration: accounts.setupRequired ? 'disabled' : accounts.registration,
        });
      }
      if (path === '/setup/admin' && method === 'POST') {
        const { token, session } = accounts.setupAdmin(await readJson(req));
        return send(res, 201, accounts.sessionInfo(session), cookie(token));
      }
      if (path === '/signup' && method === 'POST') {
        accounts.signUp(await readJson(req));
        return send(res, 202, { status: 'pending_approval' });
      }
      if (path === '/session' && method === 'POST') {
        const { token, session } = accounts.signIn(await readJson(req));
        return send(res, 200, accounts.sessionInfo(session), cookie(token));
      }

      const sess = sessionOf(req);
      if (!sess) return err(res, 401, 'unauthorized', 'Sign in first.');
      const { session } = sess;
      if (method !== 'GET' && req.headers['x-csrf-token'] !== session.csrf) {
        return err(res, 403, 'csrf_failed', 'The CSRF token is missing or wrong.');
      }
      const user = accounts.byId(session.userId);

      if (path === '/session' && method === 'DELETE') {
        accounts.sessions.delete(sess.token);
        return send(res, 204, undefined, { 'Set-Cookie': 'mock-session=; Max-Age=0; Path=/' });
      }
      if (path === '/me' && method === 'GET') {
        return send(res, 200, {
          id: user.id,
          user_name: user.user_name,
          display_name: user.display_name,
          roles: user.roles,
          totp_enabled: false,
          must_change_password: user.must_change_password,
          session: accounts.sessionInfo(session),
        });
      }
      if (path === '/me/password' && method === 'PUT') {
        accounts.changePassword(session, await readJson(req));
        return send(res, 200, accounts.sessionInfo(session));
      }
      // A session that must change its password may do nothing else.
      if (session.state !== 'active') return err(res, 401, 'unauthorized', 'Change the password first.');
      if (path === '/session/reauth' && method === 'POST') {
        accounts.reauth(session, await readJson(req));
        return send(res, 200, accounts.sessionInfo(session));
      }

      const staff = !user.roles.includes('viewer');
      const adminOnly = user.roles.includes('admin');
      const gate = (name: string, allowedHere: boolean, body: () => unknown) => {
        if (UNAVAILABLE.has(name)) return err(res, 501, 'not_implemented', 'Not implemented yet.');
        if (!allowedHere) return err(res, 403, 'forbidden', 'Your role may not do this.');
        return send(res, 200, body());
      };

      if (path === '/settings/live' && method === 'GET') {
        if (!adminOnly) return err(res, 403, 'forbidden', 'Your role may not do this.');
        return send(res, 200, { hd_idle_seconds: liveHdIdleSeconds });
      }
      if (path === '/settings/live' && method === 'PUT') {
        if (!adminOnly) return err(res, 403, 'forbidden', 'Your role may not do this.');
        accounts.requireRecent(session);
        const body = await readJson(req);
        const seconds = body.hd_idle_seconds;
        if (!Number.isInteger(seconds) || (seconds !== 0 && ((seconds as number) < 300 || (seconds as number) > 604800))) {
          return err(res, 422, 'invalid_field', 'hd_idle_seconds must be 0 or between 300 and 604800.');
        }
        liveHdIdleSeconds = seconds as number;
        return send(res, 200, { hd_idle_seconds: liveHdIdleSeconds });
      }
      if (path === '/live-pools' && method === 'GET') {
        if (!adminOnly) return err(res, 403, 'forbidden', 'Your role may not do this.');
        const pools = visibleCameras(user).map((camera) => {
          const sessions = [...liveSessions.values()].filter((item) => item.camera_id === camera.id);
          const hd = sessions.find((item) => item.hd_state === 'ready' || item.hd_state === 'starting' || item.hd_state === 'unavailable');
          return {
            camera_id: camera.id,
            sd_state: sessions.length ? 'ready' : 'idle',
            sd_viewers: sessions.length,
            hd_state: hd?.hd_state ?? 'idle',
            hd_viewers: sessions.filter((item) => item.hd_state === 'ready').length,
            hd_idle_seconds: liveHdIdleSeconds,
            hd_last_viewer_utc: sessions.length ? iso(Date.now()) : null,
            hd_idle_deadline_utc: sessions.length || liveHdIdleSeconds === 0 ? null : iso(Date.now() + liveHdIdleSeconds * 1000),
            hd_reason: hd?.hd_reason ?? null,
          };
        });
        return send(res, 200, { pools });
      }

      // Appearance and per-user settings: stored in memory, motion, time zone and capture defaults kept
      // when a write omits them.
      if (path === '/settings/appearance' && method === 'PUT') {
        if (!adminOnly) return err(res, 403, 'forbidden', 'This needs the admin role.');
        const b = await readJson(req);
        Object.assign(fx.appearance, b, {
          motion: b.motion ?? fx.appearance.motion,
          time_zone: b.time_zone ?? fx.appearance.time_zone,
          capture: b.capture ?? fx.appearance.capture,
        });
        return send(res, 200, fx.appearance);
      }
      if (path === '/me/notifications' && method === 'PUT') {
        const b = (await readJson(req)) as { ntfy?: { enabled?: boolean }; browser?: object; categories?: object };
        if (b.ntfy?.enabled) return err(res, 422, 'channel_unavailable', 'This hub has no ntfy server.');
        Object.assign(fx.myNotifications, {
          ...b,
          categories: { ...fx.myNotifications.categories, ...(b.categories ?? {}) },
          ntfy: { ...fx.myNotifications.ntfy, ...b.ntfy },
          browser: { ...fx.myNotifications.browser, ...b.browser },
        });
        return send(res, 200, fx.myNotifications);
      }
      if (path === '/me/settings') {
        const current = fx.mySettings.get(user.id) ?? fx.defaultSettings();
        if (method === 'PUT') {
          const b = await readJson(req);
          fx.mySettings.set(user.id, { ...current, ...b, motion: 'motion' in b ? b.motion : current.motion });
        }
        return send(res, 200, fx.mySettings.get(user.id) ?? current);
      }

      if (path === '/users' || path.startsWith('/users/') || path === '/grants' || path === '/settings/registration') {
        if (UNAVAILABLE.has('users')) return err(res, 501, 'not_implemented', 'Not implemented yet.');
        if (!adminOnly) return err(res, 403, 'forbidden', 'Your role may not do this.');
        if (method !== 'GET') accounts.requireRecent(session);
        const cameraIds = CAMERAS.map((c) => c.id);
        if (path === '/users' && method === 'GET') {
          const status = url.searchParams.get('status');
          const list = accounts.users.filter((u) => !status || u.status === status).map(publicUser);
          return send(res, 200, { users: list, next_cursor: null });
        }
        if (path === '/users' && method === 'POST') return send(res, 201, publicUser(accounts.create(await readJson(req))));
        if (path === '/grants' && method === 'GET') return send(res, 200, accounts.grantPage(url.searchParams.get('user_id')));
        if (path === '/settings/registration') {
          if (method === 'PUT') {
            const b = await readJson(req);
            if (b.registration !== 'approval' && b.registration !== 'disabled') return err(res, 400, 'bad_request', 'registration must be approval or disabled.');
            accounts.registration = b.registration;
          }
          return send(res, 200, { registration: accounts.registration });
        }
        const m = /^\/users\/([^/]+)(\/[a-z-]+)?$/.exec(path);
        if (m) {
          const id = decodeURIComponent(m[1] ?? '');
          const sub = m[2] ?? '';
          if (sub === '' && method === 'GET') return send(res, 200, publicUser(accounts.byId(id)));
          if (sub === '' && method === 'PATCH') return send(res, 200, publicUser(accounts.patch(id, await readJson(req))));
          if (sub === '' && method === 'DELETE') return (accounts.remove(id), send(res, 204));
          if (sub === '/approve' && method === 'POST') return send(res, 200, publicUser(accounts.approve(id, await readJson(req), cameraIds)));
          if (sub === '/reject' && method === 'POST') return (accounts.reject(id), send(res, 204));
          if (sub === '/password-reset' && method === 'POST') return (accounts.resetPassword(id, await readJson(req)), send(res, 204));
          if (sub === '/sessions' && method === 'DELETE') return (accounts.endSessions(id), send(res, 204));
          if (sub === '/grants' && method === 'PUT') return send(res, 200, accounts.setGrants(id, await readJson(req), cameraIds));
        }
        return err(res, 404, 'not_found', 'No such route.');
      }


      /** Camera management for admins: the mock checks shapes and answers like the hub, and keeps no login. */
      async function cameraAdmin(
        what: 'probe' | 'test' | 'create' | 'patch' | 'credentials' | 'delete' | 'discover',
        req: IncomingMessage,
        res: ServerResponse,
        user: MockUser,
        session: MockSession,
        target?: (typeof CAMERAS)[number],
        url?: URL,
      ) {
        if (!user.roles.includes('admin')) return err(res, 403, 'forbidden', 'Your role may not do this.');
        if (what !== 'patch') accounts.requireRecent(session);
        if (what === 'delete') {
          if (!target || !url) return err(res, 404, 'not_found', 'No such camera.');
          if (url.searchParams.get('keep_footage') === undefined || !['true', 'false'].includes(url.searchParams.get('keep_footage') ?? '')) {
            return err(res, 400, 'invalid_request', 'keep_footage is required.');
          }
          if (url.searchParams.get('keep_footage') === 'false') return err(res, 422, 'footage_removal_unsupported', 'Removing footage with a camera is not supported yet.');
          if (target.id.startsWith('pinned')) return err(res, 409, 'defined_by_operator', 'An operator drop-in defines this camera.');
          const gone = [{ node_id: 'storage-1', role: 'storage', outcome: 'unreachable', code: 'node_unreachable', message: 'the storage node did not answer' }];
          if (target.id === 'partial-demo') return send(res, 207, { status: 'failed', camera: cameraBody(target, user), nodes: gone });
          CAMERAS.splice(CAMERAS.indexOf(target), 1);
          return send(res, 200, { status: 'complete', camera: null, nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }] });
        }
        const b = await readJson(req);
        if (what === 'discover') {
          if (typeof b.address !== 'string' || !/^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$/.test(b.address)) {
            return err(res, 400, 'invalid_request', 'Give a host or host:port.');
          }
          return send(res, 200, mockDiscovery(b.address));
        }
        const conn = (b.connection ?? {}) as Record<string, unknown>;
        const loginOk = typeof conn.address === 'string' && (conn.use_login_of !== undefined || (typeof conn.username === 'string' && typeof conn.password === 'string'));
        if (what === 'probe' || what === 'test' || what === 'create') {
          if (what !== 'test' || b.camera_id === undefined) {
            if (!loginOk) return err(res, 400, 'invalid_request', 'Give an address and a login.');
          }
        }
        if (what === 'probe') {
          if (conn.password === 'wrong-password') return err(res, 422, 'auth_failed', 'The camera refused the login.');
          const address = String(conn.address ?? '');
          const discovery = address.includes(':') ? null : mockDiscovery(address);
          if (discovery && discovery.onvif_port === null) return err(res, 422, 'onvif_port_not_found', 'No ONVIF port answered on this host.');
          return send(res, 200, {
            discovery,
            probed_by_node_id: 'storage-1',
            device: { manufacturer: 'Example', model: 'Mock-1' },
            profiles: [
              { token: 'profile_1', name: 'Main stream', codec: 'h264', width: 1920, height: 1080, frame_rate: 15, bit_rate_bps: 2_000_000 },
              { token: 'profile_2', name: 'Sub stream', codec: 'h264', width: 640, height: 360, frame_rate: 10, bit_rate_bps: 256_000 },
            ],
            capabilities: { ptz: false, zoom: false, presets: false, audio: true },
            suggested: { main: 'profile_1', secondary: 'profile_2' },
          });
        }
        if (what === 'test') {
          const bad = typeof conn.address === 'string' && conn.address.startsWith('192.0.2.99');
          const sub = b.profile !== 'main';
          return send(res, 200, {
            node_id: 'storage-1',
            ok: !bad,
            duration_ms: 2400,
            ...(bad
              ? { failure: { code: 'stream_unreadable', message: 'No video arrived within 5 seconds.' } }
              : { codec: 'h264', width: sub ? 640 : 1920, height: sub ? 360 : 1080, frame_rate: sub ? 10 : 15 }),
          });
        }
        if (what === 'create') {
          const id = String(b.id ?? '');
          if (!/^[a-z0-9][a-z0-9-]{0,31}$/.test(id) || typeof b.name !== 'string' || b.name === '') {
            return err(res, 400, 'invalid_request', 'The camera ID or name is not valid.');
          }
          if (CAMERAS.some((c) => c.id === id)) return err(res, 409, 'camera_exists', 'a camera with this id exists');
          if (!String(conn.address ?? '').includes(':')) {
            return send(res, 207, { status: 'failed', camera: null, nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'refused', code: 'port_required', message: 'Give the camera address with its port.' }] });
          }
          const storage = (b.storage ?? {}) as Record<string, unknown>;
          const profile = storage.profile === 'main' || storage.profile === 'primary' ? 'main' : 'sub';
          const created = { id, name: b.name, profile } as (typeof CAMERAS)[number];
          CAMERAS.push(created);
          const nodes: Record<string, unknown>[] = [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }];
          if (id === 'partial-demo') {
            nodes.push({ node_id: 'vision-1', role: 'vision', outcome: 'unreachable', code: 'node_unreachable', message: 'the vision node cannot be reached' });
            return send(res, 207, { status: 'partial', camera: cameraBody(created, user), nodes });
          }
          return send(res, 201, { status: 'complete', camera: cameraBody(created, user), nodes });
        }
        if (!target) return err(res, 404, 'not_found', 'No such camera.');
        if (what === 'patch') {
          if (Object.keys(b).length === 0) return err(res, 400, 'invalid_request', 'Give at least one field.');
          const allowed = ['name', 'group_id', 'storage_profile', 'address', 'vendor'];
          if (Object.keys(b).some((k) => !allowed.includes(k))) return err(res, 400, 'invalid_request', 'Unknown field.');
          if (typeof b.address === 'string' && !b.address.includes(':')) return err(res, 400, 'port_required', 'Give the camera address with its port.');
          if (typeof b.name === 'string' && b.name !== '') target.name = b.name;
          if (b.storage_profile === 'main' || b.storage_profile === 'primary') target.profile = 'main';
          if (b.storage_profile === 'sub' || b.storage_profile === 'secondary') target.profile = 'sub';
          if (typeof b.vendor === 'string') target.vendor = b.vendor;
          return send(res, 200, cameraBody(target, user));
        }
        const login = b as Record<string, unknown>;
        if (login.use_login_of === undefined && !(typeof login.username === 'string' && typeof login.password === 'string')) {
          return err(res, 400, 'invalid_request', 'Give a login.');
        }
        return send(res, 200, { status: 'complete', camera: cameraBody(target, user), nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }] });
      }

      const cameras = visibleCameras(user);
      if (method === 'GET') {
        const cameraList = cameras.map((c) => cameraBody(c, user));
        switch (path) {
          case '/events': return gate('events', true, () => {
            const q = url.searchParams;
            const from = q.get('from') ? Date.parse(q.get('from') as string) : -Infinity;
            const to = q.get('to') ? Date.parse(q.get('to') as string) : Infinity;
            const limit = Math.min(500, Number(q.get('limit')) || 100);
            const list = fx
              .events(cameras.map((c) => c.id))
              .filter((e) => (!q.get('camera_id') || e.camera_id === q.get('camera_id')) && (!q.get('severity') || e.severity === q.get('severity')) && (!q.get('source') || e.source === q.get('source')))
              .filter((e) => Date.parse(e.start_utc) >= from && Date.parse(e.start_utc) < to)
              .sort((a, b) => Date.parse(b.start_utc) - Date.parse(a.start_utc));
            return { events: list.slice(0, limit), next_cursor: list.length > limit ? 'more' : null };
          });
          case '/exports': return gate('exports', true, () => fx.exportList(cameras.map((c) => c.id), user.id));
          case '/nodes': return gate('nodes', adminOnly, () => ({ nodes: fx.nodes() }));
          case '/health/overview': return gate('health-overview', staff, () => fx.overview(cameraList));
          case '/about': return gate('about', true, () => fx.about);
          case '/settings/appearance': return gate('appearance', true, () => fx.appearance);
          case '/me/notifications': return gate('notifications', true, () => fx.myNotifications);
        }
      }
      if (path === '/cameras/probe' && method === 'POST') return cameraAdmin('probe', req, res, user, session);
      if (path === '/cameras/test' && method === 'POST') return cameraAdmin('test', req, res, user, session);
      if (path === '/cameras/discover' && method === 'POST') return cameraAdmin('discover', req, res, user, session);
      if (path === '/cameras' && method === 'POST') return cameraAdmin('create', req, res, user, session);

      if (path === '/cameras' && method === 'GET') {
        return send(res, 200, { cameras: cameras.map((c) => cameraBody(c, user)), next_cursor: null });
      }

      const cam = /^\/cameras\/([^/]+)(\/.*)?$/.exec(path);
      if (cam) {
        const camera = cameras.find((c) => c.id === cam[1]);
        if (!camera) return err(res, 404, 'not_found', 'No such camera.');
        const sub = cam[2] ?? '';
        if (sub === '' && method === 'GET') return send(res, 200, cameraBody(camera, user));
        if (sub === '' && method === 'PATCH') return cameraAdmin('patch', req, res, user, session, camera);
        if (sub === '' && method === 'DELETE') return cameraAdmin('delete', req, res, user, session, camera, url);
        // The hub answers 404 when no recording runs on the camera; the mock keeps none, so it says the same.
        if (sub === '/capture' && method === 'GET') return err(res, 404, 'capture_not_active', 'No recording is running on this camera.');
        if (sub === '/ptz' && method === 'POST') {
          if (UNAVAILABLE.has('ptz')) return err(res, 501, 'not_implemented', 'Not implemented yet.');
          const actions = camera ? cameraBody(camera, user).actions : [];
          if (!actions.includes('ptz')) return err(res, 403, 'forbidden', 'Your account may not move this camera.');
          if (!camera.ptz) return err(res, 409, 'ptz_unsupported', 'This camera does not report PTZ.');
          const b = await readJson(req);
          const id = typeof b.command_id === 'string' ? b.command_id : '';
          const inRange = (v: unknown) => v === undefined || (typeof v === 'number' && v >= -1 && v <= 1);
          const bad =
            !/^[0-9a-f-]{36}$/i.test(id) ||
            !['move', 'stop', 'recall_preset'].includes(String(b.action)) ||
            !inRange(b.pan) || !inRange(b.tilt) || !inRange(b.zoom) ||
            (b.action === 'move' && !(Number.isInteger(b.duration_ms) && (b.duration_ms as number) >= 1 && (b.duration_ms as number) <= 5000)) ||
            (b.action === 'recall_preset' && !/^[A-Za-z0-9_-]{1,64}$/.test(String(b.preset_id ?? '')));
          if (bad) return err(res, 400, 'invalid_request', 'The PTZ command is not valid.');
          const duplicate = seenPtz.has(id);
          seenPtz.add(id);
          if (seenPtz.size > 1000) seenPtz.clear();
          return send(res, 202, { command_id: id, outcome: duplicate ? 'duplicate' : 'accepted' });
        }
        if (sub === '/presets' && method === 'GET') {
          if (UNAVAILABLE.has('ptz')) return err(res, 501, 'not_implemented', 'Not implemented yet.');
          if (!camera.ptz) return err(res, 409, 'ptz_unsupported', 'This camera does not report PTZ.');
          return send(res, 200, { presets: [{ id: 'gate', name: 'Gate' }, { id: 'driveway', name: 'Driveway' }, { id: 'door', name: 'Side door' }] });
        }
        if (sub === '/presets' && method === 'POST') {
          // The mock keeps no preset store: a save answers with the name it was given.
          if (UNAVAILABLE.has('ptz')) return err(res, 501, 'not_implemented', 'Not implemented yet.');
          if (!camera.ptz) return err(res, 409, 'ptz_unsupported', 'This camera does not report PTZ.');
          const b = await readJson(req);
          const name = typeof b.name === 'string' ? b.name.trim() : '';
          if (!name) return err(res, 400, 'invalid_field', 'name must be 1 to 100 characters.');
          return send(res, 201, { id: `mock-${Date.now().toString(36)}`, name });
        }
        if (sub.startsWith('/presets/') && method === 'DELETE') {
          if (UNAVAILABLE.has('ptz')) return err(res, 501, 'not_implemented', 'Not implemented yet.');
          return send(res, 204);
        }
        if (sub === '/credentials' && method === 'PUT') return cameraAdmin('credentials', req, res, user, session, camera);
        if (sub === '/live' && method === 'POST') {
          const b = await readJson(req);
          const id = typeof b.session_id === 'string' ? b.session_id : randomUUID();
          const preference = b.profile_preference === 'sd' || b.profile_preference === 'hd' ? b.profile_preference : 'auto';
          const configuredState = process.env.PICKET_MOCK_HD_STATE;
          const hdState = preference === 'sd'
            ? 'idle'
            : configuredState === 'starting' || configuredState === 'unavailable' ? configuredState : 'ready';
          const source = process.env.PICKET_MOCK_LIVE_SOURCE === 'hub_direct' ? 'hub_direct' : 'storage';
          const degraded = process.env.PICKET_MOCK_DEGRADED_REASON === 'storage_live_unavailable' ? 'storage_live_unavailable'
            : process.env.PICKET_MOCK_DEGRADED_REASON === 'storage_unreachable' ? 'storage_unreachable' : null;
          const answer = {
            session_id: id,
            camera_id: camera.id,
            container: 'fmp4',
            profile_preference: preference,
            sd_video_codec: 'h264',
            video_codec: 'h264',
            hd_video_codec: 'h264',
            audio_codec: 'aac',
            audio_sample_rate_hz: 48000,
            audio_channels: 1,
            sd_path: `/api/v1/live-sessions/${id}/sd`,
            hd_path: `/api/v1/live-sessions/${id}/hd`,
            sd_playlist_path: `/api/v1/live-sessions/${id}/sd/index.m3u8`,
            hd_playlist_path: `/api/v1/live-sessions/${id}/hd/index.m3u8`,
            hd_state: hdState,
            hd_reason: hdState === 'unavailable' ? 'camera_hd_down' : null,
            source,
            degraded_reason: degraded,
            expires_utc: iso(Date.now() + 3600_000),
            connect_path: `/api/v1/live-sessions/${id}`,
            playlist_path: `/api/v1/live-sessions/${id}/sd/index.m3u8`,
            recheck_seconds: 30,
          };
          liveSessions.set(id, { ...answer, upgrade_checks: 0 });
          return send(res, 201, answer);
        }
        // The mock keeps no clips, so the list is empty (the state of a hub with none), not a 501.
        if (sub === '/clips' && method === 'GET') return send(res, 200, { clips: [], next_cursor: null });
        if (sub === '/coverage' && method === 'GET') {
          const from = Date.parse(url.searchParams.get('from') ?? '');
          const to = Date.parse(url.searchParams.get('to') ?? '');
          if (Number.isNaN(from) || Number.isNaN(to) || to <= from || to - from > 31 * 86400_000) {
            return err(res, 400, 'bad_request', 'from and to must be a range of at most 31 days.');
          }
          return send(res, 200, { camera_id: camera.id, intervals: coverage(from, to), next_cursor: null });
        }
        if (sub === '/playlist' && method === 'GET') {
          const from = Date.parse(url.searchParams.get('from') ?? '');
          const to = Date.parse(url.searchParams.get('to') ?? '');
          if (Number.isNaN(from) || Number.isNaN(to) || to <= from || to - from > 86400_000) {
            return err(res, 400, 'bad_request', 'from and to must be a range of at most 24 hours.');
          }
          // The clip is 60 s; the mock plays up to 5 minutes of it in a loop.
          const count = Math.min(150, Math.max(1, Math.ceil((to - from) / 1000 / SEG_SECONDS)));
          return send(res, 200, m3u8(0, count, { live: false, startMs: from }));
        }
      }

      const liveSession = /^\/live-sessions\/([^/]+)$/.exec(path);
      if (liveSession && method === 'GET') {
        const value = liveSessions.get(liveSession[1]!);
        return value ? send(res, 200, value) : err(res, 404, 'not_found', 'No live session.');
      }
      if (liveSession && method === 'DELETE') {
        for (const [key, readers] of liveReaders) {
          if (!key.startsWith(`${liveSession[1]!}/`)) continue;
          for (const reader of readers) reader.end();
          liveReaders.delete(key);
        }
        liveSessions.delete(liveSession[1]!);
        return send(res, 204);
      }
      const upgrade = /^\/live-sessions\/([^/]+)\/upgrade$/.exec(path);
      if (upgrade && method === 'POST') {
        const value = liveSessions.get(upgrade[1]!);
        if (!value) return err(res, 404, 'not_found', 'No live session.');
        if (value.profile_preference === 'sd') return err(res, 409, 'profile_pinned', 'This session is pinned to SD.');
        let state = value.hd_state;
        if (state === 'starting') {
          const checks = Number(value.upgrade_checks ?? 0) + 1;
          value.upgrade_checks = checks;
          if (checks >= 2) {
            state = 'ready';
            value.hd_state = state;
            value.hd_reason = null;
          }
        }
        return send(res, 200, {
          hd_state: state,
          retry_after_ms: state === 'starting' ? 500 : 0,
          hd_path: value.hd_path,
          hd_playlist_path: value.hd_playlist_path,
          hd_reason: value.hd_reason,
          source: value.source,
          degraded_reason: value.degraded_reason,
        });
      }
      const live = /^\/live-sessions\/([^/]+)\/(sd|hd)\/(index\.m3u8|live\.mp4)$/.exec(path);
      if (live && method === 'GET' && live[3] === 'index.m3u8') {
        const first = Math.floor(Date.now() / 1000 / SEG_SECONDS);
        return send(res, 200, m3u8(first, 4, { live: true }), { 'Cache-Control': 'no-store' });
      }
      if (live && method === 'GET' && live[3] === 'live.mp4') {
        const file = join(MEDIA_DIR, live[2] === 'hd' ? 'live-hd.mp4' : 'live.mp4');
        if (!existsSync(file)) return err(res, 404, 'not_found', 'Run `npm run mock:media` to create the test video.');
        const stream = loadLiveMp4(file);
        res.setHeader('Content-Type', 'video/mp4');
        res.setHeader('Cache-Control', 'no-store');
        const key = `${live[1]!}/${live[2]!}`;
        const readers = liveReaders.get(key) ?? new Set<ServerResponse>();
        readers.add(res);
        liveReaders.set(key, readers);
        let fragment = 0;
        let sequence = 1;
        let timer: ReturnType<typeof setTimeout> | undefined;
        const splitFragment = (value: Buffer) => {
          const count = LIVE_CHUNKS_PER_FRAGMENT;
          const step = Math.ceil(value.length / count);
          return Array.from({ length: count }, (_, index) => value.subarray(index * step, Math.min(value.length, (index + 1) * step)));
        };
        let packet = 0;
        let packets = splitFragment(resequence(stream.fragments[fragment]!, sequence++));
        let burstRemaining = LIVE_CACHED_GOP_CHUNKS;
        const sendPacket = () => {
          if (res.destroyed || res.writableEnded) return;
          res.write(packets[packet++]!);
          if (packet === packets.length) {
            fragment = (fragment + 1) % stream.fragments.length;
            packets = splitFragment(resequence(stream.fragments[fragment]!, sequence++));
            packet = 0;
          }
          burstRemaining--;
          timer = setTimeout(sendPacket, burstRemaining > 0 ? 0 : LIVE_FRAGMENT_INTERVAL_MS);
        };
        res.write(stream.init);
        timer = setTimeout(sendPacket, live[2] === 'hd' ? LIVE_HD_JOIN_DELAY_MS : 0);
        res.once('close', () => {
          clearTimeout(timer);
          readers.delete(res);
          if (readers.size === 0) liveReaders.delete(key);
        });
        return;
      }

      const media = /^\/mock-media\/(.+)$/.exec(path);
      if (media && method === 'GET') {
        const name = media[1] ?? '';
        if (/^live-[a-z0-9-]+\.m3u8$/.test(name)) {
          const first = Math.floor(Date.now() / 1000 / SEG_SECONDS);
          return send(res, 200, m3u8(first, 4, { live: true }), { 'Cache-Control': 'no-store' });
        }
        if (/^seg[0-9]+\.mpegts$/.test(name) && existsSync(join(MEDIA_DIR, name))) {
          res.setHeader('Content-Type', 'video/mp2t');
          return res.end(readFileSync(join(MEDIA_DIR, name)));
        }
        return err(res, 404, 'not_found', 'Run `npm run mock:media` to create the test video.');
      }

      return err(res, 501, 'not_implemented', 'The mock hub does not implement this route.');
      }
    },
  };
}
