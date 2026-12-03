import { describe, expect, it } from 'vitest';
import {
  CONFIRM_POLLS,
  DEFAULT_CATEGORIES,
  diff,
  emptyMemory,
  inQuietHours,
  wanted,
  type CameraSnap,
  type Category,
  type Filter,
  type Memory,
  type NodeSnap,
  type Notice,
  type QuietHours,
  type Snapshot,
} from './rules.ts';

const NO_OWN = { ownRequests: new Set<string>() };

function cam(over: Partial<CameraSnap> = {}): CameraSnap {
  return { name: 'Front door', capture: 'capturing', recording: 'recording', nodeReachable: true, ...over };
}

/** One camera, cam01, in the given state. */
function one(over: Partial<CameraSnap> = {}, extra: Partial<Snapshot> = {}): Snapshot {
  return { cameras: { cam01: cam(over) }, ...extra };
}

const UP = one();
const DOWN = one({ capture: 'unreachable' });

/** Feeds snapshots in order, as the engine does, and returns the notices produced by each poll. */
function run(seq: Snapshot[], ctx = NO_OWN): Notice[][] {
  const mem: Memory = emptyMemory();
  const outs: Notice[][] = [];
  let prev: Snapshot | null = null;
  for (const cur of seq) {
    outs.push(diff(prev, cur, mem, ctx));
    prev = cur;
  }
  return outs;
}

const flat = (outs: Notice[][]) => outs.flat();
const repeat = <T>(item: T, n: number): T[] => Array.from({ length: n }, () => item);

describe('diff: camera offline', () => {
  it('treats the first snapshot as a baseline, even when a camera is already down', () => {
    expect(run([DOWN])).toEqual([[]]);
    expect(flat(run([DOWN, DOWN, DOWN]))).toEqual([]);
  });

  it('gives nothing for a camera down for one poll, and nothing when it comes back', () => {
    expect(run([UP, DOWN, UP]).map((o) => o.length)).toEqual([0, 0, 0]);
  });

  it(`gives exactly one notice after CONFIRM_POLLS (${CONFIRM_POLLS}) polls down`, () => {
    const outs = run([UP, ...repeat(DOWN, CONFIRM_POLLS)]);
    expect(flat(outs)).toHaveLength(1);
    expect(outs.findIndex((o) => o.length > 0)).toBe(CONFIRM_POLLS);
    expect(flat(outs)[0]).toMatchObject({
      category: 'camera_offline',
      tag: 'camera:cam01',
      titleKey: 'notify.cameraDown.title',
      bodyKey: 'notify.cameraDown.body',
      vars: { camera: 'Front door' },
      url: '/camera/cam01',
      cameraId: 'cam01',
    });
  });

  it('gives no repeats while the camera stays down', () => {
    expect(flat(run([UP, ...repeat(DOWN, CONFIRM_POLLS + 4)]))).toHaveLength(1);
  });

  it.each(['unreachable', 'stalled'])('counts a capture of "%s" as down', (capture) => {
    expect(flat(run([UP, ...repeat(one({ capture }), CONFIRM_POLLS)]))).toHaveLength(1);
  });

  it.each([
    [true, 'notify.cameraDown.body'],
    [false, 'notify.cameraDown.bodyNode'],
  ])('names the node when the camera is down and its node does not answer (nodeReachable %s)', (nodeReachable, bodyKey) => {
    const down = one({ capture: 'unreachable', nodeReachable });
    expect(flat(run([UP, ...repeat(down, CONFIRM_POLLS)]))[0]?.bodyKey).toBe(bodyKey);
  });

  it('reports the recovery once after a notified down', () => {
    const outs = run([UP, ...repeat(DOWN, CONFIRM_POLLS), UP, UP]);
    const notices = flat(outs);
    expect(notices).toHaveLength(2);
    expect(notices[1]).toMatchObject({ category: 'camera_offline', titleKey: 'notify.cameraUp.title', bodyKey: 'notify.cameraUp.body', tag: 'camera:cam01' });
    expect(outs[CONFIRM_POLLS + 1]).toHaveLength(1);
    expect(outs[CONFIRM_POLLS + 2]).toHaveLength(0);
  });

  it('gives nothing when a camera that was down at the baseline comes back', () => {
    expect(flat(run([DOWN, DOWN, UP]))).toEqual([]);
  });

  it('keeps the down count through an unknown capture', () => {
    const unknown = one({ capture: 'unknown' });
    const outs = run([UP, DOWN, unknown, DOWN]);
    expect(outs.map((o) => o.length)).toEqual([0, 0, 0, 1]);
  });
});

