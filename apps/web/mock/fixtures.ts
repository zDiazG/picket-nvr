// Synthetic data for the pages beyond the MVP in `npm run dev:mock`. Nothing here is real.
const iso = (ms: number) => new Date(Math.floor(ms / 1000) * 1000).toISOString().replace('.000Z', 'Z');
const ago = (min: number) => iso(Date.now() - min * 60_000);

export const GB = 1_000_000_000;

/** Today's local day is what the timeline shows, so most of these fall in the last day. */
export function events(cameraIds: string[]) {
  const mk = (i: number, camera: string, source: string, severity: string, label: string, minutes: number, extra: object = {}) => ({
    id: `00000000-0000-4000-8000-0000000001${String(i).padStart(2, '0')}`,
    camera_id: camera,
    producer_node_id: source === 'manual' ? null : 'vision-1',
    source,
    severity,
    label,
    sub_label: null,
    attributes: [],
    description: null,
    retain: false,
    false_positive: null,
    zones: [],
    start_utc: ago(minutes),
    end_utc: ago(minutes - 1),
    revision: 1,
    state: 'closed',
    footage: { state: 'available' },
    has_thumbnail: false,
    reviewed: false,
    ...extra,
  });
  const [a, b] = [cameraIds[0] ?? 'cam01', cameraIds[1] ?? cameraIds[0] ?? 'cam01'];
  return [
    mk(1, a, 'detector', 'alert', 'person', 12),
    mk(2, b, 'detector', 'detection', 'car', 55),
    mk(3, a, 'detector', 'alert', 'person', 140, { reviewed: true }),
    mk(4, b, 'detector', 'detection', 'dog', 60 * 40, { footage: { state: 'expired' } }),
    mk(5, a, 'motion', 'motion', 'motion', 60 * 5),
    mk(6, a, 'manual', 'detection', 'person', 95, { description: 'Parcel at the door', end_utc: ago(93) }),
    mk(7, b, 'manual', 'detection', 'person', 210, { description: 'Gate check', end_utc: ago(207) }),
    mk(8, a, 'detector', 'detection', 'package', 300),
    mk(9, a, 'detector', 'detection', 'person', 303),
    mk(10, a, 'motion', 'motion', 'motion', 306),
    mk(11, b, 'detector', 'alert', 'person', 420),
    mk(12, b, 'motion', 'motion', 'motion', 600),
  ];
}

export function exportList(cameraIds: string[], userId: string) {
  const job = (n: number, camera: string, state: string, size: number | null) => ({
    id: `00000000-0000-4000-8000-0000000002${String(n).padStart(2, '0')}`,
    camera_id: camera,
    from_utc: ago(300 + n * 30),
    to_utc: ago(290 + n * 30),
    state,
    byte_length: size,
    created_utc: ago(200),
    expires_utc: null,
    created_by_user_id: userId,
    failure_code: state === 'failed' ? 'source_expired' : null,
  });
  const [a, b] = [cameraIds[0] ?? 'cam01', cameraIds[1] ?? cameraIds[0] ?? 'cam01'];
  return {
    jobs: [job(1, a, 'ready', 84_000_000), job(2, b, 'running', null), job(3, a, 'failed', null)],
    quota: { used_bytes: 84_000_000, max_bytes: 20 * GB },
  };
}

export function nodes() {
  const base = { enabled: true, missed_polls: 0, enrolled_utc: ago(60 * 24 * 20) };
  return [
    { ...base, node_id: 'storage-1', role: 'storage', instance_id: '00000000-0000-4000-8000-0000000003a1', endpoint: 'https://storage.example.invalid:8443', certificate_fingerprint: 'sha256:' + 'a'.repeat(64), state: 'reachable', version: '0.5.0', last_contact_utc: ago(0) },
    { ...base, node_id: 'vision-1', role: 'vision', instance_id: '00000000-0000-4000-8000-0000000003b2', endpoint: 'https://vision.example.invalid:8443', certificate_fingerprint: 'sha256:' + 'b'.repeat(64), state: 'unreachable', version: '0.5.0', last_contact_utc: ago(4), missed_polls: 3 },
  ];
}

export function overview(cameras: { id: string; name: string; state: object }[]) {
  const t = Date.now();
  return {
    generated_utc: iso(t),
    nodes: [
      { node_id: 'storage-1', role: 'storage', state: 'reachable', last_contact_utc: iso(t), stale: false, open_alerts: 0, reserve: { free_bytes: 640 * GB, reserve_bytes: 100 * GB } },
      { node_id: 'vision-1', role: 'vision', state: 'unreachable', last_contact_utc: ago(4), stale: true, open_alerts: 1, reserve: null },
    ],
    cameras: cameras.map((c) => ({ camera_id: c.id, name: c.name, state: c.state })),
  };
}

export const about = {
  name: 'Picket',
  version: '0.5.0-mock',
  license: 'AGPL-3.0-or-later',
  source_url: 'https://example.invalid/picket-source',
};

export const appearance: Record<string, unknown> = {
  default_theme: 'graphite',
  default_scale: 100,
  accent: null,
  locked: false,
  palettes: [],
  motion: {
    enabled: true,
    categories: { brand: true, recording: true, interface: true },
    brand: { glance: true, blink: true, pupil: true },
    users_may_change: true,
    brand_pace: 'normal',
  },
  time_zone: 'UTC',
  capture: { default_part_seconds: 900, default_duration_seconds: 1800 },
};
/** Per-user settings by user ID; a user without an entry has the defaults. */
export const mySettings = new Map<string, Record<string, unknown>>();
export const defaultSettings = () => ({ theme: null, scale: null, camera_layout: { group_id: null, columns: null }, motion: null });

export const myNotifications = {
  ntfy: { enabled: false, thumbnails: false, server: null, topic_set: false, status: { last_delivery_utc: null, last_failure_utc: null, last_failure_code: null } },
  browser: { toast: true, thumbnails: false, status: { last_delivery_utc: null, last_failure_utc: null, last_failure_code: null } },
  categories: { camera_offline: true, recording_stopped: true, capture_activity: false, node_health: true, account_pending: true },
  camera_ids: [] as string[],
  labels: ['person', 'car'],
  zones: [] as string[],
  quiet_hours: { enabled: false, start: '22:00', end: '07:00', timezone: 'UTC' },
};
