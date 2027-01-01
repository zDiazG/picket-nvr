import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App.tsx';
import { AuthProvider } from '../auth.tsx';
import { setCsrfToken } from '../api/client.ts';
import { ME, json, stubHub } from '../test/hub.ts';
import { BASES, BUILTIN_TOKENS, STATE_COLORS, TOKEN_NAMES, type Base } from './builtins.ts';
import { CACHE_KEY, readCache, writeCache } from './cache.ts';
import { applyAppearance, tokenVar } from './apply.ts';

const root = document.documentElement;
// Vitest does not pass stylesheets through ?raw (they come back empty), so the two sources are
// read from disk, relative to the package root where vitest runs. The module name is built at run
// time because the test types do not load node's types.
type Fs = { readFileSync: (file: string, encoding: 'utf8') => string };
const fs = (await import(/* @vite-ignore */ 'node:' + 'fs')) as Fs;
const CSS = fs.readFileSync('src/styles/index.css', 'utf8');
const BOOT = fs.readFileSync('public/appearance-boot.js', 'utf8');

beforeEach(() => {
  setCsrfToken(null);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  root.removeAttribute('style');
  delete root.dataset.themeBase;
  delete root.dataset.density;
  delete root.dataset.layout;
});

describe('applyAppearance', () => {
  it('writes the token variables, base, scale and color scheme', () => {
    applyAppearance({ base: 'amoled', tokens: BUILTIN_TOKENS.amoled, scale: 110, density: 'compact', layout: 'classic' });
    expect(root.style.getPropertyValue('--tok-bg')).toBe('#000000');
    expect(root.style.getPropertyValue('--tok-accent-text')).toBe(BUILTIN_TOKENS.amoled.accent_text);
    expect(root.dataset.themeBase).toBe('amoled');
    expect(root.style.getPropertyValue('font-size')).toBe('110%');
    expect(root.style.getPropertyValue('color-scheme')).toBe('dark');
    expect(root.dataset.density).toBe('compact');
    expect(root.dataset.layout).toBe('classic');
    expect(tokenVar('accent_text')).toBe('--tok-accent-text');
  });

  it('ignores a token that is not a six-digit hex color', () => {
    applyAppearance({ base: 'graphite', tokens: { ...BUILTIN_TOKENS.graphite, bg: 'red; x:y' }, scale: 100, density: 'comfortable', layout: 'classic' });
    expect(root.style.getPropertyValue('--tok-bg')).toBe('');
  });
});

describe('appearance cache', () => {
  it('round-trips the resolved tokens and ignores a damaged entry', () => {
    writeCache({ base: 'light', tokens: BUILTIN_TOKENS.light, scale: 95, density: 'compact', layout: 'classic' });
    expect(readCache()).toMatchObject({ v: 1, base: 'light', scale: 95, density: 'compact', tokens: BUILTIN_TOKENS.light });
    localStorage.setItem(CACHE_KEY, '{not json');
    expect(readCache()).toBeNull();
  });
});

describe('first-paint script', () => {
  it('applies the cached appearance before the bundle runs', () => {
    writeCache({ base: 'graphite', tokens: { ...BUILTIN_TOKENS.graphite, accent: '#123456' }, scale: 120, density: 'compact', layout: 'classic' });
    new Function(BOOT)();
    expect(root.dataset.themeBase).toBe('graphite');
    expect(root.dataset.density).toBe('compact');
    expect(root.style.getPropertyValue('--tok-accent')).toBe('#123456');
    expect(root.style.getPropertyValue('font-size')).toBe('120%');
  });

  it('sets the cached layout, and leaves the layout unset for an entry written before layouts', () => {
    writeCache({ base: 'graphite', tokens: BUILTIN_TOKENS.graphite, scale: 100, density: 'compact', layout: 'wall' });
    new Function(BOOT)();
    expect(root.dataset.layout).toBe('wall');
    localStorage.setItem(CACHE_KEY, JSON.stringify({ v: 1, base: 'light', tokens: BUILTIN_TOKENS.light, scale: 100 }));
    new Function(BOOT)();
    expect(root.dataset.layout).toBe('wall');
    delete root.dataset.layout;
    new Function(BOOT)();
    expect(root.dataset.layout).toBeUndefined();
  });

  it('treats an entry without density as comfortable and ignores an unknown density', () => {
    localStorage.setItem(CACHE_KEY, JSON.stringify({ v: 1, base: 'light', tokens: BUILTIN_TOKENS.light, scale: 100, density: 'cozy' }));
    new Function(BOOT)();
    expect(root.dataset.density).toBeUndefined();
  });

  it('does nothing without a valid entry', () => {
    localStorage.setItem(CACHE_KEY, JSON.stringify({ v: 2 }));
    new Function(BOOT)();
    expect(root.dataset.themeBase).toBeUndefined();
  });
});