describe('diff: recording stopped', () => {
  const stopped = one({ recording: 'stopped' });

  it('reports a stopped recording after CONFIRM_POLLS polls', () => {
    const notices = flat(run([UP, ...repeat(stopped, CONFIRM_POLLS)]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'recording_stopped', tag: 'recording:cam01', titleKey: 'notify.recordingDown.title', bodyKey: 'notify.recordingDown.body', cameraId: 'cam01' }),
    ]);
  });

  it('reports the resumed recording once', () => {
    const notices = flat(run([UP, ...repeat(stopped, CONFIRM_POLLS), UP]));
    expect(notices.map((n) => n.titleKey)).toEqual(['notify.recordingDown.title', 'notify.recordingUp.title']);
  });

  it('is suppressed while the camera itself is down, so one problem is reported once', () => {
    const both = one({ capture: 'unreachable', recording: 'stopped' });
    const notices = flat(run([UP, ...repeat(both, CONFIRM_POLLS + 2)]));
    expect(notices.map((n) => n.category)).toEqual(['camera_offline']);
  });

  it('keeps the down count through an unknown recording state', () => {
    const unknown = one({ recording: 'unknown' });
    expect(run([UP, stopped, unknown, stopped]).map((o) => o.length)).toEqual([0, 0, 0, 1]);
  });
});

describe('diff: capture activity', () => {
  const withCapture = (captures: Snapshot['captures']) => one({}, { captures });
  const session = (sessionId: string, requestId: string) => ({ sessionId, requestId });

  it('gives nothing on the baseline', () => {
    expect(run([withCapture({ cam01: session('s1', 'r-other') })])).toEqual([[]]);
  });

  it('announces a manual recording another user starts', () => {
    const notices = flat(run([withCapture({ cam01: null }), withCapture({ cam01: session('s1', 'r-other') })]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'capture_activity', tag: 'capture:cam01', titleKey: 'notify.captureStart.title', vars: { camera: 'Front door' } }),
    ]);
  });

  it('announces the end of a manual recording another user started', () => {
    const notices = flat(run([withCapture({ cam01: session('s1', 'r-other') }), withCapture({ cam01: null })]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'capture_activity', tag: 'capture:cam01', titleKey: 'notify.captureEnd.title', vars: { camera: 'Front door' } }),
    ]);
  });

  it('stays silent for a manual recording this browser started', () => {
    const own = { ownRequests: new Set(['r-own']) };
    const seq = [withCapture({ cam01: null }), withCapture({ cam01: session('s1', 'r-own') }), withCapture({ cam01: null })];
    expect(flat(run(seq, own))).toEqual([]);
  });

  it('does not compare a camera that was not watched in the previous poll', () => {
    expect(flat(run([withCapture({}), withCapture({ cam01: session('s1', 'r-other') })]))).toEqual([]);
  });
});

describe('diff: node health', () => {
  const node = (over: Partial<NodeSnap> = {}): NodeSnap => ({ state: 'reachable', openAlerts: 0, low: false, ...over });
  const withNode = (n: NodeSnap): Snapshot => ({ cameras: {}, nodes: { 'node-a': n } });
  const ok = withNode(node());

  it.each(['unreachable', 'refused'])('reports a node "%s" for CONFIRM_POLLS polls, once', (state) => {
    const notices = flat(run([ok, ...repeat(withNode(node({ state })), CONFIRM_POLLS + 1)]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'node_health', tag: 'node:node-a', titleKey: 'notify.nodeDown.title', vars: { node: 'node-a' }, url: '/system' }),
    ]);
  });

  it('gives nothing for a node down for one poll', () => {
    expect(run([ok, withNode(node({ state: 'unreachable' })), ok]).map((o) => o.length)).toEqual([0, 0, 0]);
  });

  it('reports the node back once after a notified down', () => {
    const notices = flat(run([ok, ...repeat(withNode(node({ state: 'unreachable' })), CONFIRM_POLLS), ok]));
    expect(notices.map((n) => n.titleKey)).toEqual(['notify.nodeDown.title', 'notify.nodeUp.title']);
  });

  it('keeps the down count through an unknown node state', () => {
    const unknown = withNode(node({ state: 'unknown' }));
    const bad = withNode(node({ state: 'unreachable' }));
    expect(run([ok, bad, unknown, bad]).map((o) => o.length)).toEqual([0, 0, 0, 1]);
  });

  it('reports low space after CONFIRM_POLLS polls and space again when it recovers', () => {
    const low = withNode(node({ low: true }));
    const notices = flat(run([ok, low, low, ok]));
    expect(notices.map((n) => [n.titleKey, n.tag])).toEqual([
      ['notify.spaceLow.title', 'space:node-a'],
      ['notify.spaceOk.title', 'space:node-a'],
    ]);
  });

  it('reports a rise in open alerts with the new count', () => {
    const notices = flat(run([withNode(node({ openAlerts: 1 })), withNode(node({ openAlerts: 3 }))]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'node_health', tag: 'alerts:node-a', titleKey: 'notify.nodeAlerts.title', bodyKey: 'notify.nodeAlerts.body', count: 3, vars: { node: 'node-a' } }),
    ]);
  });

  it('gives nothing for a fall in open alerts or on the baseline', () => {
    expect(flat(run([withNode(node({ openAlerts: 3 })), withNode(node({ openAlerts: 1 }))]))).toEqual([]);
    expect(run([withNode(node({ openAlerts: 5 }))])).toEqual([[]]);
  });
});

