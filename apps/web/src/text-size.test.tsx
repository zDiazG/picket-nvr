import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { ME, json, stubHub } from './test/hub.ts';

const SETTINGS = { theme: null, scale: null, camera_layout: { group_id: null, columns: null }, motion: null };

function appearance(over: Record<string, unknown> = {}) {
  return {
    default_theme: 'graphite',
    default_scale: 110,
    accent: { color: '#9a7620', contrast: [] },
    locked: false,
    palettes: [],
    ...over,
  };
}

function hub(over: Record<string, unknown> = {}, settings: Record<string, unknown> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles: ['viewer'] }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, appearance(over)),
    'GET /me/settings': () => json(200, { ...SETTINGS, ...settings }),
    'PUT /me/settings': ({ body }) => json(200, body),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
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
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.documentElement.removeAttribute('style');
  localStorage.clear();
});

describe('text size in Settings > Appearance', () => {
  it('offers 85 to 130 in steps of 5, plus the instance default', async () => {
    hub();
    mount();
    const select = await screen.findByRole('combobox', { name: 'Size' });
    const values = [...select.querySelectorAll('option')].map((o) => o.value);
    expect(values).toEqual(['default', '85', '90', '95', '100', '105', '110', '115', '120', '125', '130']);
    expect(select).toHaveValue('default');
    expect(screen.getByRole('option', { name: 'Instance default (110%)' })).toBeInTheDocument();
  });

  it('saves the chosen size to the account through PUT /me/settings', async () => {
    const user = userEvent.setup();
    const h = hub();
    mount();
    const select = await screen.findByRole('combobox', { name: 'Size' });
    await user.selectOptions(select, '115');
    await waitFor(() => expect(h.find('PUT', '/me/settings')).toHaveLength(1));
    expect(h.find('PUT', '/me/settings')[0]!.body).toMatchObject({ scale: 115, theme: null });
    expect(select).toHaveValue('115');
  });

  it('returns to the instance default as null', async () => {
    const user = userEvent.setup();
    const h = hub({}, { scale: 120 });
    mount();
    const select = await screen.findByRole('combobox', { name: 'Size' });
    await waitFor(() => expect(select).toHaveValue('120'));
    await user.selectOptions(select, 'default');
    await waitFor(() => expect(h.find('PUT', '/me/settings')).toHaveLength(1));
    expect(h.find('PUT', '/me/settings')[0]!.body).toMatchObject({ scale: null });
  });

  it('is disabled when the instance locks the appearance', async () => {
    hub({ locked: true });
    mount();
    const select = await screen.findByRole('combobox', { name: 'Size' });
    await waitFor(() => expect(select).toBeDisabled());
    expect(screen.getByText('The administrator also locked the text size.')).toBeInTheDocument();
    await waitFor(() => expect(document.documentElement.style.getPropertyValue('font-size')).toBe('110%'));
  });

  it('applies the new size to the page at once', async () => {
    const user = userEvent.setup();
    hub();
    mount();
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Size' }), '130');
    await waitFor(() => expect(document.documentElement.style.getPropertyValue('font-size')).toBe('130%'));
  });
});
