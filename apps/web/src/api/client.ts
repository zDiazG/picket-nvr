import type { About, ApiError, Appearance, AppearanceWrite, Camera, CameraApplyResult, CameraCreate, CameraCredentials, CameraDiscovery, CameraDiscoveryRequest, CameraPage, CameraPatch, CameraProbeRequest, CameraProbeResult, CameraTestRequest, CameraTestResult, CaptureSession, CoveragePage, EventPage, EventSource, ExportJob, ExportList, GrantPage, GrantSet, HealthOverview, HubEvent, HubNode, Interval, LivePools, LiveProfilePreference, LiveSession, LiveSettings, LiveUpgrade, ManualEventCreate, Me, NodeClipPage, PtzCommand, PtzControlLease, PtzPreset, PtzPresetCreate, PtzResult, RegistrationSetting, ServiceHealth, SessionInfo, SetupAdmin, SetupState, Severity, SignUpRequest, User, UserApproval, UserCreate, UserNotifySettings, UserNotifySettingsWrite, UserPage, UserPatch, UserSettings, UserStatus } from './types.ts';

export const API_BASE = '/api/v1';
export const CSRF_HEADER = 'X-CSRF-Token';

const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

/** One refused value of a 422: where it is (a JSON path into the request) and what is wrong with it. */
export interface Violation {
  path: string;
  message: string;
}

/** Error carrying the stable code of the hub's Error body, and the violations of a 422 when it has them. */
export class HubError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly retryAfter: number | null;
  readonly violations: Violation[];

  constructor(status: number, body: Partial<ApiError> | null, retryAfter: number | null = null) {
    super(body?.message ?? `request failed with status ${status}`);
    this.name = 'HubError';
    this.status = status;
    this.code = body?.code ?? `http_${status}`;
    this.requestId = body?.request_id ?? null;
    this.retryAfter = retryAfter;
    const raw = (body as { violations?: unknown } | null)?.violations;
    this.violations = Array.isArray(raw)
      ? raw.filter((v): v is Violation => typeof v === 'object' && v !== null && typeof (v as Violation).path === 'string'
          && typeof (v as Violation).message === 'string')
      : [];
  }
}

let csrfToken: string | null = null;

/** The token comes with the session and with GET /me; it lives in memory only. */
export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}
type Query = Record<string, string | number | boolean | undefined | null>;

export function buildUrl(path: string, query?: Query): string {
  const url = `${API_BASE}${path}`;
  if (!query) return url;
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null) qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `${url}?${s}` : url;
}

interface RequestOptions {
  method?: string;
  query?: Query;
  body?: unknown;
  /** A body sent as it is, with its own content type (an image). Used instead of `body`. */
  raw?: { type: string; data: Blob };
  signal?: AbortSignal;
  /** Lets the request finish after the page is gone. Bodies over 64 KiB cannot use it. */
  keepalive?: boolean;
}

/**
 * Asks the user to confirm their password when the hub answers 403
 * recent_sign_in_required. Resolves true once POST /session/reauth succeeded, false
 * when the user cancelled. Set by the re-auth dialog while the app is signed in.
 */
type ReauthHandler = () => Promise<boolean>;
let reauthHandler: ReauthHandler | null = null;
export function setReauthHandler(h: ReauthHandler | null): void {
  reauthHandler = h;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  try {
    return await send<T>(path, opts);
  } catch (err) {
    if (err instanceof HubError && err.status === 403 && err.code === 'recent_sign_in_required' && reauthHandler) {
      // Retry once with the confirmed session; a second refusal reaches the caller.
      if (await reauthHandler()) return send<T>(path, opts);
    }
    throw err;
  }
}

