/**
 * The theme choice older builds kept in this browser only (`picket.theme`, values `dark` and
 * `light`). The account setting replaced it; the appearance provider moves a legacy value to the
 * account once and then removes the key.
 */
export const LEGACY_KEY = 'picket.theme';

type ThemeRef = string;

const LEGACY_MAP: Record<string, ThemeRef> = { dark: 'graphite', light: 'light' };

/** The theme the legacy key names, or null. Reads only; does not remove the key. */
export function readLegacyTheme(storage: Storage | null = safeStorage()): ThemeRef | null {
  try {
    const raw = storage?.getItem(LEGACY_KEY);
    return raw && Object.hasOwn(LEGACY_MAP, raw) ? (LEGACY_MAP[raw] ?? null) : null;
  } catch {
    return null;
  }
}

export function clearLegacyTheme(storage: Storage | null = safeStorage()): void {
  try {
    storage?.removeItem(LEGACY_KEY);
  } catch {
    /* nothing to remove */
  }
}

function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
