import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App.tsx';
import { AuthProvider } from '../auth.tsx';
import { setCsrfToken } from '../api/client.ts';
import { BUILTIN_TOKENS } from '../appearance/builtins.ts';
import { ME, json, stubHub, type Handler } from '../test/hub.ts';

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
    accent: null,
    locked: false,
    palettes: [],
    default_density: 'comfortable',
    motion: null,
    time_zone: 'UTC',
    capture: { default_part_seconds: 900, default_duration_seconds: 1800 },
    default_language: null,
    ...over,
  };
}

const SETTINGS = { theme: null, scale: null, density: null, camera_layout: { group_id: null, columns: null }, motion: null };

function hub(roles: string[], routes: Record<string, Handler>, doc = appearance()) {
  let current = doc;
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, current),
    'PUT /settings/appearance': ({ body }) => {
      current = appearance({ ...(body as object) });
      return json(200, current);
    },
    'GET /me/settings': () => json(200, SETTINGS),
    'PUT /me/settings': ({ body }) => json(200, { ...SETTINGS, ...(body as object) }),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    ...routes,
  });
}

function mount() {
  window.location.hash = '#/settings/appearance';
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

beforeEach(() => {
  setCsrfToken(null);
  window.location.hash = '';
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.removeAttribute('style');
  delete document.documentElement.dataset.density;
});

describe('user density', () => {
  it('saves the chosen density to the account and leaves the other settings as stored', async () => {
    const user = userEvent.setup();
    const api = hub(['viewer'], { 'GET /me/settings': () => json(200, { ...SETTINGS, scale: 110 }) });
    mount();
    await user.click(await screen.findByRole('radio', { name: 'Compact' }));
    await waitFor(() => expect(api.find('PUT', '/me/settings')).toHaveLength(1));
    expect(api.find('PUT', '/me/settings')[0]?.body).toMatchObject({ density: 'compact', scale: 110 });
    await waitFor(() => expect(document.documentElement.dataset.density).toBe('compact'));
  });

  it('is disabled while the instance is locked, and the lock message says density is covered', async () => {
    hub(['viewer'], {}, appearance({ locked: true, default_density: 'compact' }));
    mount();
    const compact = await screen.findByRole('radio', { name: 'Compact' });
    await waitFor(() => expect(compact).toBeDisabled());
    expect(screen.getByRole('radio', { name: 'Comfortable' })).toBeDisabled();
    expect(document.documentElement.dataset.density).toBe('compact');
    expect(screen.getByText('The administrator also locked the density.')).toBeInTheDocument();
  });
});

describe('instance density, text size and lock (admin)', () => {
  it('saves the default density and keeps the other instance values', async () => {
    const user = userEvent.setup();
    const api = hub(['admin'], {});
    mount();
    await user.selectOptions(await screen.findByRole('combobox', { name: /instance density/i }), 'compact');
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect(api.find('PUT', '/settings/appearance')[0]?.body).toMatchObject({
      default_density: 'compact', default_scale: 100, locked: false, palettes: [],
    });
  });

  it('saves the default text size and the lock toggle', async () => {
    const user = userEvent.setup();
    const api = hub(['admin'], {});
    mount();
    await user.selectOptions(await screen.findByRole('combobox', { name: /instance text size/i }), '115');
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect(api.find('PUT', '/settings/appearance')[0]?.body).toMatchObject({ default_scale: 115 });
    await user.click(screen.getByRole('checkbox', { name: /lock theme, text size, density and layout/i }));
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(2));
    expect(api.find('PUT', '/settings/appearance')[1]?.body).toMatchObject({ locked: true, default_scale: 115 });
  });

  it('sets a custom accent and clears it again', async () => {
    const user = userEvent.setup();
    const api = hub(['admin'], {});
    mount();
    await user.click(await screen.findByRole('checkbox', { name: /use a custom accent color/i }));
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect(api.find('PUT', '/settings/appearance')[0]?.body).toMatchObject({ accent: { color: '#0b63d1' } });
    await user.click(screen.getByRole('checkbox', { name: /use a custom accent color/i }));
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(2));
    expect(api.find('PUT', '/settings/appearance')[1]?.body).toMatchObject({ accent: null });
  });

  it('is not shown to a viewer', async () => {
    hub(['viewer'], {});
    mount();
    await screen.findByRole('radio', { name: 'Compact' });
    expect(screen.queryByRole('combobox', { name: /instance density/i })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Palettes' })).toBeNull();
  });
});

describe('palette editor', () => {
  it('adds a palette with the graphite tokens and saves the list with the hub write fields only', async () => {
    const user = userEvent.setup();
    const api = hub(['admin'], {}, appearance({ palettes: [PALETTE] }));
    mount();
    await user.click(await screen.findByRole('button', { name: 'Add palette' }));
    await user.click(screen.getByRole('button', { name: 'Save palettes' }));
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(1));
    const palettes = (api.find('PUT', '/settings/appearance')[0]?.body as { palettes: Record<string, unknown>[] }).palettes;
    expect(palettes).toHaveLength(2);
    expect(palettes[1]).toEqual({ id: 'palette-1', name: 'New palette', base: 'graphite', tokens: BUILTIN_TOKENS.graphite });
    expect(palettes[0]).not.toHaveProperty('contrast');
    expect(await screen.findByRole('status')).toHaveTextContent('Palettes saved.');
  });

  it('shows ten color inputs per palette and changes one token', async () => {
    const user = userEvent.setup();
    const api = hub(['admin'], {}, appearance({ palettes: [PALETTE] }));
    mount();
    const fieldset = (await screen.findByText('Harbour', { selector: 'legend' })).closest('fieldset') as HTMLElement;
    expect(fieldset.querySelectorAll('input[type="color"]')).toHaveLength(10);
    fireEvent.change(fieldset.querySelector('input[aria-label="Page"]') as HTMLInputElement, { target: { value: '#202830' } });
    await user.click(screen.getByRole('button', { name: 'Save palettes' }));
    await waitFor(() => expect(api.find('PUT', '/settings/appearance')).toHaveLength(1));
    const saved = (api.find('PUT', '/settings/appearance')[0]?.body as { palettes: { tokens: Record<string, string> }[] }).palettes;
    expect(saved[0]?.tokens.bg).toBe('#202830');
    expect(saved[0]?.tokens.text).toBe(PALETTE.tokens.text);
  });

  it('shows a contrast violation next to the token it names and keeps the draft', async () => {
    const user = userEvent.setup();
    const message = 'text on bg is 2.10:1, below 4.5:1';
    hub(['admin'], {
      'PUT /settings/appearance': () =>
        json(422, { code: 'contrast_too_low', message: 'refused', request_id: 'r1',
          violations: [{ path: 'palettes[0].tokens.text', message }] }),
    }, appearance({ palettes: [PALETTE] }));
    mount();
    await user.click(await screen.findByRole('button', { name: 'Save palettes' }));
    const alert = await screen.findByText(message);
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert.closest('div')).toHaveTextContent('Text');
    expect(screen.getByRole('button', { name: 'Save palettes' })).toBeEnabled();
    expect(screen.getByDisplayValue('Harbour')).toBeInTheDocument();
  });

  it('caps the list at eight palettes', async () => {
    const eight = Array.from({ length: 8 }, (_, i) => ({ ...PALETTE, id: `p${i + 1}`, name: `P${i + 1}` }));
    hub(['admin'], {}, appearance({ palettes: eight }));
    mount();
    expect(await screen.findByRole('button', { name: 'Add palette' })).toBeDisabled();
  });
});