describe('diff: pending accounts', () => {
  const pending = (p: Record<string, string>): Snapshot => ({ cameras: {}, pending: p });

  it('names the one new account', () => {
    const notices = flat(run([pending({ u1: 'Ana' }), pending({ u1: 'Ana', u2: 'Bruno' })]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'account_pending', tag: 'accounts', titleKey: 'notify.accountOne.title', vars: { name: 'Bruno' }, url: '/users' }),
    ]);
  });

  it('counts several new accounts', () => {
    const notices = flat(run([pending({}), pending({ u1: 'A', u2: 'B', u3: 'C' })]));
    expect(notices).toEqual([
      expect.objectContaining({ category: 'account_pending', titleKey: 'notify.accountMany.title', bodyKey: 'notify.accountMany.body', count: 3 }),
    ]);
  });

  it('gives nothing on the baseline or when nothing is new', () => {
    expect(run([pending({ u1: 'Ana', u2: 'Bruno' })])).toEqual([[]]);
    expect(flat(run([pending({ u1: 'Ana' }), pending({ u1: 'Ana' })]))).toEqual([]);
  });
});

describe('wanted', () => {
  const at = (hhmm: string) => new Date(`2026-12-03T${hhmm}:00Z`);
  const notice = (category: Category, cameraId?: string): Notice => ({
    category,
    tag: category,
    titleKey: 'notify.cameraDown.title',
    bodyKey: 'notify.cameraDown.body',
    vars: {},
    url: '/',
    cameraId,
  });
  const filter = (over: Partial<Filter> = {}): Filter => ({
    categories: { ...DEFAULT_CATEGORIES },
    cameraIds: [],
    quietHours: null,
    isAdmin: true,
    ...over,
  });
  const NOON = at('12:00');

  it('drops a category the user turned off', () => {
    const f = filter({ categories: { ...DEFAULT_CATEGORIES, camera_offline: false } });
    const kept = wanted([notice('camera_offline', 'cam01'), notice('recording_stopped', 'cam01')], f, NOON);
    expect(kept.map((n) => n.category)).toEqual(['recording_stopped']);
  });

  it('drops manual recordings while the category is off by default', () => {
    expect(wanted([notice('capture_activity')], filter(), NOON)).toEqual([]);
    expect(wanted([notice('capture_activity')], filter({ categories: { ...DEFAULT_CATEGORIES, capture_activity: true } }), NOON)).toHaveLength(1);
  });

  it.each(['node_health', 'account_pending'] as const)('drops the admin-only category %s for a non-admin', (category) => {
    expect(wanted([notice(category)], filter({ isAdmin: false }), NOON)).toEqual([]);
    expect(wanted([notice(category)], filter({ isAdmin: true }), NOON)).toHaveLength(1);
  });

  it('keeps a camera category for a non-admin', () => {
    expect(wanted([notice('camera_offline', 'cam01')], filter({ isAdmin: false }), NOON)).toHaveLength(1);
  });

  it('keeps only the chosen cameras, and every notice without a camera', () => {
    const notices = [notice('camera_offline', 'cam01'), notice('camera_offline', 'cam02'), notice('node_health')];
    expect(wanted(notices, filter({ cameraIds: ['cam01'] }), NOON).map((n) => n.cameraId)).toEqual(['cam01', undefined]);
    expect(wanted(notices, filter({ cameraIds: [] }), NOON)).toHaveLength(3);
  });

  it('delivers nothing inside quiet hours and everything outside them', () => {
    const quiet: QuietHours = { enabled: true, start: '22:00', end: '07:00', timezone: 'UTC' };
    const notices = [notice('camera_offline', 'cam01')];
    expect(wanted(notices, filter({ quietHours: quiet }), at('23:30'))).toEqual([]);
    expect(wanted(notices, filter({ quietHours: quiet }), NOON)).toHaveLength(1);
  });
});

