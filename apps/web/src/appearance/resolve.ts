import type { Appearance, UserSettings } from '../api/types.ts';
import { BUILTIN_TOKENS, isBuiltinRef, type Base, type Density, type PageLayout, type TokenSet } from './builtins.ts';

export interface ResolvedAppearance {
  /** The theme in effect: a built-in name or `palette:<id>`. */
  themeRef: string;
  base: Base;
  tokens: TokenSet;
  /** Font size in percent of the browser default (85 to 130). */
  scale: number;
  /** Layout density: comfortable (the default spacing) or compact. */
  density: Density;
  /** The page layout: classic, workspace or wall. */
  layout: PageLayout;
  /** The instance locks the theme, scale, density and layout; user values are ignored. */
  locked: boolean;
}

export const DEFAULT_SCALE = 100;
const SCALE_MIN = 85;
const SCALE_MAX = 130;

/**
 * Picks the theme, base, tokens and scale to show. Pure: the caller supplies the OS setting.
 *
 * Precedence for the theme, scale, density and layout: the user's value, unless the instance is
 * locked; then the instance default; with no instance document (the hub did not answer), the OS choice
 * for the theme, the default for the scale, comfortable for the density and classic for the layout.
 * The wall layout implies compact spacing, but only when the user has no density of their own
 * (a locked instance counts as no user density). A palette takes its tokens from the instance. A palette
 * that is missing there falls back to the OS base. The instance accent replaces the accent token.
 */
export function resolve(instance: Appearance | null, user: UserSettings | null, osDark: boolean): ResolvedAppearance {
  const locked = instance?.locked === true;
  const osBase: Base = osDark ? 'graphite' : 'light';
  const userTheme = locked ? null : (user?.theme ?? null);
  const userScale = locked ? null : (user?.scale ?? null);
  const userDensity = locked ? null : (user?.density ?? null);
  const userLayout = locked ? null : (user?.layout ?? null);

  const themeRef = userTheme ?? instance?.default_theme ?? osBase;
  const scale = clampScale(userScale ?? instance?.default_scale ?? DEFAULT_SCALE);
  const layout: PageLayout = userLayout ?? instance?.default_layout ?? 'classic';
  // Wall implies compact spacing for a user who has not picked a density; a chosen one always wins.
  const density: Density = userDensity ?? (layout === 'wall' ? 'compact' : (instance?.default_density ?? 'comfortable'));

  let base: Base = osBase;
  let tokens: TokenSet = BUILTIN_TOKENS[osBase];
  if (isBuiltinRef(themeRef)) {
    base = themeRef;
    tokens = BUILTIN_TOKENS[themeRef];
  } else if (themeRef.startsWith('palette:')) {
    const id = themeRef.slice('palette:'.length);
    const palette = instance?.palettes.find((p) => p.id === id);
    if (palette) {
      base = palette.base;
      tokens = { ...palette.tokens };
    }
  }

  const accent = instance?.accent?.color;
  if (accent) tokens = { ...tokens, accent };

  return { themeRef, base, tokens, scale, density, layout, locked };
}

function clampScale(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_SCALE;
  return Math.min(SCALE_MAX, Math.max(SCALE_MIN, Math.round(value)));
}