async function send<T>(path: string, opts: RequestOptions): Promise<T> {
  const method = (opts.method ?? 'GET').toUpperCase();
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (opts.raw) headers['Content-Type'] = opts.raw.type;
  else if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (UNSAFE.has(method) && csrfToken) headers[CSRF_HEADER] = csrfToken;

  const res = await fetch(buildUrl(path, opts.query), {
    method,
    headers,
    credentials: 'same-origin',
    body: opts.raw ? opts.raw.data : opts.body === undefined ? undefined : JSON.stringify(opts.body),
    signal: opts.signal,
    keepalive: opts.keepalive,
  });

  if (res.status === 204) return undefined as T;
  let parsed: unknown = null;
  const text = await res.text();
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }
  if (!res.ok) {
    const ra = Number(res.headers.get('Retry-After'));
    throw new HubError(res.status, parsed as Partial<ApiError> | null, Number.isFinite(ra) && ra > 0 ? ra : null);
  }
  return parsed as T;
}

// --- session -------------------------------------------------------------

export async function signIn(userName: string, password: string): Promise<SessionInfo> {
  const s = await request<SessionInfo>('/session', {
    method: 'POST',
    body: { user_name: userName, password },
  });
  setCsrfToken(s.csrf_token);
  return s;
}

export async function signOut(): Promise<void> {
  try {
    await request<void>('/session', { method: 'DELETE' });
  } finally {
    setCsrfToken(null);
  }
}

export async function getMe(signal?: AbortSignal): Promise<Me> {
  const me = await request<Me>('/me', { signal });
  setCsrfToken(me.session.csrf_token);
  return me;
}

/** Public. Says whether the hub still needs its first admin and whether sign-up is open. */
export const getSetupState = (signal?: AbortSignal) => request<SetupState>('/setup/state', { signal });

/** Creates the first admin with the setup token and signs them in. */
export async function setupAdmin(body: SetupAdmin): Promise<SessionInfo> {
  const s = await request<SessionInfo>('/setup/admin', { method: 'POST', body });
  setCsrfToken(s.csrf_token);
  return s;
}

/** The hub answers the same 202 whether or not the name or e-mail is taken. */
export const signUp = (body: SignUpRequest) => request<{ status: 'pending_approval' }>('/signup', { method: 'POST', body });

export async function changePassword(currentPassword: string, newPassword: string): Promise<SessionInfo> {
  const s = await request<SessionInfo>('/me/password', {
    method: 'PUT',
    body: { current_password: currentPassword, new_password: newPassword },
  });
  setCsrfToken(s.csrf_token);
  return s;
}

export async function reauth(password: string): Promise<SessionInfo> {
  // Sent directly so a refusal here never opens a second dialog.
  const s = await send<SessionInfo>('/session/reauth', { method: 'POST', body: { password } });
  setCsrfToken(s.csrf_token);
  return s;
}

// --- users ------------------------------------------------------------------

