import type { Motion, MotionOverride } from '../api/types.ts';
import { PACES, type Pace } from './eye/scheduler.ts';

/**
 * Animation switches. The hub stores the instance switches (appearance.motion) and each
 * user's overrides (me/settings.motion); this browser resolves them, together with the
 * reduced-motion media query and the admin test mode, into one on/off value per switch.
 * The media query only counts for the categories set to follow it (follow_system).
 */
export type MotionCategory = 'brand' | 'recording' | 'interface';
export type BrandAction = 'glance' | 'blink' | 'pupil';

export const CATEGORIES: readonly MotionCategory[] = ['brand', 'recording', 'interface'];
export const BRAND_ACTIONS: readonly BrandAction[] = ['glance', 'blink', 'pupil'];

export const DEFAULT_MOTION: Motion = {
  enabled: true,
  categories: { brand: true, recording: true, interface: true },
  brand: { glance: true, blink: true, pupil: true },
  users_may_change: true,
  follow_system: { brand: false, recording: false, interface: false },
  brand_pace: 'normal',
};

export const PACE_NAMES = Object.keys(PACES) as Pace[];

/** The instance's logo eye pace. An unknown or missing value reads as normal. */
export function paceOf(value: unknown): Pace {
  return PACE_NAMES.includes(value as Pace) ? (value as Pace) : 'normal';
}

export const EMPTY_OVERRIDE: MotionOverride = {
  enabled: null,
  categories: { brand: null, recording: null, interface: null },
  brand: { glance: null, blink: null, pupil: null },
  follow_system: null,
};

/** Admin test mode, kept in this browser only. */
export interface MotionTest {
  active: boolean;
  /** Switches forced on in this browser, whatever the instance and user say. */
  force: { categories: Record<MotionCategory, boolean>; brand: Record<BrandAction, boolean> };
  /** Multiplies the pauses between eye actions, never the actions themselves. 0.02 to 1. */
  pauseScale: number;
}

export const MIN_PAUSE_SCALE = 0.02;

export const DEFAULT_TEST: MotionTest = {
  active: false,
  force: { categories: { brand: false, recording: false, interface: false }, brand: { glance: false, blink: false, pupil: false } },
  pauseScale: 1,
};

export interface EffectiveMotion {
  categories: Record<MotionCategory, boolean>;
  brand: Record<BrandAction, boolean>;
  /** The logo eye's rhythm, from the instance. */
  pace: Pace;
  pauseScale: number;
  testing: boolean;
}

export const clampScale = (v: number) => (Number.isFinite(v) ? Math.min(1, Math.max(MIN_PAUSE_SCALE, v)) : 1);

/** The user's explicit value, from the most general switch down: an explicit off above wins. */
function chain(...values: (boolean | null | undefined)[]): boolean | null {
  let explicit: boolean | null = null;
  for (const v of values) {
    if (v === false) return false;
    if (v === true) explicit = true;
  }
  return explicit;
}

/** Whether the reduced-motion media query applies to a category: the user's choice, else the instance's. */
export function followsSystem(instance: Motion, user: MotionOverride | null | undefined, c: MotionCategory): boolean {
  return user?.follow_system ?? instance.follow_system?.[c] ?? false;
}

/**
 * Resolution order per switch:
 * 1. The instance (master, category, brand action). Off there is off for everyone.
 * 2. With users_may_change, the user's explicit value applies.
 * 3. Without an explicit user value, a reduced-motion request turns the switch off when the
 *    category follows the system: the user's follow_system if set, else the instance's.
 *    By default no category follows it, so the switches alone decide.
 * 4. Otherwise on.
 * 5. An active test mode (admin, this browser) forces its switches on.
 * A brand action runs only while the brand category is on.
 */
