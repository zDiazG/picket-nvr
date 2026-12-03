import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { actionSegments, duration, type EyeAction, type EyeFlags } from './actions.ts';
import { DX_MAX, REST, ease, paths } from './geometry.ts';
import { EyeScheduler, PACES, playEye, registerEyePlayer, type Pace } from './scheduler.ts';

describe('eye geometry', () => {
  it('draws the same paths as the icon generator', () => {
    // Expected strings from tools/brand/eyegen.py paths().
    expect(paths(REST, 11)).toEqual({
      lid: 'M-94 0C-50 -99 50 -99 94 0C50 91 -50 91 -94 0Z',
      sclera: 'M-80 0C-50 -84 50 -84 80 0C50 76 -50 76 -80 0Z',
    });
    expect(paths({ ...REST, dx: -DX_MAX }, 11).lid).toBe('M-87 0C-50 -99 50 -99 97 0C50 91 -50 91 -87 0Z');
    expect(paths({ dx: 10, dy: -15, ot: 0.7, ob: 0.78, pr: 1.3 }, 12)).toEqual({
      lid: 'M-96 0C-50 -68 50 -68 93 0C50 82 -50 82 -96 0Z',
      sclera: 'M-80 0C-50 -57 50 -57 80 0C50 61 -50 61 -80 0Z',
    });
    expect(paths({ ...REST, ot: 0, ob: 0 }, 11).sclera).toBe('M-80 0C-50 6 50 6 80 0C50 6 -50 6 -80 0Z');
  });

  it('eases with SMIL key splines', () => {
    expect(ease([0, 0, 1, 1], 0.3)).toBeCloseTo(0.3, 3);
    expect(ease([0.45, 0, 0.55, 1], 0.5)).toBeCloseTo(0.5, 3);
    expect(ease([0.45, 0, 0.55, 1], 0.1)).toBeLessThan(0.1);
  });
});

describe('eye actions', () => {
  const all: EyeFlags = { glance: true, blink: true, pupil: true };
  it('start and end at rest; blinks are fast', () => {
    for (const a of ['glance', 'blink', 'double-blink', 'pupil'] as EyeAction[]) {
      for (let i = 0; i < 30; i++) {
        const s = actionSegments(a, Math.random, all);
        expect(s.at(-1)?.to).toEqual(REST);
      }
    }
    const blink = actionSegments('blink', Math.random, all);
    expect(blink[0]?.dur).toBeLessThanOrEqual(0.08);
    expect(duration(actionSegments('double-blink', Math.random, all))).toBeGreaterThan(duration(blink));
  });

  it('a glance never blinks or reacts with the pupil when those switches are off', () => {
    for (let i = 0; i < 200; i++) {
      for (const s of actionSegments('glance', Math.random, { glance: true, blink: false, pupil: false })) {
        expect(s.to.ot).toBeGreaterThan(0.5);
        expect(s.to.pr).toBe(1);
      }
    }
  });
});

/** A seeded generator, so runs compare. */
function seeded(seed: number) {
  let x = seed;
  return () => {
    x = (x * 1664525 + 1013904223) % 4294967296;
    return x / 4294967296;
  };
}

describe('eye scheduler', () => {
  let raf: Mock<(cb: () => void) => number>;
  beforeEach(() => {
    vi.useFakeTimers();
    raf = vi.fn((cb: () => void) => setTimeout(cb, 16) as unknown as number);
  });
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  });

  function make(flags: EyeFlags, pauseScale = 1, seed = 7) {
    const events: { action: EyeAction; phase: 'start' | 'end'; at: number }[] = [];
    const states: { ot: number; pr: number }[] = [];
    const s = new EyeScheduler({
      flags,
      pauseScale,
      random: seeded(seed),
      now: () => Date.now(),
      raf,
      caf: (id) => clearTimeout(id),
      onState: (st) => states.push({ ot: st.ot, pr: st.pr }),
      onAction: (action, phase) => events.push({ action, phase, at: Date.now() }),
    });
    return { s, events, states };
  }

  it('the pause scale shortens only the pauses, never the actions', () => {
    const start = Date.now();
    const slow = make({ glance: false, blink: true, pupil: false }, 1);
    slow.s.start();
    vi.advanceTimersByTime(200_000);
    slow.s.stop();
    const fast = make({ glance: false, blink: true, pupil: false }, 0.1);
    const start2 = Date.now();
    fast.s.start();
    vi.advanceTimersByTime(200_000);
    fast.s.stop();

    const firstStart = (e: typeof slow.events, t0: number) => (e.find((x) => x.phase === 'start')?.at ?? NaN) - t0;
    expect(firstStart(fast.events, start2)).toBeCloseTo(firstStart(slow.events, start) * 0.1, -2);
    const lengths = (e: typeof slow.events) =>
      e.filter((x) => x.phase === 'end').map((end, i) => end.at - (e.filter((x) => x.phase === 'start')[i]?.at ?? 0));
    const a = lengths(slow.events);
    const b = lengths(fast.events);
    expect(a.length).toBeGreaterThan(0);
    // Same seed, same actions: each one lasts as long at either scale (to one frame).
    for (let i = 0; i < Math.min(a.length, b.length); i++) expect(Math.abs((a[i] ?? 0) - (b[i] ?? 0))).toBeLessThanOrEqual(32);
    expect(b.length).toBeGreaterThan(a.length);
  });

  it('never fires an action whose switch is off, and nothing at all with every switch off', () => {
    const none = make({ glance: false, blink: false, pupil: false });
    none.s.start();
    vi.advanceTimersByTime(3_600_000);
    expect(none.events).toEqual([]);
    expect(raf).not.toHaveBeenCalled();
    none.s.stop();

    const glanceOnly = make({ glance: true, blink: false, pupil: false }, 0.02);
    glanceOnly.s.start();
    vi.advanceTimersByTime(600_000);
    glanceOnly.s.stop();
    expect(glanceOnly.events.length).toBeGreaterThan(10);
    expect(new Set(glanceOnly.events.map((e) => e.action))).toEqual(new Set(['glance']));
    expect(glanceOnly.states.every((st) => st.ot > 0.5 && st.pr === 1)).toBe(true);
  });

  it('stops scheduling while the page is hidden and resumes when it is shown', () => {
    const run = make({ glance: true, blink: true, pupil: true }, 0.02);
    run.s.start();
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    document.dispatchEvent(new Event('visibilitychange'));
    const calls = raf.mock.calls.length;
    const seen = run.events.length;
    vi.advanceTimersByTime(3_600_000);
    expect(run.events.length).toBe(seen);
    expect(raf.mock.calls.length).toBe(calls);
    expect(vi.getTimerCount()).toBe(0);
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(60_000);
    expect(run.events.length).toBeGreaterThan(seen);
    run.s.stop();
  });

  it('uses animation frames only while an action runs', () => {
    const run = make({ glance: false, blink: true, pupil: false });
    run.s.start();
    expect(raf).not.toHaveBeenCalled(); // idle: one timeout, no frames
    expect(vi.getTimerCount()).toBe(1);
    vi.advanceTimersByTime(200_000);
    const ends = run.events.filter((e) => e.phase === 'end').length;
    expect(ends).toBeGreaterThan(0);
    expect(run.s.busy).toBe(false);
    run.s.stop();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('plays an action on request, also when its switch is off', () => {
    const run = make({ glance: false, blink: false, pupil: false });
    run.s.start();
    const off = registerEyePlayer((a) => run.s.play(a));
    playEye('double-blink');
    vi.advanceTimersByTime(2_000);
    off();
    expect(run.events.map((e) => `${e.action}:${e.phase}`)).toEqual(['double-blink:start', 'double-blink:end']);
    expect(run.states.some((st) => st.ot === 0)).toBe(true);
    run.s.stop();
  });
});

