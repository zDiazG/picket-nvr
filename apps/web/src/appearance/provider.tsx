import { createContext, useCallback, useContext, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { getAppearance, getMySettings, putAppearance, putMySettings } from '../api/client.ts';
import type { Appearance, AppearanceWrite, UserSettings } from '../api/types.ts';
import { useAuth } from '../auth.tsx';
import { readLegacyTheme, clearLegacyTheme } from '../lib/theme.ts';
import { applyAppearance } from './apply.ts';
import { writeCache } from './cache.ts';
import { resolve, type ResolvedAppearance } from './resolve.ts';

export interface AppearanceApi {
  resolved: ResolvedAppearance;
  /** The instance document; null until the hub answered (or when it failed). */
  appearance: Appearance | null;
  /** The signed-in user's settings; null until the hub answered. */
  settings: UserSettings | null;
  isAdmin: boolean;
  /** Sets the user's theme (a ThemeRef) or clears it to follow the instance. */
  saveUserTheme: (theme: string | null) => Promise<void>;
  /** Writes the instance document. Fields left out of `change` keep their stored values. */
  saveInstance: (change: Partial<AppearanceWrite>) => Promise<void>;
  /** Writes the user's settings. Fields left out of `change` keep their stored values. */
  saveUserSettings: (change: Partial<UserSettings>) => Promise<void>;
  /** Stores a settings document the hub has already written (its answer to an upload or a removal). */
  storeUserSettings: (doc: UserSettings) => void;
}

const DARK_QUERY = '(prefers-color-scheme: dark)';

function usePrefersDark(): boolean {
  return useSyncExternalStore(
    (listen) => {
      const m = window.matchMedia?.(DARK_QUERY);
      m?.addEventListener?.('change', listen);
      return () => m?.removeEventListener?.('change', listen);
    },
    () => window.matchMedia?.(DARK_QUERY).matches === true,
    () => false,
  );
}

const DEFAULT_RESOLVED = resolve(null, null, false);

const FALLBACK: AppearanceApi = {
  resolved: DEFAULT_RESOLVED,
  appearance: null,
  settings: null,
  isAdmin: false,
  saveUserTheme: async () => {},
  saveInstance: async () => {},
  saveUserSettings: async () => {},
  storeUserSettings: () => {},
};

const Ctx = createContext<AppearanceApi>(FALLBACK);

/** The stored instance document as a write: the hub computes the contrast metadata again. */
function toWrite(a: Appearance, change: Partial<AppearanceWrite>): AppearanceWrite {
  return {
    default_theme: a.default_theme,
    default_scale: a.default_scale,
    accent: a.accent ? { color: a.accent.color } : null,
    locked: a.locked,
    palettes: a.palettes.map((p) => ({ id: p.id, name: p.name, base: p.base, tokens: p.tokens })),
    default_density: a.default_density,
    default_layout: a.default_layout,
    ...change,
  };
}

/**
 * A theme kept in this browser by an older build moves to the account once, when the user has
 * no theme of their own and the instance does not lock it. The legacy key is removed only after
 * the move, or when it no longer applies; a failed save keeps it for the next load.
 */
async function migrateLegacyTheme(appearance: Appearance, settings: UserSettings): Promise<UserSettings> {
  const legacy = readLegacyTheme();
  if (!legacy) return settings;
  if (settings.theme != null || appearance.locked) {
    clearLegacyTheme();
    return settings;
  }
  try {
    const moved = await putMySettings({ ...settings, theme: legacy });
    clearLegacyTheme();
    return moved;
  } catch {
    return settings;
  }
}

/**
 * Loads the instance appearance and the user's settings once per signed-in user (one request
 * each), resolves them with the OS setting, and applies the result to the root element. Also
 * caches the resolved tokens for the next first paint and migrates the theme that older builds
 * kept in this browser only.
 */
export function AppearanceProvider({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const me = state.status === 'ready' ? state.me : null;
  const userId = me?.id ?? null;
  const isAdmin = me?.roles.includes('admin') ?? false;
  const [loaded, setLoaded] = useState<{ id: string; appearance: Appearance | null; settings: UserSettings | null } | null>(null);
  const dark = usePrefersDark();

  useEffect(() => {
    if (!userId) return;
    const ctl = new AbortController();
    // Either may fail (an older hub, a network error); the defaults then apply to that part.
    const appearance = getAppearance(ctl.signal).catch(() => null);
    const settings = getMySettings(ctl.signal).catch(() => null);
    void Promise.all([appearance, settings]).then(async ([a, s]) => {
      const next = a && s ? await migrateLegacyTheme(a, s) : s;
      if (!ctl.signal.aborted) setLoaded({ id: userId, appearance: a, settings: next });
    });
    return () => ctl.abort();
  }, [userId]);

  const current = loaded && loaded.id === userId ? loaded : null;
  const appearance = current?.appearance ?? null;
  const settings = current?.settings ?? null;

  const resolved = useMemo(() => resolve(appearance, settings, dark), [appearance, settings, dark]);

  useEffect(() => {
    applyAppearance(resolved);
  }, [resolved]);

  // Only a fetched instance document is worth caching; a failed fetch keeps the previous entry.
  useEffect(() => {
    if (appearance) writeCache(resolved);
  }, [appearance, resolved]);

  const saveUserSettings = useCallback(
    async (change: Partial<UserSettings>) => {
      if (!userId) return;
      const base = settings ?? (await getMySettings());
      setLoaded({ id: userId, appearance, settings: await putMySettings({ ...base, ...change }) });
    },
    [userId, appearance, settings],
  );

  const saveUserTheme = useCallback((theme: string | null) => saveUserSettings({ theme }), [saveUserSettings]);

  const storeUserSettings = useCallback(
    (doc: UserSettings) => {
      if (userId) setLoaded({ id: userId, appearance, settings: doc });
    },
    [userId, appearance],
  );

  const saveInstance = useCallback(
    async (change: Partial<AppearanceWrite>) => {
      if (!userId) return;
      const base = appearance ?? (await getAppearance());
      setLoaded({ id: userId, appearance: await putAppearance(toWrite(base, change)), settings });
    },
    [userId, appearance, settings],
  );

  const api = useMemo<AppearanceApi>(
    () => ({ resolved, appearance, settings, isAdmin, saveUserTheme, saveInstance, saveUserSettings, storeUserSettings }),
    [resolved, appearance, settings, isAdmin, saveUserTheme, saveInstance, saveUserSettings, storeUserSettings],
  );
  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function useAppearance(): AppearanceApi {
  return useContext(Ctx);
}
