import { createContext, useCallback, useContext, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { getAppearance, getMySettings, putAppearance, putMySettings } from './api/client.ts';
import type { Appearance, AppearanceWrite, CaptureDefaults, Motion, MotionOverride, UserSettings } from './api/types.ts';
import { useAuth } from './auth.tsx';
import { setAccountLanguage, type Locale } from './i18n/index.ts';
import { DEFAULT_PART_SECONDS, DEFAULT_SECONDS, setCaptureDefault } from './lib/capture.ts';
import { setInstanceTimeZone } from './lib/time.ts';
import {
  DEFAULT_MOTION,
  DEFAULT_TEST,
  applyFavicon,
  applyMotion,
  effectiveMotion,
  readMotionTest,
  subscribeMotionTest,
  writeMotionTest,
  type EffectiveMotion,
  type MotionTest,
} from './lib/motion.ts';

interface MotionApi {
  /** The instance switches; the defaults until the hub answered. */
  instance: Motion;
  /** The signed-in user's overrides; null follows the instance. */
  user: MotionOverride | null;
  effective: EffectiveMotion;
  /** The admin test mode of this browser (inactive for anyone else). */
  test: MotionTest;
  /** This browser matches prefers-reduced-motion: reduce. */
  systemReduced: boolean;
  isAdmin: boolean;
  saveInstance: (motion: Motion) => Promise<void>;
  /** The instance time zone as the hub stores it; null until the hub answered. */
  instanceTimeZone: string | null;
  /** The instance capture defaults; the project defaults until the hub answered. */
  captureDefaults: CaptureDefaults;
  saveInstanceTime: (timeZone: string, capture: CaptureDefaults) => Promise<void>;
  saveUser: (motion: MotionOverride | null) => Promise<void>;
  setTest: (test: MotionTest) => void;
  /** The instance default language; null follows the browser. Null until the hub answered. */
  instanceLanguage: Locale | null;
  /** The signed-in user's language; null follows the instance. */
  userLanguage: Locale | null;
  saveInstanceLanguage: (language: Locale | null) => Promise<void>;
  saveUserLanguage: (language: Locale | null) => Promise<void>;
}

const REDUCED = '(prefers-reduced-motion: reduce)';

function usePrefersReduced(): boolean {
  return useSyncExternalStore(
    (l) => {
      const m = window.matchMedia?.(REDUCED);
      m?.addEventListener?.('change', l);
      return () => m?.removeEventListener?.('change', l);
    },
    () => window.matchMedia?.(REDUCED).matches === true,
    () => false,
  );
}

const FALLBACK: MotionApi = {
  instance: DEFAULT_MOTION,
  user: null,
  effective: effectiveMotion(DEFAULT_MOTION, null, false, null),
  test: DEFAULT_TEST,
  systemReduced: false,
  isAdmin: false,
  saveInstance: async () => {},
  instanceTimeZone: null,
  captureDefaults: { default_part_seconds: DEFAULT_PART_SECONDS, default_duration_seconds: DEFAULT_SECONDS },
  saveInstanceTime: async () => {},
  saveUser: async () => {},
  setTest: () => {},
  instanceLanguage: null,
  userLanguage: null,
  saveInstanceLanguage: async () => {},
  saveUserLanguage: async () => {},
};

const Ctx = createContext<MotionApi>(FALLBACK);

/**
 * The stored document as a write: the hub computes the contrast metadata again. Fields left out
 * of `change` (motion, time zone, capture defaults) keep their stored values on the hub.
 */
function toWrite(a: Appearance, change: Pick<AppearanceWrite, 'motion' | 'time_zone' | 'capture' | 'default_language'>): AppearanceWrite {
  return {
    default_theme: a.default_theme,
    default_scale: a.default_scale,
    accent: a.accent ? { color: a.accent.color } : null,
    locked: a.locked,
    palettes: a.palettes.map((p) => ({ id: p.id, name: p.name, base: p.base, tokens: p.tokens })),
    ...change,
  };
}

/**
 * Loads the instance and user animation switches once signed in, resolves them with the OS
 * setting and the test mode, and keeps the root data attributes and the tab icon in step.
 */
export function MotionProvider({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const me = state.status === 'ready' ? state.me : null;
  const userId = me?.id ?? null;
  const isAdmin = me?.roles.includes('admin') ?? false;
  const [appearance, setAppearance] = useState<{ id: string; doc: Appearance | null } | null>(null);
  const [settings, setSettings] = useState<{ id: string; doc: UserSettings | null } | null>(null);
  const reduced = usePrefersReduced();
  const stored = useSyncExternalStore(subscribeMotionTest, readMotionTest, () => DEFAULT_TEST);
  const test = isAdmin ? stored : DEFAULT_TEST;

  useEffect(() => {
    if (!userId) return;
    const ctl = new AbortController();
    // Either may fail (an older hub, a network error); the defaults then apply.
    getAppearance(ctl.signal)
      .then((doc) => !ctl.signal.aborted && setAppearance({ id: userId, doc }))
      .catch(() => !ctl.signal.aborted && setAppearance({ id: userId, doc: null }));
    getMySettings(ctl.signal)
      .then((doc) => !ctl.signal.aborted && setSettings({ id: userId, doc }))
      .catch(() => !ctl.signal.aborted && setSettings({ id: userId, doc: null }));
    return () => ctl.abort();
  }, [userId]);

  const appearanceDoc = appearance && appearance.id === userId ? appearance.doc : null;
  const settingsDoc = settings && settings.id === userId ? settings.doc : null;
  const instance = appearanceDoc?.motion ?? DEFAULT_MOTION;
  const instanceTimeZone = appearanceDoc?.time_zone ?? null;
  const captureDefaults = useMemo(
    () => appearanceDoc?.capture ?? FALLBACK.captureDefaults,
    [appearanceDoc],
  );
  const instanceLanguage = appearanceDoc?.default_language ?? null;
  const userLanguage = settingsDoc?.language ?? null;

  // Signed out or before the hub answered, both are null and the page follows this browser's choice.
  useEffect(() => {
    setAccountLanguage({ user: userLanguage, instance: instanceLanguage });
  }, [userLanguage, instanceLanguage]);

  // Times across the app and the capture menu read these; signed out or before the hub answered,
  // the browser zone and the project default apply.
  useEffect(() => {
    setInstanceTimeZone(instanceTimeZone);
    setCaptureDefault(captureDefaults.default_duration_seconds);
  }, [instanceTimeZone, captureDefaults]);
  const user = settingsDoc?.motion ?? null;
  const effective = useMemo(() => effectiveMotion(instance, user, reduced, test), [instance, user, reduced, test]);

  useEffect(() => {
    applyMotion(effective);
    applyFavicon(effective.categories.brand);
  }, [effective]);

  const saveInstance = useCallback(
    async (motion: Motion) => {
      if (!userId) return;
      const current = appearanceDoc ?? (await getAppearance());
      setAppearance({ id: userId, doc: await putAppearance(toWrite(current, { motion })) });
    },
    [userId, appearanceDoc],
  );

  const saveInstanceTime = useCallback(
    async (timeZone: string, capture: CaptureDefaults) => {
      if (!userId) return;
      const current = appearanceDoc ?? (await getAppearance());
      setAppearance({ id: userId, doc: await putAppearance(toWrite(current, { time_zone: timeZone, capture })) });
    },
    [userId, appearanceDoc],
  );

  const saveUser = useCallback(
    async (motion: MotionOverride | null) => {
      if (!userId) return;
      const current = settingsDoc ?? (await getMySettings());
      setSettings({ id: userId, doc: await putMySettings({ ...current, motion }) });
    },
    [userId, settingsDoc],
  );

  const saveInstanceLanguage = useCallback(
    async (language: Locale | null) => {
      if (!userId) return;
      const current = appearanceDoc ?? (await getAppearance());
      setAppearance({ id: userId, doc: await putAppearance(toWrite(current, { default_language: language })) });
    },
    [userId, appearanceDoc],
  );

  const saveUserLanguage = useCallback(
    async (language: Locale | null) => {
      if (!userId) return;
      const current = settingsDoc ?? (await getMySettings());
      setSettings({ id: userId, doc: await putMySettings({ ...current, language }) });
    },
    [userId, settingsDoc],
  );

  const api = useMemo<MotionApi>(
    () => ({
      instance, user, effective, test, systemReduced: reduced, isAdmin, saveInstance, instanceTimeZone, captureDefaults, saveInstanceTime, saveUser,
      setTest: writeMotionTest, instanceLanguage, userLanguage, saveInstanceLanguage, saveUserLanguage,
    }),
    [instance, user, effective, test, reduced, isAdmin, saveInstance, instanceTimeZone, captureDefaults, saveInstanceTime, saveUser,
      instanceLanguage, userLanguage, saveInstanceLanguage, saveUserLanguage],
  );
  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function useMotion(): MotionApi {
  return useContext(Ctx);
}
