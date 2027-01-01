import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App.tsx';
import { AuthProvider } from '../auth.tsx';
import { setCsrfToken } from '../api/client.ts';
import { DEFAULT_MOTION } from '../lib/motion.ts';
import { ME, camera, json, stubHub } from '../test/hub.ts';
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
    expect(screen.getByRole('heading', { name: 'Theme' })).toBeInTheDocument();

    await user.selectOptions(english, 'pt-BR');

    expect(await screen.findByRole('heading', { name: 'Tema' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Theme' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Ao vivo' })).toBeInTheDocument();
    expect(localStorage.getItem('picket.locale')).toBe('pt-BR');
    expect(api.find('PUT', '/me/settings').at(-1)?.body).toMatchObject({ language: 'pt-BR', theme: 'amoled', scale: 110 });

    await user.selectOptions(screen.getByRole('combobox', { name: 'Idioma' }), 'en');

    expect(await screen.findByRole('heading', { name: 'Theme' })).toBeInTheDocument();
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

describe('state, role and status words in Portuguese', () => {
  const stalledCamera = {
    ...camera('cam01', 'Garagem'),
    state: { ...camera('cam01', 'Garagem').state, capture: 'stalled', recording: 'caching', detection: 'off', detection_reason: 'disabled' },
    actions: ['view_live', 'view_archive', 'export', 'ptz', 'review'],
  };
  const disabledUser = {
    id: 'id-ana', user_name: 'ana', display_name: null, email: 'ana@example.org', email_verified: false,
    roles: ['viewer'], status: 'disabled', enabled: false, totp_enabled: false, must_change_password: true,
    created_utc: '2026-11-01T00:00:00Z', updated_utc: '2026-11-01T00:00:00Z', last_sign_in_utc: null,
  };

  it('shows the camera states on the cameras table', async () => {
    setLocale('pt-BR');
    window.location.hash = '#/cameras';
    stubHub({
      'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
      'GET /cameras': () => json(200, { cameras: [stalledCamera], next_cursor: null }),
    });
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );

    expect(await screen.findByRole('cell', { name: 'travado' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'em cache' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'desligada' })).toBeInTheDocument();
  });

  it('shows the camera state, detection reason and the user actions on the camera detail', async () => {
    setLocale('pt-BR');
    window.location.hash = '#/cameras/cam01';
    stubHub({
      'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
      'GET /cameras/cam01': () => json(200, stalledCamera),
    });
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );

    expect(await screen.findByText('desligada (pela configuração)')).toBeInTheDocument();
    expect(screen.getByText('Ver ao vivo, Ver gravações, Exportar, PTZ, Revisar')).toBeInTheDocument();
  });

  it('shows roles and account status as words on the users page', async () => {
    setLocale('pt-BR');
    window.location.hash = '#/users';
    stubHub({
      'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
      'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
      'GET /users': ({ url }) => json(200, { users: url.searchParams.get('status') === 'pending' ? [] : [disabledUser], next_cursor: null }),
    });
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );

    expect(await screen.findByRole('cell', { name: 'visualizador' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'desativado, precisa trocar a senha' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'desativado' })).toBeInTheDocument();
  });
});