/** Parses the declarations of the CSS rules whose selector contains `marker`, in source order. */
function declarations(marker: string): Record<string, string> {
  const css = CSS.replace(/\/\*[\s\S]*?\*\//g, '');
  const out: Record<string, string> = {};
  for (const block of css.split('}')) {
    const open = block.lastIndexOf('{');
    if (open < 0) continue;
    // Minified CSS may drop the quotes around attribute values: compare without them.
    const selector = block.slice(0, open).replace(/['"]/g, '');
    if (!selector.includes(marker)) continue;
    for (const decl of block.slice(open + 1).split(';')) {
      const m = /^\s*(--[\w-]+)\s*:\s*([^;]+)$/.exec(decl);
      if (m?.[1] && m[2]) out[m[1]] = m[2].trim();
    }
  }
  return out;
}

/** The declarations of the rules whose selector is exactly `selector` (the text after the last `;` before `{`). */
function declarationsOf(selector: string): Record<string, string> {
  const css = CSS.replace(/\/\*[\s\S]*?\*\//g, '');
  const out: Record<string, string> = {};
  for (const block of css.split('}')) {
    const open = block.lastIndexOf('{');
    if (open < 0) continue;
    const exact = block.slice(0, open).replace(/['"]/g, '').split(';').pop()?.trim();
    if (exact !== selector) continue;
    for (const decl of block.slice(open + 1).split(';')) {
      const m = /^\s*(--[\w-]+|[a-z-]+)\s*:\s*([^;]+)$/.exec(decl);
      if (m?.[1] && m[2]) out[m[1]] = m[2].trim();
    }
  }
  return out;
}

describe('index.css density tokens', () => {
  it('keeps the comfortable spacing the shared classes had before density existed', () => {
    const comfortable = declarationsOf(':root');
    expect(comfortable['--control-h']).toBe('2rem');
    expect(comfortable['--radius']).toBe('0.375rem');
    expect(comfortable['--space-3']).toBe('0.75rem');
    expect(comfortable['--btn-px']).toBe('0.7rem');
    expect(comfortable['--field-px']).toBe('0.6rem');
  });

  it('tightens every density token in compact, and sets each one in both densities', () => {
    const comfortable = declarationsOf(':root');
    const compact = declarationsOf(':root[data-density=compact]');
    for (const name of ['--space-1', '--space-2', '--space-3', '--space-4', '--btn-px', '--btn-gap', '--field-px', '--control-h', '--radius']) {
      expect(compact[name], name).toBeDefined();
      expect(compact[name], name).not.toBe(comfortable[name]);
    }
  });

  it('applies the tokens in the shared classes, not per component', () => {
    expect(declarationsOf('.btn')['min-height']).toBe('var(--control-h)');
    expect(declarationsOf('.field')['min-height']).toBe('calc(var(--control-h) + 0.25rem)');
    expect(declarationsOf('.tile-grid')['gap']).toBe('var(--space-3)');
  });
});

describe('index.css built-in tables', () => {
  const markers: Record<Base, string> = {
    graphite: 'data-theme-base=graphite]',
    amoled: 'data-theme-base=amoled]',
    light: 'data-theme-base=light]',
  };
  for (const base of BASES) {
    it(`matches builtins.ts for ${base}`, () => {
      const decl = declarations(markers[base]);
      for (const name of TOKEN_NAMES) {
        expect(decl[tokenVar(name)], `${base} ${name}`).toBe(BUILTIN_TOKENS[base][name]);
      }
      const state = STATE_COLORS[base];
      expect(decl['--rec']).toBe(state.rec);
      expect(decl['--unc']).toBe(state.unc);
      expect(decl['--gap']).toBe(state.gap);
      expect(decl['--cont']).toBe(state.cont);
    });
  }
  it('matches graphite for the OS dark default with no attribute', () => {
    const decl = declarations('not([data-theme-base])');
    for (const name of TOKEN_NAMES) expect(decl[tokenVar(name)]).toBe(BUILTIN_TOKENS.graphite[name]);
  });
});

const SETTINGS = { theme: null, scale: 100, camera_layout: { group_id: null, columns: null }, motion: null };
const PALETTE = {
  id: 'harbour',
  name: 'Harbour',
  base: 'graphite',
  tokens: { ...BUILTIN_TOKENS.graphite, bg: '#101820' },
  contrast: { algorithm: 'wcag-2.x', minimum_ratio: 4.5, checked_utc: '2026-12-12T00:00:00Z', pairs: [] },
};

function appearance(over: Record<string, unknown> = {}) {
  return {
    default_theme: 'graphite',
    default_scale: 100,
    accent: { color: '#9a7620', contrast: [] },
    locked: false,
    palettes: [PALETTE],
    ...over,
  };
}

describe('AppearanceProvider', () => {
  it('applies the instance palette and accent once the hub answers, and fetches each document once', async () => {
    const api = stubHub({
      'GET /me': () => json(200, { ...ME, roles: ['viewer'] }),
      'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
      'GET /settings/appearance': () => json(200, appearance()),
      'GET /me/settings': () => json(200, { ...SETTINGS, theme: 'palette:harbour' }),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    });
    window.location.hash = '#/settings/appearance';
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    await waitFor(() => expect(root.style.getPropertyValue('--tok-bg')).toBe('#101820'));
    expect(root.dataset.themeBase).toBe('graphite');
    expect(root.style.getPropertyValue('--tok-accent')).toBe('#9a7620');
    expect(root.style.getPropertyValue('font-size')).toBe('100%');
    expect(api.find('GET', '/settings/appearance')).toHaveLength(1);
    expect(api.find('GET', '/me/settings')).toHaveLength(1);
    expect(readCache()?.tokens.bg).toBe('#101820');
  });

  it('applies a new instance theme after a save, without a reload', async () => {
    const user = userEvent.setup();
    let doc = appearance({ default_theme: 'graphite' });
    const api = stubHub({
      'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
      'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
      'GET /settings/appearance': () => json(200, doc),
      'PUT /settings/appearance': (req) => {
        doc = appearance({ ...(req.body as object) });
        return json(200, doc);
      },
      'GET /me/settings': () => json(200, SETTINGS),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    });
    window.location.hash = '#/settings/appearance';
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    const select = await screen.findByRole('combobox', { name: /instance theme/i });
    await user.selectOptions(select, 'light');
    expect(api.find('PUT', '/settings/appearance').at(-1)?.body).toMatchObject({ default_theme: 'light' });
    await waitFor(() => expect(root.dataset.themeBase).toBe('light'));
    expect(within(document.body).queryByRole('alert')).toBeNull();
  });
});
