import { actionSegments, duration, triangular, uniform, type EyeAction, type EyeFlags, type Random, type Segment } from './actions.ts';
import { REST, ease, mix, type EyeState } from './geometry.ts';

/** Pauses between actions in seconds: low, high, mode. */
export type Cooldown = readonly [number, number, number];

/** The logo eye's rhythm, set by the instance (brand_pace). */
export type Pace = 'calm' | 'normal' | 'lively';

export interface PaceSpec {
  cooldown: Cooldown;
  /** Relative chance of each action. */
  weights: Record<EyeAction, number>;
}

/**
 * calm is the rhythm of the generator's app icons (about 40 s between movements on average).
 * normal and lively are faster; they keep the same shares of movement types as normal.
 */
export const PACES: Record<Pace, PaceSpec> = {
  calm: { cooldown: [10, 80, 30], weights: { pupil: 0.035, glance: 0.725, blink: 0.18, 'double-blink': 0.06 } },
  normal: { cooldown: [4, 30, 12], weights: { pupil: 0.04, glance: 0.6, blink: 0.28, 'double-blink': 0.08 } },
  lively: { cooldown: [2, 14, 6], weights: { pupil: 0.04, glance: 0.6, blink: 0.28, 'double-blink': 0.08 } },
};

export interface SchedulerOptions {
  flags: EyeFlags;
  /** Multiplies the pauses between actions only. */
  pauseScale?: number;
  /** Defaults to normal. */
  pace?: Pace;
  onState: (s: EyeState) => void;
  onAction?: (action: EyeAction, phase: 'start' | 'end') => void;
  random?: Random;
  now?: () => number;
  raf?: (cb: () => void) => number;
  caf?: (id: number) => void;
  doc?: Document;
}

const allowed = (a: EyeAction, f: EyeFlags) => (a === 'glance' ? f.glance : a === 'pupil' ? f.pupil : f.blink);

/**
 * Runs the eye with true randomness (Math.random by default). Idle time is one setTimeout;
 * requestAnimationFrame runs only while an action plays. Nothing is scheduled while the
 * page is hidden or when every switch is off.
 */
export class EyeScheduler {
  private flags: EyeFlags;
  private scale: number;
  private pace: PaceSpec;
  private readonly random: Random;
  private readonly now: () => number;
  private readonly raf: (cb: () => void) => number;
  private readonly caf: (id: number) => void;
  private readonly doc: Document;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private frame: number | null = null;
  private running: { action: EyeAction; segments: Segment[]; start: number; total: number } | null = null;
  private started = false;
  /** Extra rest owed after the last action (pupil, double blink), in unscaled seconds. */
  private rest = 0;

  constructor(private readonly opts: SchedulerOptions) {
    this.flags = { ...opts.flags };
    this.scale = opts.pauseScale ?? 1;
    this.pace = PACES[opts.pace ?? 'normal'];
    this.random = opts.random ?? Math.random;
    this.now = opts.now ?? (() => performance.now());
    this.raf = opts.raf ?? ((cb) => requestAnimationFrame(cb));
    this.caf = opts.caf ?? ((id) => cancelAnimationFrame(id));
    this.doc = opts.doc ?? document;
  }

  start(): void {
    if (this.started) return;
    this.started = true;
    this.doc.addEventListener('visibilitychange', this.onVisibility);
    this.schedule();
  }

  stop(): void {
    this.started = false;
    this.doc.removeEventListener('visibilitychange', this.onVisibility);
    this.halt();
  }

  setFlags(flags: EyeFlags): void {
    this.flags = { ...flags };
    if (!this.running) this.schedule();
  }

  setPauseScale(scale: number): void {
    if (scale === this.scale) return;
    this.scale = scale;
    if (!this.running) this.schedule();
  }

  /** Changes the rhythm. A pause that is waiting is replaced now; a movement in progress finishes first. */
  setPace(pace: Pace): void {
    const next = PACES[pace];
    if (next === this.pace) return;
    this.pace = next;
    if (!this.running) this.schedule();
  }

  /** Plays one action now, whatever the switches say (the admin test panel). */
  play(action: EyeAction): void {
    if (!this.started || this.doc.hidden) return;
    this.halt();
    this.run(action);
  }

  get busy(): boolean {
    return this.running !== null;
  }

  private onVisibility = () => {
    if (this.doc.hidden) this.halt();
    else this.schedule();
  };

  /** Stops any pending pause and any running action; the eye returns to rest. */
  private halt() {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    if (this.frame !== null) this.caf(this.frame);
    this.frame = null;
    if (this.running) {
      this.running = null;
      this.opts.onState(REST);
    }
  }

  private enabled(): EyeAction[] {
    return (Object.keys(this.pace.weights) as EyeAction[]).filter((a) => allowed(a, this.flags));
  }

  private schedule() {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    if (!this.started || this.doc.hidden || this.running || this.enabled().length === 0) return;
    const [lo, hi, mode] = this.pace.cooldown;
    const pause = (triangular(this.random, lo, hi, mode) + this.rest) * this.scale;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.rest = 0;
      const action = this.pick();
      if (action) this.run(action);
    }, pause * 1000);
  }

  private pick(): EyeAction | null {
    const options = this.enabled();
    const total = options.reduce((a, o) => a + this.pace.weights[o], 0);
    let x = this.random() * total;
    for (const o of options) {
      x -= this.pace.weights[o];
      if (x < 0) return o;
    }
    return options[options.length - 1] ?? null;
  }

  private run(action: EyeAction) {
    const segments = actionSegments(action, this.random, this.flags);
    this.running = { action, segments, start: this.now(), total: duration(segments) };
    this.opts.onAction?.(action, 'start');
    this.frame = this.raf(this.tick);
  }

  private tick = () => {
    this.frame = null;
    const run = this.running;
    if (!run) return;
    const t = (this.now() - run.start) / 1000;
    if (t >= run.total) {
      this.running = null;
      this.opts.onState(REST);
      this.opts.onAction?.(run.action, 'end');
      const [lo, hi, mode] = this.pace.cooldown;
      // The rarest actions get a longer rest after them, as in the generator.
      if (run.action === 'pupil') this.rest = uniform(this.random, mode, hi);
      else if (run.action === 'double-blink') this.rest = uniform(this.random, lo, mode);
      this.schedule();
      return;
    }
    let from: EyeState = REST;
    let elapsed = t;
    for (const s of run.segments) {
      if (elapsed < s.dur) {
        this.opts.onState(mix(from, s.to, ease(s.spline, s.dur > 0 ? elapsed / s.dur : 1)));
        break;
      }
      elapsed -= s.dur;
      from = s.to;
    }
    this.frame = this.raf(this.tick);
  };
}

// -- "play now" from the test panel ------------------------------------------------------------

const players = new Set<(a: EyeAction) => void>();

/** Lets a mounted logo eye receive play requests. Returns the unregister function. */
export function registerEyePlayer(play: (a: EyeAction) => void): () => void {
  players.add(play);
  return () => players.delete(play);
}

/** Plays an action on every mounted logo eye. */
export function playEye(action: EyeAction): void {
  players.forEach((p) => p(action));
}
