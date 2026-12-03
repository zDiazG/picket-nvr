import type { MessageKey, PluralBase, Vars } from '../../i18n/index.ts';

/**
 * Turns two snapshots of what the hub reports into notices. Pure: the engine fetches the
 * snapshots and delivers the notices, so later channels (Web Push, an app) reuse these rules.
 */

export type Category = 'camera_offline' | 'recording_stopped' | 'capture_activity' | 'node_health' | 'account_pending';

export interface CategoryInfo {
  key: Category;
  adminOnly: boolean;
  labelKey: MessageKey;
  hintKey: MessageKey;
}

export const CATEGORIES: readonly CategoryInfo[] = [
  { key: 'camera_offline', adminOnly: false, labelKey: 'notify.cat.camera_offline', hintKey: 'notify.cat.camera_offlineHint' },
  { key: 'recording_stopped', adminOnly: false, labelKey: 'notify.cat.recording_stopped', hintKey: 'notify.cat.recording_stoppedHint' },
  { key: 'capture_activity', adminOnly: false, labelKey: 'notify.cat.capture_activity', hintKey: 'notify.cat.capture_activityHint' },
  { key: 'node_health', adminOnly: true, labelKey: 'notify.cat.node_health', hintKey: 'notify.cat.node_healthHint' },
  { key: 'account_pending', adminOnly: true, labelKey: 'notify.cat.account_pending', hintKey: 'notify.cat.account_pendingHint' },
];

/** The hub's defaults; used until it answers, or when it is too old to store them. */
export const DEFAULT_CATEGORIES: Record<Category, boolean> = {
  camera_offline: true,
  recording_stopped: true,
  capture_activity: false,
  node_health: true,
  account_pending: true,
};

export interface CameraSnap {
  name: string;
  /** CameraState.capture */
  capture: string;
  /** CameraState.recording */
  recording: string;
  nodeReachable: boolean;
}

export interface CaptureSnap {
  sessionId: string;
  requestId: string;
}

export interface NodeSnap {
  state: string;
  openAlerts: number;
  low: boolean;
}

export interface Snapshot {
  cameras: Record<string, CameraSnap>;
  /** Active manual sessions by camera; absent when the category is not watched. */
  captures?: Record<string, CaptureSnap | null>;
  /** Admin only. */
  nodes?: Record<string, NodeSnap>;
  /** Admin only: pending accounts by id, with their names. */
  pending?: Record<string, string>;
}

interface NoticeFields {
  category: Category;
  /**
   * Logical key: the outage or event this notice belongs to, which recovery notices match
   * (`shown`). It is not the browser tag; the notification code gives each system notification
   * its own browser tag.
   */
  tag: string;
  titleKey: MessageKey;
  vars: Vars;
  /** Page to open on click. */
  url: string;
  cameraId?: string;
  /** A condition going down or coming back; events have neither. */
  phase?: 'down' | 'up';
}

/**
 * A plain body names a message key. A count body names a plural base and carries the count,
 * which picks the form when the notice is shown in the active locale.
 */
export type Notice = NoticeFields & (
  | { bodyKey: MessageKey; count?: undefined }
  | { bodyKey: PluralBase; count: number }
);

/** A down state must hold for this many polls before it is reported. */
export const CONFIRM_POLLS = 2;

export interface Memory {
  /** Consecutive polls each condition has been down. */
  down: Record<string, number>;
  /** Conditions whose down notice was sent, so their recovery is reported too. */
  told: Record<string, true>;
}

export const emptyMemory = (): Memory => ({ down: {}, told: {} });

const CAMERA_DOWN = new Set(['unreachable', 'stalled']);
const NODE_DOWN = new Set(['unreachable', 'refused']);

/**
 * One condition that can go down and come back. `down` null means "cannot tell now" (an unknown
 * state): the count is kept as it is.
 */