describe('inQuietHours', () => {
  const hours = (start: string, end: string, extra: Partial<QuietHours> = {}): QuietHours => ({ enabled: true, start, end, timezone: 'UTC', ...extra });
  const at = (hhmm: string) => new Date(`2026-12-03T${hhmm}:00Z`);

  const rows: [string, QuietHours, string, boolean][] = [
    ['inside a window within one day', hours('09:00', '17:00'), '08:59', false],
    ['the first minute of a window within one day', hours('09:00', '17:00'), '09:00', true],
    ['the middle of a window within one day', hours('09:00', '17:00'), '12:00', true],
    ['the last minute of a window within one day', hours('09:00', '17:00'), '16:59', true],
    ['the end minute of a window within one day (end is exclusive)', hours('09:00', '17:00'), '17:00', false],
    ['late evening in a window across midnight', hours('22:00', '07:00'), '23:59', true],
    ['just after midnight in a window across midnight', hours('22:00', '07:00'), '00:00', true],
    ['early morning in a window across midnight', hours('22:00', '07:00'), '06:59', true],
    ['the end minute of a window across midnight (end is exclusive)', hours('22:00', '07:00'), '07:00', false],
    ['midday, outside a window across midnight', hours('22:00', '07:00'), '12:00', false],
    ['a window whose start equals its end', hours('10:00', '10:00'), '10:00', false],
    ['a window whose start equals its end, at another time', hours('10:00', '10:00'), '12:00', false],
    ['a disabled window', hours('09:00', '17:00', { enabled: false }), '12:00', false],
  ];
  it.each(rows.map(([label, q, hhmm, expected]) => [`${label}, ${hhmm} is ${expected}`, q, hhmm, expected] as const))('%s', (_title, q, hhmm, expected) => {
    expect(inQuietHours(q, at(hhmm))).toBe(expected);
  });

  it('reads the clock in the window time zone', () => {
    const sao = hours('09:00', '17:00', { timezone: 'America/Sao_Paulo' });
    // 12:00 UTC is 09:00 in Sao Paulo (UTC-3, no daylight saving since 2019).
    expect(inQuietHours(sao, at('12:00'))).toBe(true);
    expect(inQuietHours(sao, at('11:59'))).toBe(false);
  });
});

describe('wanted, recovery after a silenced outage', () => {
  const all = { camera_offline: true, recording_stopped: true, capture_activity: false, node_health: true, account_pending: true };
  const down: Notice = { category: 'camera_offline', tag: 'camera:cam01', titleKey: 'notify.cameraDown.title', bodyKey: 'notify.cameraDown.body', vars: { camera: 'Front' }, url: '/camera/cam01', cameraId: 'cam01', phase: 'down' };
  const up: Notice = { ...down, titleKey: 'notify.cameraUp.title', bodyKey: 'notify.cameraUp.body', phase: 'up' };
  const noon = new Date('2026-12-03T12:00:00Z');
  const quiet = { enabled: true, start: '11:00', end: '13:00', timezone: 'UTC' };

  it('shows the recovery of an outage that was shown, once', () => {
    const shown = new Set<string>();
    const f = { categories: all, cameraIds: [], quietHours: null, isAdmin: false };
    expect(wanted([down], f, noon, shown)).toEqual([down]);
    expect(wanted([up], f, noon, shown)).toEqual([up]);
    expect(wanted([up], f, noon, shown)).toEqual([]);
  });

  it('drops the recovery when the outage fell in quiet hours', () => {
    const shown = new Set<string>();
    expect(wanted([down], { categories: all, cameraIds: [], quietHours: quiet, isAdmin: false }, noon, shown)).toEqual([]);
    const later = new Date('2026-12-03T14:00:00Z');
    expect(wanted([up], { categories: all, cameraIds: [], quietHours: quiet, isAdmin: false }, later, shown)).toEqual([]);
  });

  it('drops the recovery when the category was off during the outage', () => {
    const shown = new Set<string>();
    expect(wanted([down], { categories: { ...all, camera_offline: false }, cameraIds: [], quietHours: null, isAdmin: false }, noon, shown)).toEqual([]);
    expect(wanted([up], { categories: all, cameraIds: [], quietHours: null, isAdmin: false }, noon, shown)).toEqual([]);
  });
});