export function effectiveMotion(
  instance: Motion | null | undefined,
  user: MotionOverride | null | undefined,
  prefersReduced: boolean,
  test: MotionTest | null | undefined,
): EffectiveMotion {
  const inst = instance ?? DEFAULT_MOTION;
  const own = inst.users_may_change ? user : null;
  const quiet = (c: MotionCategory) => prefersReduced && followsSystem(inst, own, c);
  const resolve = (c: MotionCategory, admin: boolean, explicit: boolean | null) => (admin ? (explicit ?? !quiet(c)) : false);

  const categories = {} as Record<MotionCategory, boolean>;
  for (const c of CATEGORIES) {
    categories[c] = resolve(c, inst.enabled && inst.categories[c], chain(own?.enabled, own?.categories[c]));
  }
  const brand = {} as Record<BrandAction, boolean>;
  for (const a of BRAND_ACTIONS) {
    const admin = inst.enabled && inst.categories.brand && inst.brand[a];
    brand[a] = categories.brand && resolve('brand', admin, chain(own?.enabled, own?.categories.brand, own?.brand[a]));
  }

  const testing = test?.active === true;
  if (test && testing) {
    for (const c of CATEGORIES) if (test.force.categories[c]) categories[c] = true;
    // Forcing the brand category forces every eye action; forcing one action forces only that one.
    for (const a of BRAND_ACTIONS) {
      if (test.force.categories.brand || test.force.brand[a]) {
        brand[a] = true;
        categories.brand = true;
      }
    }
  }
  return { categories, brand, pace: paceOf(inst.brand_pace), pauseScale: testing && test ? clampScale(test.pauseScale) : 1, testing };
}

/** Sets data-motion-brand, data-motion-recording and data-motion-interface on the root element. */
export function applyMotion(effective: EffectiveMotion, root: HTMLElement = document.documentElement): void {
  for (const c of CATEGORIES) {
    root.setAttribute(`data-motion-${c}`, effective.categories[c] ? 'on' : 'off');
  }
}

export const FAVICON = '/brand/helm-globe/favicon-helm-globe.svg';
export const staticIcon = (href: string) => href.replace(/(-static)?\.svg$/, '-static.svg');

/** Points the tab icon at the animated file while brand motion is on, at the static copy otherwise. */
export function applyFavicon(brandOn: boolean, doc: Document = document): void {
  const link = doc.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!link) return;
  const href = brandOn ? FAVICON : staticIcon(FAVICON);
  if (link.getAttribute('href') !== href) link.setAttribute('href', href);
}

// -- test mode storage ------------------------------------------------------------------------

export const TEST_KEY = 'picket.motion.test';
const listeners = new Set<() => void>();
let snapshot: { raw: string | null; value: MotionTest } | null = null;

function parseTest(raw: string | null): MotionTest {
  try {
    const v = JSON.parse(raw ?? 'null') as Partial<MotionTest> | null;
    if (!v || typeof v !== 'object') return DEFAULT_TEST;
    const flag = <K extends string>(keys: readonly K[], from: unknown) =>
      Object.fromEntries(keys.map((k) => [k, (from as Record<string, unknown> | undefined)?.[k] === true])) as Record<K, boolean>;
    return {
      active: v.active === true,
      force: { categories: flag(CATEGORIES, v.force?.categories), brand: flag(BRAND_ACTIONS, v.force?.brand) },
      pauseScale: clampScale(typeof v.pauseScale === 'number' ? v.pauseScale : 1),
    };
  } catch {
    return DEFAULT_TEST;
  }
}

function readRaw(): string | null {
  try {
    return localStorage.getItem(TEST_KEY);
  } catch {
    return null;
  }
}

/** Stable object per stored value, as useSyncExternalStore requires. */
export function readMotionTest(): MotionTest {
  const raw = readRaw();
  if (snapshot && snapshot.raw === raw) return snapshot.value;
  snapshot = { raw, value: raw === null ? DEFAULT_TEST : parseTest(raw) };
  return snapshot.value;
}

export function writeMotionTest(test: MotionTest): void {
  try {
    localStorage.setItem(TEST_KEY, JSON.stringify({ ...test, pauseScale: clampScale(test.pauseScale) }));
  } catch {
    // Storage blocked: test mode needs it, so it stays off.
  }
  listeners.forEach((l) => l());
}

/** Called on sign-out: test mode never outlives the admin's session. */
export function clearMotionTest(): void {
  try {
    localStorage.removeItem(TEST_KEY);
  } catch {
    /* nothing stored */
  }
  listeners.forEach((l) => l());
}

export function subscribeMotionTest(l: () => void): () => void {
  listeners.add(l);
  window.addEventListener('storage', l);
  return () => {
    listeners.delete(l);
    window.removeEventListener('storage', l);
  };
}