function track(
  key: string,
  down: boolean | null,
  baseline: boolean,
  mem: Memory,
  onDown: () => Notice,
  onUp: () => Notice,
  out: Notice[],
): void {
  if (down === null) return;
  if (down) {
    const count = (mem.down[key] ?? 0) + 1;
    // A condition already down when watching starts is known, not news.
    mem.down[key] = baseline ? Math.max(count, CONFIRM_POLLS + 1) : count;
    if (!baseline && count === CONFIRM_POLLS) {
      mem.told[key] = true;
      out.push({ ...onDown(), phase: 'down' });
    }
    return;
  }
  delete mem.down[key];
  if (mem.told[key]) {
    delete mem.told[key];
    out.push({ ...onUp(), phase: 'up' });
  }
}

export interface DiffContext {
  /** Manual sessions this browser started; the user does not need to hear about them. */
  ownRequests: ReadonlySet<string>;
}

/**
 * Compares the previous snapshot with the current one and updates `mem`. The first snapshot
 * (`prev` null) is a baseline and yields nothing. Rules run for every category; filtering by
 * the user's choice happens at delivery, so turning a category on later starts from the
 * current state instead of a stale one.
 */
export function diff(prev: Snapshot | null, cur: Snapshot, mem: Memory, ctx: DiffContext): Notice[] {
  const out: Notice[] = [];
  const baseline = prev === null;

  for (const [id, cam] of Object.entries(cur.cameras)) {
    const vars = { camera: cam.name };
    const url = `/camera/${encodeURIComponent(id)}`;
    const camDown = CAMERA_DOWN.has(cam.capture) ? true : cam.capture === 'capturing' ? false : null;
    track(
      `camera:${id}`, camDown, baseline, mem,
      () => ({ category: 'camera_offline', tag: `camera:${id}`, titleKey: 'notify.cameraDown.title', bodyKey: cam.nodeReachable ? 'notify.cameraDown.body' : 'notify.cameraDown.bodyNode', vars, url, cameraId: id }),
      () => ({ category: 'camera_offline', tag: `camera:${id}`, titleKey: 'notify.cameraUp.title', bodyKey: 'notify.cameraUp.body', vars, url, cameraId: id }),
      out,
    );
    // A camera without video stops recording too; that is one problem, reported once.
    const recDown = camDown === true ? null : cam.recording === 'stopped' ? true : cam.recording === 'unknown' ? null : false;
    track(
      `recording:${id}`, recDown, baseline, mem,
      () => ({ category: 'recording_stopped', tag: `recording:${id}`, titleKey: 'notify.recordingDown.title', bodyKey: 'notify.recordingDown.body', vars, url, cameraId: id }),
      () => ({ category: 'recording_stopped', tag: `recording:${id}`, titleKey: 'notify.recordingUp.title', bodyKey: 'notify.recordingUp.body', vars, url, cameraId: id }),
      out,
    );
  }

  if (cur.captures && prev?.captures) {
    for (const [id, now] of Object.entries(cur.captures)) {
      const before = prev.captures[id];
      if (before === undefined) continue; // not watched in the previous poll
      const name = cur.cameras[id]?.name ?? id;
      const url = `/camera/${encodeURIComponent(id)}`;
      if (now && now.sessionId !== before?.sessionId && !ctx.ownRequests.has(now.requestId)) {
        out.push({ category: 'capture_activity', tag: `capture:${id}`, titleKey: 'notify.captureStart.title', bodyKey: 'notify.captureStart.body', vars: { camera: name }, url, cameraId: id });
      }
      if (before && now?.sessionId !== before.sessionId && !ctx.ownRequests.has(before.requestId)) {
        out.push({ category: 'capture_activity', tag: `capture:${id}`, titleKey: 'notify.captureEnd.title', bodyKey: 'notify.captureEnd.body', vars: { camera: name }, url, cameraId: id });
      }
    }
  }

  if (cur.nodes) {
    for (const [id, node] of Object.entries(cur.nodes)) {
      const vars = { node: id };
      const nodeDown = NODE_DOWN.has(node.state) ? true : node.state === 'reachable' ? false : null;
      track(
        `node:${id}`, nodeDown, baseline, mem,
        () => ({ category: 'node_health', tag: `node:${id}`, titleKey: 'notify.nodeDown.title', bodyKey: 'notify.nodeDown.body', vars, url: '/system' }),
        () => ({ category: 'node_health', tag: `node:${id}`, titleKey: 'notify.nodeUp.title', bodyKey: 'notify.nodeUp.body', vars, url: '/system' }),
        out,
      );
      track(
        `space:${id}`, nodeDown === true ? null : node.low, baseline, mem,
        () => ({ category: 'node_health', tag: `space:${id}`, titleKey: 'notify.spaceLow.title', bodyKey: 'notify.spaceLow.body', vars, url: '/system' }),
        () => ({ category: 'node_health', tag: `space:${id}`, titleKey: 'notify.spaceOk.title', bodyKey: 'notify.spaceOk.body', vars, url: '/system' }),
        out,
      );
      const before = prev?.nodes?.[id];
      if (before && node.openAlerts > before.openAlerts) {
        out.push({ category: 'node_health', tag: `alerts:${id}`, titleKey: 'notify.nodeAlerts.title', bodyKey: 'notify.nodeAlerts.body', count: node.openAlerts, vars: { node: id }, url: '/system' });
      }
    }
  }

  if (cur.pending && prev?.pending) {
    const fresh = Object.entries(cur.pending).filter(([id]) => !(id in prev.pending!));
    if (fresh.length === 1) {
      out.push({ category: 'account_pending', tag: 'accounts', titleKey: 'notify.accountOne.title', bodyKey: 'notify.accountOne.body', vars: { name: fresh[0]![1] }, url: '/users' });
    } else if (fresh.length > 1) {
      out.push({ category: 'account_pending', tag: 'accounts', titleKey: 'notify.accountMany.title', bodyKey: 'notify.accountMany.body', count: fresh.length, vars: {}, url: '/users' });
    }
  }
  return out;
}

