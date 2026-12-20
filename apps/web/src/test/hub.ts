import { vi } from 'vitest';
import type { UserNotifySettings, UserNotifySettingsWrite } from '../api/types.ts';

export type Handler = (req: { url: URL; method: string; headers: Headers; body: unknown }) => Response | Promise<Response>;

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}
export const apiError = (status: number, code: string, message = code) =>
  json(status, { code, message, request_id: 'req-1' });

export interface Call {
  method: string;
  path: string;
  headers: Headers;
  body: unknown;
}

/** Replaces fetch with a router keyed by "METHOD /path" (no /api/v1 prefix, no query). */
export function stubHub(routes: Record<string, Handler>) {
  const calls: Call[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const path = url.pathname.replace(/^\/api\/v1/, '');
    const headers = new Headers(init?.headers as HeadersInit);
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined;
    calls.push({ method, path, headers, body });
    const h = routes[`${method} ${path}`] ?? Object.entries(routes).find(([pattern]) => {
      const split = pattern.indexOf(' ');
      if (split < 0 || pattern.slice(0, split) !== method) return false;
      const route = pattern.slice(split + 1);
      if (!route.includes('*')) return false;
      const escaped = route.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '[^/]+');
      return new RegExp(`^${escaped}$`).test(path);
    })?.[1];
    if (!h) return apiError(404, 'not_found', `unrouted ${method} ${path}`);
    return h({ url, method, headers, body });
  });
  vi.stubGlobal('fetch', fn);
  return { calls, find: (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path) };
}

export const CSRF = 'csrf-token-abcdefghijklmnopqrstuvwxyz0123';

export const ME = {
  id: '00000000-0000-4000-8000-000000000001',
  user_name: 'owner',
  display_name: null,
  roles: ['admin'],
  totp_enabled: false,
  must_change_password: false,
  session: {
    state: 'active',
    csrf_token: CSRF,
    idle_expires_utc: '2026-11-14T19:00:00Z',
    absolute_expires_utc: '2026-11-15T06:00:00Z',
    recent_sign_in_until_utc: '2026-11-14T18:05:00Z',
  },
};

export const SESSION = ME.session;

export function camera(id: string, name: string) {
  return {
    id,
    name,
    group_id: null,
    capabilities: { ptz: false, zoom: false, presets: false },
    state: {
      capture: 'capturing',
      recording: 'recording',
      detection: 'off',
      node_reachable: true,
      offline_since_utc: null,
      last_segment_utc: null,
      as_of_utc: null,
      stale: false,
    },
    actions: ['view_live', 'view_archive'],
  };
}

export function liveSession(cameraId: string, id: string) {
  return {
    session_id: id,
    camera_id: cameraId,
    container: 'fmp4',
    profile_preference: 'sd',
    sd_video_codec: 'h264',
    hd_video_codec: 'h264',
    audio_codec: 'aac',
    audio_sample_rate_hz: 48000,
    audio_channels: 1,
    sd_path: `/api/v1/live-sessions/${id}/sd`,
    hd_path: `/api/v1/live-sessions/${id}/hd`,
    sd_playlist_path: `/api/v1/live-sessions/${id}/sd/index.m3u8`,
    hd_playlist_path: `/api/v1/live-sessions/${id}/hd/index.m3u8`,
    hd_state: 'unavailable',
    hd_reason: 'camera_hd_down',
    source: 'storage',
    degraded_reason: null,
    expires_utc: '2026-11-14T19:00:00Z',
    connect_path: `/api/v1/live-sessions/${id}`,
    playlist_path: `/api/v1/live-sessions/${id}/sd/index.m3u8`,
    recheck_seconds: 30,
  };
}

export function hubEvent(id: string, over: Record<string, unknown> = {}) {
  return {
    id: `00000000-0000-4000-8000-${id.padStart(12, '0')}`,
    camera_id: 'cam01',
    producer_node_id: 'vision-1',
    source: 'detector',
    severity: 'detection',
    label: 'person',
    sub_label: null,
    attributes: [],
    description: null,
    retain: false,
    false_positive: null,
    zones: [],
    start_utc: '2026-11-14T10:00:00Z',
    end_utc: '2026-11-14T10:00:20Z',
    revision: 1,
    state: 'closed',
    footage: { state: 'available' },
    has_thumbnail: false,
    reviewed: false,
    ...over,
  };
}

export function exportJob(id: string, over: Record<string, unknown> = {}) {
  return {
    id: `00000000-0000-4000-8000-${id.padStart(12, '0')}`,
    camera_id: 'cam01',
    from_utc: '2026-11-14T09:00:00Z',
    to_utc: '2026-11-14T09:05:00Z',
    state: 'ready',
    byte_length: 52_000_000,
    created_utc: '2026-11-14T09:10:00Z',
    expires_utc: null,
    created_by_user_id: ME.id,
    failure_code: null,
    ...over,
  };
}

const CHANNEL = { last_delivery_utc: null, last_failure_utc: null, last_failure_code: null };

/** What the hub stores for a user who has not changed notification settings. */
export function notifySettings(over: Partial<UserNotifySettings> = {}): UserNotifySettings {
  return {
    ntfy: { enabled: false, thumbnails: false, server: null, topic_set: false, status: CHANNEL },
    browser: { toast: true, thumbnails: false, status: CHANNEL },
    categories: { camera_offline: true, recording_stopped: true, capture_activity: false, node_health: true, account_pending: true },
    camera_ids: [],
    labels: [],
    zones: [],
    quiet_hours: { enabled: false, start: '22:00', end: '07:00', timezone: 'UTC' },
    ...over,
  };
}

/**
 * GET and PUT /me/notifications over one stored copy, as the hub keeps it: a PUT replaces the
 * fields it sends and changes only the categories it names.
 */
export function notifyRoutes(initial: UserNotifySettings = notifySettings()): Record<string, Handler> {
  let doc = initial;
  return {
    'GET /me/notifications': () => json(200, doc),
    'PUT /me/notifications': ({ body }) => {
      const w = body as UserNotifySettingsWrite;
      doc = {
        ...doc,
        ntfy: { ...doc.ntfy, enabled: w.ntfy.enabled, thumbnails: w.ntfy.thumbnails },
        browser: { ...doc.browser, toast: w.browser.toast, thumbnails: w.browser.thumbnails },
        categories: { ...doc.categories, ...w.categories },
        camera_ids: w.camera_ids,
        labels: w.labels,
        zones: w.zones,
        quiet_hours: w.quiet_hours,
      };
      return json(200, doc);
    },
  };
}
