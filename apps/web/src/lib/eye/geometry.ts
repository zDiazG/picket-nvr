/**
 * The Picket eye geometry, ported from tools/brand/eyegen.py so the inlined logo moves the
 * same shapes the generated icons animate. Local coordinates centred on (0, 0).
 */
export const W = 80; // half width of the opening
export const TOP = 84; // top control height when fully open
export const BOT = 76; // bottom control height when fully open
export const YC = 6; // line where the lids meet when closed
export const KX = 0.62; // control point x as a share of W
export const DX_MAX = 32; // iris travel
export const DY_MAX = 20;
export const PUPIL_R = 19;

export interface EyeState {
  dx: number;
  dy: number;
  /** Top lid openness, 0 closed, 1 open. */
  ot: number;
  /** Bottom lid openness. */
  ob: number;
  /** Pupil size: 1 normal, below 1 focused, above 1 dilated. */
  pr: number;
}

export const REST: EyeState = Object.freeze({ dx: 0, dy: 0, ot: 1, ob: 1, pr: 1 });

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

function shape(ct: number, cb: number, left: number, right: number, digits: number): string {
  const kx = KX * W;
  const f = (v: number) => v.toFixed(digits);
  return `M${f(-left)} 0C${f(-kx)} ${f(ct)} ${f(kx)} ${f(ct)} ${f(right)} 0C${f(kx)} ${f(cb)} ${f(-kx)} ${f(cb)} ${f(-left)} 0Z`;
}

/**
 * The lid outline and the sclera for a state and a base lid thickness `t`. With `digits` 0
 * the strings equal the generator's; the live logo uses 1 for smoother motion.
 */
export function paths(s: EyeState, t: number, digits = 0): { lid: string; sclera: string } {
  const ct = YC * (1 - s.ot) - TOP * s.ot;
  const cb = YC * (1 - s.ob) + BOT * s.ob;
  const sclera = shape(ct, cb, W, W, digits);
  const fy = clamp(s.dy / DY_MAX, -1, 1);
  const fx = clamp(s.dx / DX_MAX, -1, 1);
  const squint = 1 + 0.35 * (1 - Math.min(s.ot, s.ob)); // skin bunches as the eye narrows
  const tt = t * squint * (1 - 0.5 * Math.max(0, -fy) + 0.3 * Math.max(0, fy));
  const tb = t * squint * (1 - 0.5 * Math.max(0, fy) + 0.3 * Math.max(0, -fy));
  const tl = t * (1 - 0.5 * Math.max(0, -fx) + 0.25 * Math.max(0, fx));
  const tr = t * (1 - 0.5 * Math.max(0, fx) + 0.25 * Math.max(0, -fx));
  const lid = shape(ct - tt / 0.75, cb + tb / 0.75, W + 1.25 * tl, W + 1.25 * tr, digits);
  return { lid, sclera };
}

/** A cubic-bezier easing as in SMIL keySplines ("x1 y1 x2 y2"). */
export type Spline = readonly [number, number, number, number];

export function ease(spline: Spline, x: number): number {
  const [x1, y1, x2, y2] = spline;
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const bez = (a: number, b: number, u: number) => 3 * a * u * (1 - u) ** 2 + 3 * b * u * u * (1 - u) + u ** 3;
  // Bisection on x(u); 20 steps are far below a pixel at icon sizes.
  let lo = 0;
  let hi = 1;
  let u = x;
  for (let i = 0; i < 20; i++) {
    u = (lo + hi) / 2;
    if (bez(x1, x2, u) < x) lo = u;
    else hi = u;
  }
  return bez(y1, y2, u);
}

export function mix(a: EyeState, b: EyeState, k: number): EyeState {
  return {
    dx: a.dx + (b.dx - a.dx) * k,
    dy: a.dy + (b.dy - a.dy) * k,
    ot: a.ot + (b.ot - a.ot) * k,
    ob: a.ob + (b.ob - a.ob) * k,
    pr: a.pr + (b.pr - a.pr) * k,
  };
}
