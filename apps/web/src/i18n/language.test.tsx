import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App.tsx';
import { AuthProvider } from '../auth.tsx';
import { setCsrfToken } from '../api/client.ts';
import { DEFAULT_MOTION } from '../lib/motion.ts';
import { ME, json, stubHub } from '../test/hub.ts';
import { setLocale } from './index.ts';

const APPEARANCE = {
  default_theme: 'graphite',
  default_scale: 100,
  accent: { color: '#9a7620', contrast: [{ theme: 'graphite', background: 'bg', ratio: 4.1 }] },
  locked: false,
  palettes: [],
  motion: DEFAULT_MOTION,
};

function hub() {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, APPEARANCE),
    'GET /me/settings': () => json(200, { theme: 'amoled', scale: 110, camera_layout: { group_id: null, columns: 3 }, motion: null, language: null }),
    'PUT /me/settings': ({ body }) => json(200, body),
    'PUT /settings/appearance': ({ body }) => json(200, { ...APPEARANCE, ...(body as object) }),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    'DELETE /session': () => new Response(null, { status: 204 }),
  });
}

beforeEach(() => {
  setCsrfToken(null);
  window.location.hash = '#/settings/appearance';
});

afterEach(() => {
  setLocale('en');
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('language switch on the Settings page', () => {
  it('changes the rendered labels to Portuguese, saves the choice to the account and switches back', async () => {
    const api = hub();
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    const user = userEvent.setup();

    const english = await screen.findByRole('combobox', { name: 'Language' });
    expect(screen.getByText('Theme on this device')).toBeInTheDocument();

    await user.selectOptions(english, 'pt-BR');

    expect(await screen.findByText('Tema neste dispositivo')).toBeInTheDocument();
    expect(screen.queryByText('Theme on this device')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Ao vivo' })).toBeInTheDocument();
    expect(localStorage.getItem('picket.locale')).toBe('pt-BR');
    expect(api.find('PUT', '/me/settings').at(-1)?.body).toMatchObject({ language: 'pt-BR', theme: 'amoled', scale: 110 });

    await user.selectOptions(screen.getByRole('combobox', { name: 'Idioma' }), 'en');

    expect(await screen.findByText('Theme on this device')).toBeInTheDocument();
    expect(localStorage.getItem('picket.locale')).toBe('en');
    expect(api.find('PUT', '/me/settings').at(-1)?.body).toMatchObject({ language: 'en' });
  });

  it('sets the instance default for users without their own language, from General', async () => {
    const api = hub();
    window.location.hash = '#/settings/general';
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    const user = userEvent.setup();

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Language for users who have not chosen one' }), 'pt-BR');

    expect(await screen.findByRole('combobox', { name: 'Idioma de quem ainda não escolheu' })).toHaveValue('pt-BR');
    expect(api.find('PUT', '/settings/appearance').at(-1)?.body).toMatchObject({ default_language: 'pt-BR' });
    expect(api.find('PUT', '/me/settings')).toHaveLength(0);
  });
});
