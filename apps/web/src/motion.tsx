import { createContext, useCallback, useContext, useEffect, useMemo, useSyncExternalStore, type ReactNode } from 'react';
import type { CaptureDefaults, Motion, MotionOverride } from './api/types.ts';
import { useAppearance } from './appearance/provider.tsx';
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
 * Reads the instance and user animation switches from the appearance provider, resolves them
 * with the OS setting and the test mode, and keeps the root data attributes and the tab icon in step.
 */
export function MotionProvider({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const me = state.status === 'ready' ? state.me : null;
  const isAdmin = me?.roles.includes('admin') ?? false;
  const { appearance: appearanceDoc, settings: settingsDoc, saveInstance: putInstance, saveUserSettings } = useAppearance();
  const reduced = usePrefersReduced();
  const stored = useSyncExternalStore(subscribeMotionTest, readMotionTest, () => DEFAULT_TEST);
  const test = isAdmin ? stored : DEFAULT_TEST;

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

  const saveInstance = useCallback((motion: Motion) => putInstance({ motion }), [putInstance]);
  const saveInstanceTime = useCallback(
    (timeZone: string, capture: CaptureDefaults) => putInstance({ time_zone: timeZone, capture }),
    [putInstance],
  );
  const saveUser = useCallback((motion: MotionOverride | null) => saveUserSettings({ motion }), [saveUserSettings]);
  const saveInstanceLanguage = useCallback((language: Locale | null) => putInstance({ default_language: language }), [putInstance]);
  const saveUserLanguage = useCallback((language: Locale | null) => saveUserSettings({ language }), [saveUserSettings]);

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
