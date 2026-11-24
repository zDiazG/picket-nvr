import { DX_MAX, DY_MAX, REST, type EyeState, type Spline } from './geometry.ts';

/**
 * The eye's actions as keyframe segments, ported from the generator's timeline
 * (tools/brand/eyegen.py). Each action starts and ends at rest. Holds inside an action
 * (looking at a target, a closed lid) belong to the action; the pauses between actions are
 * the scheduler's.
 */
export type EyeAction = 'glance' | 'blink' | 'double-blink' | 'pupil';
export const EYE_ACTIONS: readonly EyeAction[] = ['glance', 'blink', 'double-blink', 'pupil'];

export interface Segment {
  /** Seconds. */
  dur: number;
  to: EyeState;
  spline: Spline;
}

/** Which switches allow nested moves (a blink during a glance, a pupil reaction at the target). */
export interface EyeFlags {
  glance: boolean;
  blink: boolean;
  pupil: boolean;
}

const SMOOTH: Spline = [0.45, 0, 0.55, 1];
const LINEAR: Spline = [0, 0, 1, 1];

export type Random = () => number;

export const uniform = (r: Random, a: number, b: number) => a + (b - a) * r();

/** Python's random.triangular(low, high, mode). */
export function triangular(r: Random, low: number, high: number, mode: number): number {
  let u = r();
  let c = (mode - low) / (high - low);
  let lo = low;
  let hi = high;
  if (u > c) {
    u = 1 - u;
    c = 1 - c;
    [lo, hi] = [hi, lo];
  }
  return lo + (hi - lo) * Math.sqrt(u * c);
}

class Builder {
  readonly segments: Segment[] = [];
  cur: EyeState = REST;
  constructor(
    readonly r: Random,
    readonly flags: EyeFlags,
  ) {}

  to(dur: number, s: EyeState, spline: Spline = SMOOTH) {
    this.segments.push({ dur, to: s, spline });
    this.cur = s;
  }

  hold(dur: number) {
    this.to(dur, this.cur, LINEAR);
  }

  blink(double = false) {
    const base = this.cur;
    const shut = { ...base, ot: 0, ob: 0 };
    for (let i = 0; i < (double ? 2 : 1); i++) {
      this.to(0.07, shut, [0.5, 0, 1, 1]);
      this.hold(0.03);
      this.to(0.11, base, [0, 0, 0.4, 1]);
      if (double && i === 0) this.hold(0.12);
    }
  }

  maybeBlink(p: number) {
    if (this.flags.blink && this.r() < p) this.blink(this.r() < 0.15);
  }

  pupil(during = false) {
    const r = this.r;
    const size = r() < 0.5 ? uniform(r, 1.3, 1.55) : uniform(r, 0.58, 0.75);
    const b = this.cur;
    this.to(uniform(r, 0.35, 0.9), { ...b, pr: size }, [0.12, 0.7, 0.35, 1]);
    this.hold(during ? uniform(r, 0.3, 1.0) : uniform(r, 0.8, 3.0));
    if (!during) this.to(uniform(r, 0.6, 1.4), { ...b, pr: 1 }, [0.2, 0.5, 0.4, 1]);
  }

  glance() {
    const r = this.r;
    const slow = r() < 0.2;
    const move = slow ? uniform(r, 1.1, 1.65) : uniform(r, 0.16, 0.5);
    const hold = slow ? uniform(r, 1.4, 2.75) : uniform(r, 0.35, 1.3);
    const k = r();
    const kind = k < 0.5 ? 'h' : k < 0.75 ? 'v' : 'd';
    const sx = r() < 0.5 ? -1 : 1;
    const sy = r() < 0.5 ? -1 : 1;
    const mag = uniform(r, 0.7, 1.0);
    let dx: number;
    let dy: number;
    if (kind === 'h') [dx, dy] = [sx * DX_MAX * mag, uniform(r, -4, 4)];
    else if (kind === 'v') [dx, dy] = [uniform(r, -6, 6), sy * DY_MAX * mag];
    else [dx, dy] = [sx * DX_MAX * mag * 0.8, sy * DY_MAX * mag * 0.85];
    const o = r() < 0.25 ? uniform(r, 0.66, 0.78) : 1;
    this.maybeBlink(0.18);
    this.to(move, { dx, dy, ot: o, ob: Math.min(1, o + 0.08), pr: 1 });
    if (this.flags.pupil && r() < 0.06) this.pupil(true); // rare: the pupil reacts at the target
    this.hold(hold);
    if (r() < 0.25) {
      // look to the other side
      this.maybeBlink(0.25);
      const dx2 = kind !== 'v' ? -dx : dx;
      const dy2 = kind !== 'v' ? dy : -dy;
      this.to(move * uniform(r, 0.8, 1.2), { ...this.cur, dx: dx2, dy: dy2 });
      this.hold(hold * uniform(r, 0.6, 1.0));
    }
    this.to(move * uniform(r, 0.8, 1.1), REST);
    this.maybeBlink(0.18);
  }
}

/** The segments of one action, from rest back to rest. */
export function actionSegments(action: EyeAction, r: Random, flags: EyeFlags): Segment[] {
  const b = new Builder(r, flags);
  if (action === 'glance') b.glance();
  else if (action === 'blink') b.blink();
  else if (action === 'double-blink') b.blink(true);
  else b.pupil();
  const c = b.cur;
  if (c.dx !== 0 || c.dy !== 0 || c.ot !== 1 || c.ob !== 1 || c.pr !== 1) b.to(0.2, REST);
  return b.segments;
}

export const duration = (segments: readonly Segment[]) => segments.reduce((a, s) => a + s.dur, 0);
