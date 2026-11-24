import { useCallback, useSyncExternalStore } from 'react';

/**
 * How the side menu is shown. `expanded` is the default (labelled sidebar from 1024 px,
 * icon rail from 768 px, bottom bar on phones); `rail` keeps only icons at every width
 * from 768 px; `hidden` removes the menu until the user brings it back.
 */
export type SidebarMode = 'expanded' | 'rail' | 'hidden';

export interface SidebarPref {
  mode: SidebarMode;
  /** The form a collapse takes on wide screens. Narrower screens always hide the menu. */
  collapsedAs: 'rail' | 'hidden';
}

export const DEFAULT_SIDEBAR: SidebarPref = { mode: 'expanded', collapsedAs: 'rail' };

// The hub's per-user settings (PUT /me/settings) carry a theme, a scale, the camera layout
// and animation switches and nothing else, and the contract refuses unknown fields. Until it has a place
// for this, the choice lives in this browser, one entry per user.
const key = (userId: string) => `picket.sidebar.${userId}`;

function parse(raw: string | null): SidebarPref {
  try {
    const v = JSON.parse(raw ?? 'null') as Partial<SidebarPref> | null;
    const mode = v?.mode === 'rail' || v?.mode === 'hidden' ? v.mode : 'expanded';
    return { mode, collapsedAs: v?.collapsedAs === 'hidden' ? 'hidden' : 'rail' };
  } catch {
    return DEFAULT_SIDEBAR;
  }
}

const listeners = new Set<() => void>();
/** Used when storage is blocked: the choice then lasts for this page only. */
const memory = new Map<string, string>();
const snapshots = new Map<string, { raw: string | null; value: SidebarPref }>();

function readRaw(userId: string): string | null {
  const kept = memory.get(userId);
  if (kept !== undefined) return kept;
  try {
    return localStorage.getItem(key(userId));
  } catch {
    return null;
  }
}

/** Stable object per stored value, as useSyncExternalStore requires. */
export function readSidebar(userId: string): SidebarPref {
  const raw = readRaw(userId);
  const cached = snapshots.get(userId);
  if (cached && cached.raw === raw) return cached.value;
  const value = raw === null ? DEFAULT_SIDEBAR : parse(raw);
  snapshots.set(userId, { raw, value });
  return value;
}

export function writeSidebar(userId: string, pref: SidebarPref): void {
  const raw = JSON.stringify(pref);
  try {
    localStorage.setItem(key(userId), raw);
    memory.delete(userId);
  } catch {
    // Private mode: kept in memory for this page.
    memory.set(userId, raw);
  }
  listeners.forEach((l) => l());
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  window.addEventListener('storage', l);
  return () => {
    listeners.delete(l);
    window.removeEventListener('storage', l);
  };
}

export function useSidebar(userId: string | null): {
  pref: SidebarPref;
  setMode: (m: SidebarMode) => void;
  /** Collapse an open menu in its chosen form, or bring a collapsed one back. */
  toggle: (wide: boolean) => void;
} {
  const id = userId ?? '';
  const pref = useSyncExternalStore(subscribe, () => readSidebar(id), () => DEFAULT_SIDEBAR);
  const setMode = useCallback(
    (mode: SidebarMode) => {
      if (!id) return;
      const cur = readSidebar(id);
      writeSidebar(id, { mode, collapsedAs: mode === 'rail' || mode === 'hidden' ? mode : cur.collapsedAs });
    },
    [id],
  );
  const toggle = useCallback(
    (wide: boolean) => {
      if (!id) return;
      const cur = readSidebar(id);
      if (effectiveMode(cur.mode, wide) === 'expanded') {
        // Below 1024 px the rail is what the menu already is, so collapsing hides it.
        writeSidebar(id, { mode: wide ? cur.collapsedAs : 'hidden', collapsedAs: cur.collapsedAs });
      } else {
        writeSidebar(id, { ...cur, mode: 'expanded' });
      }
    },
    [id],
  );
  return { pref, setMode, toggle };
}

/** The mode in force at this width. Below 1024 px a `rail` choice shows as the expanded menu, which already is a rail. */
export function effectiveMode(mode: SidebarMode, wide: boolean): SidebarMode {
  return mode === 'rail' && !wide ? 'expanded' : mode;
}

const WIDE = '(min-width: 1024px)';

/** True from 1024 px, where the labelled sidebar fits. Without matchMedia (tests) the screen counts as wide. */
export function useWide(): boolean {
  return useSyncExternalStore(
    (l) => {
      const m = window.matchMedia?.(WIDE);
      m?.addEventListener('change', l);
      return () => m?.removeEventListener('change', l);
    },
    () => window.matchMedia?.(WIDE).matches ?? true,
    () => true,
  );
}