export async function listUsers(status?: UserStatus, signal?: AbortSignal): Promise<User[]> {
  const out: User[] = [];
  let cursor: string | undefined;
  do {
    const page = await request<UserPage>('/users', { query: { status, cursor, limit: 200 }, signal });
    out.push(...page.users);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return out;
}

const userPath = (id: string, sub = '') => `/users/${encodeURIComponent(id)}${sub}`;

export const createUser = (body: UserCreate) => request<User>('/users', { method: 'POST', body });
export const patchUser = (id: string, body: UserPatch) => request<User>(userPath(id), { method: 'PATCH', body });
export const deleteUser = (id: string) => request<void>(userPath(id), { method: 'DELETE' });
export const approveUser = (id: string, body: UserApproval) =>
  request<User>(userPath(id, '/approve'), { method: 'POST', body });
export const rejectUser = (id: string) => request<void>(userPath(id, '/reject'), { method: 'POST' });
export const resetPassword = (id: string, newPassword: string) =>
  request<void>(userPath(id, '/password-reset'), { method: 'POST', body: { new_password: newPassword } });
export const endSessions = (id: string) => request<void>(userPath(id, '/sessions'), { method: 'DELETE' });
export const setGrants = (id: string, body: GrantSet) => request<GrantSet>(userPath(id, '/grants'), { method: 'PUT', body });
export const listGrants = (userId: string, signal?: AbortSignal) =>
  request<GrantPage>('/grants', { query: { user_id: userId, limit: 500 }, signal });

export const getRegistration = (signal?: AbortSignal) =>
  request<RegistrationSetting>('/settings/registration', { signal });
export const putRegistration = (body: RegistrationSetting) =>
  request<RegistrationSetting>('/settings/registration', { method: 'PUT', body });

// --- cameras and archive --------------------------------------------------

export async function listCameras(signal?: AbortSignal): Promise<Camera[]> {
  const out: Camera[] = [];
  let cursor: string | undefined;
  do {
    const page = await request<CameraPage>('/cameras', { query: { cursor, limit: 200 }, signal });
    out.push(...page.cameras);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return out;
}

export const getCamera = (id: string, signal?: AbortSignal) =>
  request<Camera>(`/cameras/${encodeURIComponent(id)}`, { signal });

export async function getCoverage(
  cameraId: string,
  fromUtc: string,
  toUtc: string,
  signal?: AbortSignal,
): Promise<Interval[]> {
  const out: Interval[] = [];
  let cursor: string | undefined;
  do {
    const page = await request<CoveragePage>(`/cameras/${encodeURIComponent(cameraId)}/coverage`, {
      query: { from: fromUtc, to: toUtc, cursor, allow_cached: true },
      signal,
    });
    out.push(...page.intervals);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return out;
}

export function newSessionId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = ((b[6] ?? 0) & 0x0f) | 0x40;
  b[8] = ((b[8] ?? 0) & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export const createLiveSession = (cameraId: string, sessionId: string, signal?: AbortSignal, profilePreference: LiveProfilePreference = 'sd') =>
  request<LiveSession>(`/cameras/${encodeURIComponent(cameraId)}/live`, {
    method: 'POST',
    body: { session_id: sessionId, accept_video_codecs: ['h264', 'hevc'], profile_preference: profilePreference },
    signal,
  });

export const upgradeLiveSession = (sessionId: string, signal?: AbortSignal) =>
  request<LiveUpgrade>(`/live-sessions/${encodeURIComponent(sessionId)}/upgrade`, { method: 'POST', signal });

export const getLiveSettings = (signal?: AbortSignal) => request<LiveSettings>('/settings/live', { signal });
export const putLiveSettings = (body: LiveSettings, signal?: AbortSignal) =>
  request<LiveSettings>('/settings/live', { method: 'PUT', body, signal });
export const getLivePools = (signal?: AbortSignal) => request<LivePools>('/live-pools', { signal });

export const deleteLiveSession = (sessionId: string) =>
  request<void>(`/live-sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });

// --- pages beyond the MVP ----------------------------------------------------
// The hub may answer 501 for any of these; callers show a "Not available yet" state.

export interface EventFilter {
  camera_id?: string;
  severity?: Severity;
  source?: EventSource;
  reviewed?: boolean;
  /** Inclusive start and exclusive end of the range, RFC 3339 UTC. */
  from?: string;
  to?: string;
  limit?: number;
}
/**
 * Lists the hub answered 501 for during this session. Asked again, they answer at once with the same
 * 501 and make no request. Cleared on sign-out.
 */
const notBuilt = new Set<string>();
export function forgetNotBuilt(): void {
  notBuilt.clear();
}
function onceNotBuilt<T>(key: string, call: () => Promise<T>): Promise<T> {
  if (notBuilt.has(key)) return Promise.reject(new HubError(501, { code: 'not_implemented', message: 'Not implemented yet.' }));
  return call().catch((err: unknown) => {
    if (err instanceof HubError && err.status === 501) notBuilt.add(key);
    throw err;
  });
}

export const listEvents = (filter: EventFilter, signal?: AbortSignal) =>
  onceNotBuilt('/events', () => request<EventPage>('/events', { query: { ...filter }, signal }));

export const createEvent = (cameraId: string, event: Pick<ManualEventCreate, 'label' | 'severity' | 'start_utc' | 'end_utc' | 'description'>) =>
  request<HubEvent>(`/cameras/${encodeURIComponent(cameraId)}/events`, { method: 'POST', body: { event_id: newSessionId(), ...event } });
export const reviewEvent = (id: string, reviewed: boolean) =>
  request<HubEvent>(`/events/${encodeURIComponent(id)}/review`, { method: 'PUT', body: { reviewed } });
export const deleteEvent = (id: string) => request<void>(`/events/${encodeURIComponent(id)}`, { method: 'DELETE' });

export const listExports = (signal?: AbortSignal) => onceNotBuilt('/exports', () => request<ExportList>('/exports', { signal }));

export const createExport = (cameraId: string, fromUtc: string, toUtc: string) =>
  request<ExportJob>('/exports', { method: 'POST', body: { export_id: newSessionId(), camera_id: cameraId, from_utc: fromUtc, to_utc: toUtc } });
export const deleteExport = (id: string) => request<void>(`/exports/${encodeURIComponent(id)}`, { method: 'DELETE' });

export interface ClipQuery {
  category?: 'motion' | 'object' | 'manual' | 'segment';
  /** Start and end of the window, RFC 3339 UTC. */
  from?: string;
  to?: string;
  cursor?: string;
  limit?: number;
}
/** The clips of one camera, oldest first. An account with only the live grant gets the last 24 hours. */
export const listCameraClips = (cameraId: string, query: ClipQuery, signal?: AbortSignal) =>
  request<NodeClipPage>(`/cameras/${encodeURIComponent(cameraId)}/clips`, { query: { ...query }, signal });
/** Where a clip (or recorded segment) plays and downloads; the hub answers byte ranges. */
export function mediaUrl(id: string): string {
  return `${API_BASE}/media/${encodeURIComponent(id)}`;
}

export const listNodes = (signal?: AbortSignal) => request<{ nodes: HubNode[] }>('/nodes', { signal });

export const getServiceHealth = (signal?: AbortSignal) => request<ServiceHealth>('/health', { signal });
export const getHealthOverview = (signal?: AbortSignal) => request<HealthOverview>('/health/overview', { signal });
export const getAbout = (signal?: AbortSignal) => request<About>('/about', { signal });
export const getAppearance = (signal?: AbortSignal) => request<Appearance>('/settings/appearance', { signal });
export const putAppearance = (body: AppearanceWrite) => request<Appearance>('/settings/appearance', { method: 'PUT', body });
export const getMySettings = (signal?: AbortSignal) => request<UserSettings>('/me/settings', { signal });
export const putMySettings = (body: UserSettings) => request<UserSettings>('/me/settings', { method: 'PUT', body });

// --- account avatar -------------------------------------------------------

/** The signed-in user's uploaded picture, or null when there is none (the default design is drawn in the browser). */
export async function getMyAvatar(signal?: AbortSignal): Promise<Blob | null> {
  const res = await fetch(buildUrl('/me/avatar'), { credentials: 'same-origin', cache: 'no-store', signal });
  if (res.status === 404) return null;
  if (!res.ok) throw new HubError(res.status, null);
  return res.blob();
}

/** Stores a cropped picture (WebP or JPEG) as the avatar. Returns the settings as stored. */
export const putMyAvatar = (picture: Blob) =>
  request<UserSettings>('/me/avatar', { method: 'PUT', raw: { type: picture.type, data: picture } });

/** Removes the uploaded picture; the avatar becomes the default design. */
export const deleteMyAvatar = () => request<UserSettings>('/me/avatar', { method: 'DELETE' });
export const getMyNotifications = (signal?: AbortSignal) =>
  request<UserNotifySettings>('/me/notifications', { signal });
export const putMyNotifications = (body: UserNotifySettingsWrite) =>
  request<UserNotifySettings>('/me/notifications', { method: 'PUT', body });

export const probeCamera = (body: CameraProbeRequest, signal?: AbortSignal) =>
  request<CameraProbeResult>('/cameras/probe', { method: 'POST', body, signal });

/** Open ports of one host (admin, recent sign-in). Sends no login; the node tries a fixed port list. */
export const discoverCamera = (body: CameraDiscoveryRequest, signal?: AbortSignal) =>
  request<CameraDiscovery>('/cameras/discover', { method: 'POST', body, signal });

// Camera management (admin). Every call but the patch needs a recent sign-in; `request`
// opens the re-auth dialog on 403 recent_sign_in_required and repeats the call once.
// The bodies carry camera logins: callers pass them straight in and keep no copy.

/** 201 and 207 both carry the per-node result; read `status`, not the HTTP code. */
export const createCamera = (body: CameraCreate) => request<CameraApplyResult>('/cameras', { method: 'POST', body });
export const patchCamera = (id: string, body: CameraPatch) =>
  request<Camera>(`/cameras/${encodeURIComponent(id)}`, { method: 'PATCH', body });
export const putCameraCredentials = (id: string, body: CameraCredentials) =>
  request<CameraApplyResult>(`/cameras/${encodeURIComponent(id)}/credentials`, { method: 'PUT', body });
export const testCameraStream = (body: CameraTestRequest, signal?: AbortSignal) =>
  request<CameraTestResult>('/cameras/test', { method: 'POST', body, signal });

/**
 * Removes a camera from every node. keep_footage is always true: the hub refuses false
 * until media deletion with a camera exists, and the interface never implies otherwise.
 * 200 and 207 both carry the per-node result; read `status`.
 */
export const deleteCamera = (id: string) =>
  request<CameraApplyResult>(`/cameras/${encodeURIComponent(id)}`, { method: 'DELETE', query: { keep_footage: true } });

// Manual capture (ADR-0033). The hub relays each call to the storage node; a camera without the
// live grant is 404 or 403 capture_grant_required; no session active is 404 capture_not_active.
export const startCapture = (cameraId: string, requestId: string, durationSeconds: number) =>
  request<CaptureSession>(`/cameras/${encodeURIComponent(cameraId)}/capture`, {
    method: 'POST',
    body: { request_id: requestId, duration_seconds: durationSeconds },
  });
export const getCapture = (cameraId: string, signal?: AbortSignal) =>
  request<CaptureSession>(`/cameras/${encodeURIComponent(cameraId)}/capture`, { signal });
export const stopCapture = (cameraId: string) =>
  request<CaptureSession>(`/cameras/${encodeURIComponent(cameraId)}/capture`, { method: 'DELETE' });

// PTZ. The hub may answer 501 until it serves these; callers show the unavailable state.
export const postPtz = (cameraId: string, body: PtzCommand, keepalive = false) =>
  request<PtzResult>(`/cameras/${encodeURIComponent(cameraId)}/ptz`, { method: 'POST', body, keepalive });
export const acquirePtzControl = (cameraId: string) =>
  request<PtzControlLease>(`/cameras/${encodeURIComponent(cameraId)}/ptz/control`, { method: 'POST', body: {} });
export const listPtzPresets = async (cameraId: string, signal?: AbortSignal): Promise<PtzPreset[]> =>
  (await request<{ presets: PtzPreset[] }>(`/cameras/${encodeURIComponent(cameraId)}/presets`, { signal })).presets;
export const createPtzPreset = (cameraId: string, body: PtzPresetCreate) =>
  request<PtzPreset>(`/cameras/${encodeURIComponent(cameraId)}/presets`, { method: 'POST', body });
export const deletePtzPreset = (cameraId: string, presetId: string) =>
  request<void>(`/cameras/${encodeURIComponent(cameraId)}/presets/${encodeURIComponent(presetId)}`, { method: 'DELETE' });

export function eventThumbnailUrl(id: string): string {
  return `${API_BASE}/events/${encodeURIComponent(id)}/thumbnail`;
}
export function exportDownloadUrl(id: string): string {
  return `${API_BASE}/exports/${encodeURIComponent(id)}/download`;
}
