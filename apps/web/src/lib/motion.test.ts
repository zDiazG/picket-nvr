import { afterEach, describe, expect, it } from 'vitest';
import type { Motion, MotionOverride } from '../api/types.ts';
import {
  DEFAULT_MOTION,
  DEFAULT_TEST,
  EMPTY_OVERRIDE,
  TEST_KEY,
  applyFavicon,
  applyMotion,
  clearMotionTest,
  effectiveMotion,
  paceOf,
  readMotionTest,
  staticIcon,
  writeMotionTest,
  type MotionTest,
} from './motion.ts';

const instance = (change: Partial<Motion> = {}): Motion => ({ ...DEFAULT_MOTION, ...change });
const user = (change: {
  enabled?: boolean | null;
  categories?: Partial<MotionOverride['categories']>;
  brand?: Partial<MotionOverride['brand']>;
  follow_system?: boolean | null;
}): MotionOverride => ({
  enabled: change.enabled ?? null,
  categories: { ...EMPTY_OVERRIDE.categories, ...change.categories },
  brand: { ...EMPTY_OVERRIDE.brand, ...change.brand },
  follow_system: change.follow_system ?? null,
});
const following = (change: Partial<Motion['follow_system'] & object> = {}): Motion =>
  instance({ follow_system: { brand: true, recording: true, interface: true, ...change } });
const test = ({
  categories,
  brand,
  ...change
}: Partial<MotionTest> & { categories?: Partial<MotionTest['force']['categories']>; brand?: Partial<MotionTest['force']['brand']> }): MotionTest => ({
  ...DEFAULT_TEST,
  active: true,
  ...change,
  force: {
    categories: { ...DEFAULT_TEST.force.categories, ...categories },
    brand: { ...DEFAULT_TEST.force.brand, ...brand },
  },
});

afterEach(() => localStorage.clear());

describe('effectiveMotion', () => {
  it('turns everything on by default, also without an instance document', () => {
    for (const inst of [undefined, null, DEFAULT_MOTION]) {
      const e = effectiveMotion(inst, null, false, null);
      expect(e.categories).toEqual({ brand: true, recording: true, interface: true });
      expect(e.brand).toEqual({ glance: true, blink: true, pupil: true });
      expect(e.pauseScale).toBe(1);
      expect(e.testing).toBe(false);
    }
  });

  it('1-2: an instance switch that is off is off for everyone, even against an explicit user on', () => {
    const on = user({ enabled: true, categories: { recording: true }, brand: { blink: true } });
    const master = effectiveMotion(instance({ enabled: false }), on, false, null);
    expect(Object.values(master.categories)).toEqual([false, false, false]);
    expect(Object.values(master.brand)).toEqual([false, false, false]);
    const rec = effectiveMotion(instance({ categories: { brand: true, recording: false, interface: true } }), on, false, null);
    expect(rec.categories).toEqual({ brand: true, recording: false, interface: true });
    const blink = effectiveMotion(instance({ brand: { glance: true, blink: false, pupil: true } }), on, false, null);
    expect(blink.brand).toEqual({ glance: true, blink: false, pupil: true });
    const noBrand = effectiveMotion(instance({ categories: { brand: false, recording: true, interface: true } }), on, false, null);
    expect(noBrand.brand).toEqual({ glance: false, blink: false, pupil: false });
  });

  it('3: with users_may_change the user value applies, from the most general switch down', () => {
    const off = effectiveMotion(DEFAULT_MOTION, user({ categories: { interface: false }, brand: { pupil: false } }), false, null);
    expect(off.categories).toEqual({ brand: true, recording: true, interface: false });
    expect(off.brand).toEqual({ glance: true, blink: true, pupil: false });
    const all = effectiveMotion(DEFAULT_MOTION, user({ enabled: false, categories: { brand: true } }), false, null);
    expect(Object.values(all.categories)).toEqual([false, false, false]);
    const brandOff = effectiveMotion(DEFAULT_MOTION, user({ categories: { brand: false }, brand: { glance: true } }), false, null);
    expect(brandOff.brand.glance).toBe(false);
  });

  it('3: without users_may_change the user value is ignored', () => {
    const e = effectiveMotion(instance({ users_may_change: false }), user({ enabled: false }), false, null);
    expect(Object.values(e.categories)).toEqual([true, true, true]);
    const reduced = effectiveMotion({ ...following(), users_may_change: false }, user({ enabled: true }), true, null);
    expect(Object.values(reduced.categories)).toEqual([false, false, false]); // no explicit value counts
  });

  it('4: by default a reduced-motion request changes nothing', () => {
    const none = effectiveMotion(DEFAULT_MOTION, null, true, null);
    expect(Object.values(none.categories)).toEqual([true, true, true]);
    expect(Object.values(none.brand)).toEqual([true, true, true]);
    const old = effectiveMotion({ ...DEFAULT_MOTION, follow_system: undefined }, null, true, null);
    expect(Object.values(old.categories)).toEqual([true, true, true]); // a hub without the field
    const off = effectiveMotion(DEFAULT_MOTION, user({ categories: { recording: false } }), true, null);
    expect(off.categories).toEqual({ brand: true, recording: false, interface: true });
  });

  it('4: a category that follows the system turns off what the user left unset, not what they turned on', () => {
    const inst = following({ recording: false });
    const none = effectiveMotion(inst, null, true, null);
    expect(none.categories).toEqual({ brand: false, recording: true, interface: false });
    expect(Object.values(none.brand)).toEqual([false, false, false]);
    expect(Object.values(effectiveMotion(inst, null, false, null).categories)).toEqual([true, true, true]);
    const some = effectiveMotion(following(), user({ categories: { recording: true } }), true, null);
    expect(some.categories).toEqual({ brand: false, recording: true, interface: false });
    const master = effectiveMotion(following(), user({ enabled: true, brand: { pupil: false } }), true, null);
    expect(master.categories).toEqual({ brand: true, recording: true, interface: true });
    expect(master.brand).toEqual({ glance: true, blink: true, pupil: false });
  });

  it('4: the user\'s follow_system wins over the instance\'s, only when users may change', () => {
    const yes = effectiveMotion(DEFAULT_MOTION, user({ follow_system: true }), true, null);
    expect(Object.values(yes.categories)).toEqual([false, false, false]);
    const no = effectiveMotion(following(), user({ follow_system: false }), true, null);
    expect(Object.values(no.categories)).toEqual([true, true, true]);
    const locked = effectiveMotion({ ...following(), users_may_change: false }, user({ follow_system: false }), true, null);
    expect(Object.values(locked.categories)).toEqual([false, false, false]);
    const adminOff = effectiveMotion(instance({ categories: { brand: true, recording: false, interface: true } }), user({ categories: { recording: true } }), false, null);
    expect(adminOff.categories.recording).toBe(false);
  });

  it('5: an active test mode forces its switches on and sets the pause scale', () => {
    const off = instance({ enabled: false });
    const e = effectiveMotion(off, null, true, test({ categories: { recording: true }, brand: { blink: true }, pauseScale: 0.1 }));
    expect(e.categories).toEqual({ brand: true, recording: true, interface: false });
    expect(e.brand).toEqual({ glance: false, blink: true, pupil: false });
    expect(e.pauseScale).toBe(0.1);
    expect(e.testing).toBe(true);
    const brand = effectiveMotion(off, null, false, test({ categories: { brand: true } }));
    expect(brand.brand).toEqual({ glance: true, blink: true, pupil: true });
  });

  it('5: an inactive test mode changes nothing and the scale stays in range', () => {
    const idle = effectiveMotion(DEFAULT_MOTION, null, false, { ...test({ categories: { recording: true }, pauseScale: 0.1 }), active: false });
    expect(idle.pauseScale).toBe(1);
    expect(idle.testing).toBe(false);
    expect(effectiveMotion(DEFAULT_MOTION, null, false, test({ pauseScale: 0 })).pauseScale).toBe(0.02);
    expect(effectiveMotion(DEFAULT_MOTION, null, false, test({ pauseScale: 5 })).pauseScale).toBe(1);
  });
});