describe('eye scheduler paces', () => {
  let raf: Mock<(cb: () => void) => number>;
  const ALL: EyeFlags = { glance: true, blink: true, pupil: true };
  beforeEach(() => {
    vi.useFakeTimers();
    raf = vi.fn((cb: () => void) => setTimeout(cb, 16) as unknown as number);
  });
  afterEach(() => vi.useRealTimers());

  function run(opts: { pace?: Pace; random?: () => number; flags?: EyeFlags }) {
    const starts: number[] = [];
    const t0 = Date.now();
    const s = new EyeScheduler({
      flags: opts.flags ?? ALL,
      pace: opts.pace,
      random: opts.random ?? seeded(3),
      now: () => Date.now(),
      raf,
      caf: (id) => clearTimeout(id),
      onState: () => {},
      onAction: (_action, phase) => {
        if (phase === 'start') starts.push(Date.now() - t0);
      },
    });
    return { s, starts };
  }

  it('the calm pace keeps the generator rhythm, and the faster paces share one set of movement shares', () => {
    expect(PACES.calm.cooldown).toEqual([10, 80, 30]);
    expect(PACES.calm.weights).toEqual({ pupil: 0.035, glance: 0.725, blink: 0.18, 'double-blink': 0.06 });
    expect(PACES.normal.cooldown).toEqual([4, 30, 12]);
    expect(PACES.lively.cooldown).toEqual([2, 14, 6]);
    expect(PACES.normal.weights).toEqual({ pupil: 0.04, glance: 0.6, blink: 0.28, 'double-blink': 0.08 });
    expect(PACES.lively.weights).toEqual(PACES.normal.weights);
    for (const pace of Object.values(PACES)) {
      expect(Object.values(pace.weights).reduce((a, b) => a + b, 0)).toBeCloseTo(1, 10);
    }
  });

  it.each(['calm', 'normal', 'lively'] as const)('the %s pace waits its low pause before the first movement', (pace) => {
    const { s, starts } = run({ pace, random: () => 0 });
    s.start();
    vi.advanceTimersByTime(PACES[pace].cooldown[0] * 1000 - 1);
    expect(starts).toEqual([]);
    vi.advanceTimersByTime(2);
    expect(starts).toEqual([PACES[pace].cooldown[0] * 1000]);
    s.stop();
  });

  it.each(['calm', 'normal', 'lively'] as const)('the %s pace waits up to its high pause', (pace) => {
    const { s, starts } = run({ pace, random: () => 0.999999999 });
    s.start();
    const [, high] = PACES[pace].cooldown;
    vi.advanceTimersByTime(high * 1000 - 2000);
    expect(starts).toEqual([]);
    vi.advanceTimersByTime(2001);
    expect(starts).toHaveLength(1);
    s.stop();
  });

  it('plays at normal pace when none is given', () => {
    const { s, starts } = run({ random: () => 0 });
    s.start();
    vi.advanceTimersByTime(PACES.normal.cooldown[0] * 1000 + 1);
    expect(starts).toEqual([PACES.normal.cooldown[0] * 1000]);
    s.stop();
  });

  it('a pace change replaces the pause that is running', () => {
    const { s, starts } = run({ pace: 'calm', random: () => 0, flags: { glance: true, blink: false, pupil: false } });
    s.start();
    vi.advanceTimersByTime(1000);
    s.setPace('lively');
    vi.advanceTimersByTime(PACES.lively.cooldown[0] * 1000 - 1);
    expect(starts).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(starts).toEqual([3000]);
    s.stop();
  });
});
