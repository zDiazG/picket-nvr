import { describe, expect, it } from 'vitest';
import type { Appearance, UserSettings } from '../api/types.ts';
import { BUILTIN_TOKENS } from './builtins.ts';
import { resolve } from './resolve.ts';

const HARBOUR_TOKENS = {
  bg: '#101820', surface: '#18222c', raised: '#22303c', border: '#33424f', text: '#eef2f5', muted: '#9aa8b5',
  accent: '#e0b040', accent_text: '#1a1200', danger: '#ff7a70', ok: '#5ad08a',
};

function instance(over: Partial<Appearance> = {}): Appearance {
  return {
    default_theme: 'graphite',
    default_scale: 100,
    accent: null,
    locked: false,
    palettes: [
      {
        id: 'harbour',
        name: 'Harbour',
        base: 'light',
        tokens: HARBOUR_TOKENS,
        contrast: { algorithm: 'wcag-2.x', minimum_ratio: 4.5, checked_utc: '2026-12-12T00:00:00Z', pairs: [] },
      },
    ],
    ...over,
  };
}

function user(over: Partial<UserSettings> = {}): UserSettings {
  return { theme: null, scale: null, camera_layout: { group_id: null, columns: null }, ...over };
}

describe('resolve precedence', () => {
  it('follows the OS when the hub did not answer and the user has no theme', () => {
    expect(resolve(null, null, true)).toMatchObject({ themeRef: 'graphite', base: 'graphite', scale: 100, locked: false });
    expect(resolve(null, null, false)).toMatchObject({ themeRef: 'light', base: 'light', scale: 100 });
    expect(resolve(null, null, true).tokens).toEqual(BUILTIN_TOKENS.graphite);
  });

  it('uses the user theme over the instance default', () => {
    const r = resolve(instance(), user({ theme: 'amoled' }), true);
    expect(r).toMatchObject({ themeRef: 'amoled', base: 'amoled', locked: false });
    expect(r.tokens.bg).toBe('#000000');
    expect(r.tokens.surface).toBe('#0b0d10');
  });

  it('uses the instance default when the user has no theme', () => {
    expect(resolve(instance({ default_theme: 'light' }), user(), true)).toMatchObject({ themeRef: 'light', base: 'light' });
  });

  it('takes the user scale over the instance scale, and clamps it to 85 to 130', () => {
    expect(resolve(instance({ default_scale: 90 }), user({ scale: 115 }), false).scale).toBe(115);
    expect(resolve(instance(), user({ scale: 200 }), false).scale).toBe(130);
    expect(resolve(instance(), user({ scale: 40 }), false).scale).toBe(85);
  });

  it('lets the user theme apply when no instance document exists', () => {
    expect(resolve(null, user({ theme: 'light' }), true)).toMatchObject({ themeRef: 'light', base: 'light' });
  });
});

describe('lock', () => {
  it('ignores the user theme and scale when the instance is locked', () => {
    const r = resolve(instance({ locked: true, default_theme: 'graphite', default_scale: 95 }), user({ theme: 'amoled', scale: 120 }), false);
    expect(r).toMatchObject({ themeRef: 'graphite', base: 'graphite', scale: 95, locked: true });
    expect(r.tokens).toEqual(BUILTIN_TOKENS.graphite);
  });
});

describe('palettes', () => {
  it('takes the tokens and base of a palette from the instance', () => {
    const r = resolve(instance(), user({ theme: 'palette:harbour' }), true);
    expect(r).toMatchObject({ themeRef: 'palette:harbour', base: 'light' });
    expect(r.tokens).toEqual(HARBOUR_TOKENS);
  });

  it('falls back to the OS base when the palette is missing', () => {
    expect(resolve(instance(), user({ theme: 'palette:gone' }), true)).toMatchObject({ themeRef: 'palette:gone', base: 'graphite' });
    expect(resolve(instance(), user({ theme: 'palette:gone' }), false)).toMatchObject({ base: 'light' });
    expect(resolve(instance(), user({ theme: 'palette:gone' }), false).tokens).toEqual(BUILTIN_TOKENS.light);
  });

  it('uses a palette set as the instance default', () => {
    expect(resolve(instance({ default_theme: 'palette:harbour' }), null, true).tokens.bg).toBe('#101820');
  });
});

describe('accent', () => {
  it('replaces only the accent token when the instance sets one', () => {
    const accent = { color: '#9a7620', contrast: [{ theme: 'graphite' as const, background: 'bg' as const, ratio: 4.1 }] };
    const r = resolve(instance({ accent }), user({ theme: 'amoled' }), true);
    expect(r.tokens.accent).toBe('#9a7620');
    expect(r.tokens.bg).toBe(BUILTIN_TOKENS.amoled.bg);
    expect(r.tokens.accent_text).toBe(BUILTIN_TOKENS.amoled.accent_text);
  });

  it('keeps the built-in accent when none is set', () => {
    expect(resolve(instance(), null, true).tokens.accent).toBe(BUILTIN_TOKENS.graphite.accent);
  });
});