describe('applying the result', () => {
  it('sets one data attribute per category on the root element', () => {
    const root = document.createElement('html');
    applyMotion(effectiveMotion(DEFAULT_MOTION, user({ categories: { recording: false } }), false, null), root);
    expect(root.getAttribute('data-motion-brand')).toBe('on');
    expect(root.getAttribute('data-motion-recording')).toBe('off');
    expect(root.getAttribute('data-motion-interface')).toBe('on');
  });

  it('points the tab icon at the static copy while brand motion is off', () => {
    const link = document.createElement('link');
    link.rel = 'icon';
    link.href = '/brand/helm-globe/favicon-helm-globe.svg';
    document.head.append(link);
    applyFavicon(false);
    expect(link.getAttribute('href')).toBe('/brand/helm-globe/favicon-helm-globe-static.svg');
    applyFavicon(true);
    expect(link.getAttribute('href')).toBe('/brand/helm-globe/favicon-helm-globe.svg');
    link.remove();
    expect(staticIcon('/a/b-static.svg')).toBe('/a/b-static.svg');
  });
});

describe('test mode storage', () => {
  it('round-trips, repairs damaged entries and clears', () => {
    expect(readMotionTest()).toBe(DEFAULT_TEST);
    const chosen = test({ brand: { glance: true }, pauseScale: 0.05 });
    writeMotionTest(chosen);
    expect(readMotionTest()).toEqual(chosen);
    expect(readMotionTest()).toBe(readMotionTest());
    localStorage.setItem(TEST_KEY, '{"active":"yes","pauseScale":-3,"force":{"brand":{"glance":1}}}');
    expect(readMotionTest()).toEqual({ ...DEFAULT_TEST, pauseScale: 0.02 });
    localStorage.setItem(TEST_KEY, '{broken');
    expect(readMotionTest()).toEqual(DEFAULT_TEST);
    writeMotionTest(chosen);
    clearMotionTest();
    expect(localStorage.getItem(TEST_KEY)).toBeNull();
    expect(readMotionTest()).toBe(DEFAULT_TEST);
  });
});

describe('logo eye pace', () => {
  it('is normal by default, and an unknown or missing stored value reads as normal', () => {
    expect(DEFAULT_MOTION.brand_pace).toBe('normal');
    expect(effectiveMotion(null, null, false, null).pace).toBe('normal');
    expect(effectiveMotion(instance({ brand_pace: undefined }), null, false, null).pace).toBe('normal');
    expect(paceOf('frantic')).toBe('normal');
  });

  it('comes from the instance, whatever the user and the test mode say about the other switches', () => {
    const e = effectiveMotion(
      instance({ brand_pace: 'calm' }),
      user({ enabled: true, brand: { blink: true } }),
      false,
      test({ categories: { brand: true }, pauseScale: 0.1 }),
    );
    expect(e.pace).toBe('calm');
    expect(e.pauseScale).toBeCloseTo(0.1);
    expect(effectiveMotion(instance({ brand_pace: 'lively' }), null, true, null).pace).toBe('lively');
  });
});
