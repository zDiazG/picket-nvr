import type { Base, TokenSet } from './builtins.ts';
import type { ResolvedAppearance } from './resolve.ts';

/**
 * The last resolved appearance, kept so the first paint after a reload already has the right
 * colors. The hub stays the source of truth: every fetch overwrites this entry. Only tokens,
 * base and scale are stored; nothing that identifies the user.
 */
export const CACHE_KEY = 'picket.appearance.v1';

export interface CachedAppearance {
  v: 1;
  base: Base;
  tokens: TokenSet;
  scale: number;
}

export function readCache(storage: Storage | null = safeStorage()): CachedAppearance | null {
  try {
    const raw = storage?.getItem(CACHE_KEY);
    if (!raw) return null;
    const c = JSON.parse(raw) as CachedAppearance;
    return c && c.v === 1 && c.tokens ? c : null;
  } catch {
    return null;
  }
}

export function writeCache(r: Pick<ResolvedAppearance, 'base' | 'tokens' | 'scale'>, storage: Storage | null = safeStorage()): void {
  try {
    const entry: CachedAppearance = { v: 1, base: r.base, tokens: r.tokens, scale: r.scale };
    storage?.setItem(CACHE_KEY, JSON.stringify(entry));
  } catch {
    /* private mode or full storage: the page still works, without the first-paint cache */
  }
}

function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