describe('density', () => {
  it('is comfortable when nothing says otherwise, including with no instance document', () => {
    expect(resolve(null, null, true).density).toBe('comfortable');
    expect(resolve(instance(), null, false).density).toBe('comfortable');
  });

  it('takes the instance default unless the user chose one', () => {
    expect(resolve(instance({ default_density: 'compact' }), null, true).density).toBe('compact');
    expect(resolve(instance({ default_density: 'compact' }), user({ density: 'comfortable' }), true).density).toBe('comfortable');
    expect(resolve(instance({ default_density: 'comfortable' }), user({ density: 'compact' }), true).density).toBe('compact');
  });

  it('ignores the user density when the instance is locked, and keeps the instance default', () => {
    const locked = instance({ locked: true, default_density: 'comfortable' });
    expect(resolve(locked, user({ density: 'compact' }), true).density).toBe('comfortable');
    expect(resolve(instance({ locked: true, default_density: 'compact' }), user({ density: 'comfortable' }), true).density).toBe('compact');
  });

  it('reads a document stored before density existed as comfortable', () => {
    const { default_density: _ignored, ...legacy } = instance() as Appearance & { default_density?: unknown };
    void _ignored;
    expect(resolve(legacy as Appearance, user({ density: null }), true).density).toBe('comfortable');
  });
});

describe('layout', () => {
  it('is classic when nothing says otherwise, including with no instance document', () => {
    expect(resolve(null, null, true).layout).toBe('classic');
    expect(resolve(instance(), null, false).layout).toBe('classic');
  });

  it('takes the instance default unless the user chose one', () => {
    expect(resolve(instance({ default_layout: 'workspace' }), null, true).layout).toBe('workspace');
    expect(resolve(instance({ default_layout: 'workspace' }), user({ layout: 'classic' }), true).layout).toBe('classic');
    expect(resolve(instance({ default_layout: 'classic' }), user({ layout: 'wall' }), true).layout).toBe('wall');
  });

  it('ignores the user layout when the instance is locked, and keeps the instance default', () => {
    expect(resolve(instance({ locked: true, default_layout: 'classic' }), user({ layout: 'wall' }), true).layout).toBe('classic');
    expect(resolve(instance({ locked: true, default_layout: 'workspace' }), user({ layout: 'classic' }), true).layout).toBe('workspace');
  });

  it('reads a document stored before layouts existed as classic', () => {
    const { default_layout: _ignored, ...legacy } = instance({ default_layout: 'wall' }) as Appearance & { default_layout?: unknown };
    void _ignored;
    expect(resolve(legacy as Appearance, user({ layout: null }), true).layout).toBe('classic');
  });

  it('leaves the density alone for the other layouts', () => {
    expect(resolve(instance(), user({ layout: 'workspace' }), true).density).toBe('comfortable');
    expect(resolve(instance({ default_density: 'compact' }), user({ layout: 'classic' }), true).density).toBe('compact');
  });
});

describe('wall implies compact', () => {
  it('is compact for a user with no density of their own, whatever the instance default', () => {
    expect(resolve(instance(), user({ layout: 'wall' }), true).density).toBe('compact');
    expect(resolve(instance({ default_density: 'comfortable' }), user({ layout: 'wall', density: null }), true).density).toBe('compact');
    expect(resolve(instance({ default_layout: 'wall' }), user({ density: null }), true).density).toBe('compact');
  });

  it('keeps a density the user chose, in either direction', () => {
    expect(resolve(instance(), user({ layout: 'wall', density: 'comfortable' }), true).density).toBe('comfortable');
    expect(resolve(instance(), user({ layout: 'wall', density: 'compact' }), true).density).toBe('compact');
  });

  it('applies to a locked instance, where a user density is ignored and the layout is the instance default', () => {
    const locked = instance({ locked: true, default_layout: 'wall', default_density: 'comfortable' });
    expect(resolve(locked, user({ density: 'comfortable' }), true).density).toBe('compact');
    expect(resolve(instance({ locked: true, default_layout: 'classic', default_density: 'comfortable' }), user({ layout: 'wall' }), true).density).toBe('comfortable');
  });

  it('does not apply to the classic and workspace layouts', () => {
    expect(resolve(instance({ default_layout: 'classic' }), user({ layout: 'workspace' }), true).density).toBe('comfortable');
  });
});