export interface QuietHours {
  enabled: boolean;
  start: string;
  end: string;
  timezone: string;
}

/** Minutes since midnight in the given zone; the browser zone when the name is unknown. */
function minutesIn(zone: string, at: Date): number {
  let parts: Intl.DateTimeFormatPart[];
  try {
    parts = new Intl.DateTimeFormat('en-GB', { timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(at);
  } catch {
    parts = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(at);
  }
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return get('hour') * 60 + get('minute');
}

const toMinutes = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));

/** True inside the quiet window. A window whose end is before its start runs past midnight. */
export function inQuietHours(q: QuietHours, at: Date): boolean {
  if (!q.enabled) return false;
  const now = minutesIn(q.timezone, at);
  const start = toMinutes(q.start);
  const end = toMinutes(q.end);
  if (start === end) return false;
  return start < end ? now >= start && now < end : now >= start || now < end;
}

export interface Filter {
  categories: Record<Category, boolean>;
  /** Empty means every camera the user can see. */
  cameraIds: readonly string[];
  quietHours: QuietHours | null;
  isAdmin: boolean;
}

/**
 * The notices the user asked for, now. `shown` holds the tags whose "down" notice was delivered:
 * a recovery is shown only after its outage was, so a silenced outage (quiet hours, a category
 * that was off) does not end with a lone "back" notice. The set is updated here.
 */
export function wanted(notices: Notice[], f: Filter, at: Date, shown: Set<string> = new Set()): Notice[] {
  const quiet = f.quietHours !== null && inQuietHours(f.quietHours, at);
  const out = quiet ? [] : notices.filter((n) => {
    if (!f.categories[n.category]) return false;
    if (CATEGORIES.find((c) => c.key === n.category)?.adminOnly && !f.isAdmin) return false;
    if (n.cameraId && f.cameraIds.length > 0 && !f.cameraIds.includes(n.cameraId)) return false;
    return n.phase !== 'up' || shown.has(n.tag);
  });
  for (const n of notices) {
    if (n.phase === 'up') shown.delete(n.tag);
  }
  for (const n of out) {
    if (n.phase === 'down') shown.add(n.tag);
  }
  return out;
}
