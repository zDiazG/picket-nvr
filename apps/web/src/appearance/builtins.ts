import type { components } from '../api/schema.d.ts';

/**
 * Built-in appearance: the token tables of the three themes the hub knows (graphite, amoled,
 * light) and the state colors that stay fixed per base. The hub validates palettes against the
 * page and card colors of these bases (apps/hub/src/picket_hub/preferences.py), so the values
 * here must match its THEME_BACKGROUNDS. index.css repeats them for first paint; a test keeps
 * both in step.
 */

export const TOKEN_NAMES = ['bg', 'surface', 'raised', 'border', 'text', 'muted', 'accent', 'accent_text', 'danger', 'ok'] as const;
export type TokenName = (typeof TOKEN_NAMES)[number];

/** The layout density the hub stores: comfortable (the default spacing) or compact. */
export type Density = components['schemas']['Density'];
/** The page layout the hub stores: classic (today's stacked pages), workspace or wall. */
export type PageLayout = components['schemas']['Layout'];
export const LAYOUTS: readonly PageLayout[] = ['classic', 'workspace', 'wall'];
export type TokenSet = Record<TokenName, string>;

export type Base = 'graphite' | 'amoled' | 'light';
export const BASES: readonly Base[] = ['graphite', 'amoled', 'light'];

const GRAPHITE: TokenSet = {
  bg: '#0d1117',
  surface: '#161b22',
  raised: '#1f2430',
  border: '#2b3240',
  text: '#e6e9ef',
  muted: '#98a2b3',
  accent: '#4da3ff',
  accent_text: '#06101f',
  danger: '#ff6b66',
  ok: '#34c06e',
};

export const BUILTIN_TOKENS: Record<Base, TokenSet> = {
  graphite: GRAPHITE,
  amoled: { ...GRAPHITE, bg: '#000000', surface: '#0b0d10' },
  light: {
    bg: '#f3f5f8',
    surface: '#ffffff',
    raised: '#e9edf3',
    border: '#cfd6e0',
    text: '#151a22',
    muted: '#566274',
    accent: '#0b63d1',
    accent_text: '#ffffff',
    danger: '#c0302d',
    ok: '#17784a',
  },
};

/** Recording, uncertain and gap colors. Semantic, so they are not part of a palette. */
export interface StateColors {
  rec: string;
  unc: string;
  gap: string;
  /** Continuous (24/7) recording. */
  cont: string;
}

export const STATE_COLORS: Record<Base, StateColors> = {
  graphite: { rec: '#34c06e', unc: '#e0a526', gap: '#7d333b', cont: '#14b8a6' },
  amoled: { rec: '#34c06e', unc: '#e0a526', gap: '#7d333b', cont: '#14b8a6' },
  light: { rec: '#13703a', unc: '#8a5d00', gap: '#e2a3a3', cont: '#0f766e' },
};

export const isBuiltinRef = (ref: string): ref is Base => (BASES as readonly string[]).includes(ref);
