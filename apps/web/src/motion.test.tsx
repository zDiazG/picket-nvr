import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import type { Motion } from './api/types.ts';
import { BrandEye, clearBrandEyeCache } from './components/BrandEye.tsx';
import { EyeScheduler, playEye } from './lib/eye/scheduler.ts';
import { DEFAULT_MOTION, EMPTY_OVERRIDE, TEST_KEY } from './lib/motion.ts';
import { ME, json, stubHub, type Handler } from './test/hub.ts';
import ICON from '../public/brand/helm-globe/favicon-helm-globe.svg?raw';

const ACCENT = { color: '#9a7620', contrast: [{ theme: 'graphite', background: 'bg', ratio: 4.1 }] };
const PALETTE = { id: 'harbour', name: 'Harbour', base: 'graphite', tokens: { bg: '#0d1117' }, contrast: { algorithm: 'wcag-2.x' } };

function appearance(motion: Partial<Motion> = {}) {
  return { default_theme: 'graphite', default_scale: 100, accent: ACCENT, locked: false, palettes: [PALETTE], motion: { ...DEFAULT_MOTION, ...motion } };
}
const SETTINGS = { theme: 'amoled', scale: 110, camera_layout: { group_id: null, columns: 3 }, motion: null };

function hub(roles: string[], motion: Partial<Motion> = {}, routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, appearance(motion)),
    'GET /me/settings': () => json(200, SETTINGS),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    'DELETE /session': () => new Response(null, { status: 204 }),
    ...routes,
  });
}

function mount(hash = '#/settings/appearance') {
  window.location.hash = hash;
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

const root = document.documentElement;

beforeEach(() => {
  setCsrfToken(null);
  clearBrandEyeCache();
  const link = document.createElement('link');
  link.rel = 'icon';
  link.setAttribute('href', '/brand/helm-globe/favicon-helm-globe.svg');
  document.head.append(link);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  document.head.querySelectorAll('link[rel="icon"]').forEach((l) => l.remove());
  for (const c of ['brand', 'recording', 'interface']) root.removeAttribute(`data-motion-${c}`);
});

describe('animation settings', () => {
  it('shows an admin the instance switches, their own overrides and the test panel', async () => {
    hub(['admin']);
    mount();
    expect(await screen.findByRole('group', { name: 'Animations for everyone' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Your animations' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /Test mode in this browser/ })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Recording indicator and control' })).toHaveValue('follow');
  });

  it('shows a viewer only their own overrides', async () => {
    hub(['viewer']);
    mount();
    expect(await screen.findByRole('combobox', { name: 'All animations' })).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Animations for everyone' })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /Test mode/ })).not.toBeInTheDocument();
  });

  it('hides the user controls while users may not change animations, and the switches the admin turned off', async () => {
    hub(['viewer'], { users_may_change: false });
    mount();
    expect(await screen.findByText('An admin sets the animations for everyone on this hub.')).toBeInTheDocument();
    // No animation control may remain. The language and text size selects are not animation controls.
    expect(screen.getAllByRole('combobox').map((el) => el.getAttribute('aria-label'))).toEqual(['Language', 'Size']);
  });

  it('offers a user only what the instance leaves on', async () => {
    hub(['operator'], { categories: { brand: true, recording: false, interface: true }, brand: { glance: true, blink: false, pupil: true } });
    mount();
    await screen.findByRole('combobox', { name: 'All animations' });
    await waitFor(() => expect(screen.queryByRole('combobox', { name: 'Recording indicator and control' })).not.toBeInTheDocument());
    expect(screen.queryByRole('combobox', { name: 'Logo eye: blinks' })).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Logo eye: glances' })).toBeInTheDocument();
  });

  it('saves the instance switches with the rest of the appearance, without contrast metadata', async () => {
    const user = userEvent.setup();
    const stub = hub(['admin'], {}, { 'PUT /settings/appearance': ({ body }) => json(200, { ...appearance(), ...(body as object), accent: ACCENT, palettes: [PALETTE] }) });
    mount();
    await screen.findByRole('group', { name: 'Animations for everyone' });
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /Users may change/ })).toBeChecked());
    await user.click(screen.getByRole('checkbox', { name: /Users may change/ }));
    await waitFor(() => expect(stub.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect(stub.find('PUT', '/settings/appearance')[0]?.body).toEqual({
      default_theme: 'graphite',
      default_scale: 100,
      accent: { color: ACCENT.color },
      locked: false,
      palettes: [{ id: 'harbour', name: 'Harbour', base: 'graphite', tokens: { bg: '#0d1117' } }],
      motion: { ...DEFAULT_MOTION, users_may_change: false },
    });
    expect(await screen.findByText('An admin sets the animations for everyone on this hub.')).toBeInTheDocument();
  });

  it('saves a user override with the rest of the user settings and applies it', async () => {
    const user = userEvent.setup();
    const stub = hub(['viewer'], {}, { 'PUT /me/settings': ({ body }) => json(200, body) });
    mount();
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('on'));
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Recording indicator and control' }), 'off');
    await waitFor(() => expect(stub.find('PUT', '/me/settings')).toHaveLength(1));
    expect(stub.find('PUT', '/me/settings')[0]?.body).toEqual({
      ...SETTINGS,
      motion: { ...EMPTY_OVERRIDE, categories: { ...EMPTY_OVERRIDE.categories, recording: false } },
    });
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('off'));
    expect(root.getAttribute('data-motion-interface')).toBe('on');
  });

  it('keeps the animations under a reduced-motion request until the user asks to follow it', async () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q.includes('reduce'), media: q, addEventListener() {}, removeEventListener() {} }));
    const user = userEvent.setup();
    const stub = hub(['viewer'], {}, { 'PUT /me/settings': ({ body }) => json(200, body) });
    mount();
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('on'));
    expect(root.getAttribute('data-motion-brand')).toBe('on');
    expect(await screen.findByText(/The animations on this page ignore it/)).toBeInTheDocument();
    await user.selectOptions(screen.getByRole('combobox', { name: /Follow my system/ }), 'on');
    await waitFor(() => expect(stub.find('PUT', '/me/settings')).toHaveLength(1));
    expect(stub.find('PUT', '/me/settings')[0]?.body).toEqual({ ...SETTINGS, motion: { ...EMPTY_OVERRIDE, follow_system: true } });
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('off'));
    expect(root.getAttribute('data-motion-interface')).toBe('off');
  });

  it('lets an admin choose the categories that follow the system', async () => {
    const user = userEvent.setup();
    const stub = hub(['admin'], {}, { 'PUT /settings/appearance': ({ body }) => json(200, body) });
    mount();
    const group = await screen.findByRole('group', { name: /Follow the system/ });
    await user.click(within(group).getByRole('checkbox', { name: 'Panel transitions' }));
    await waitFor(() => expect(stub.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect((stub.find('PUT', '/settings/appearance')[0]?.body as { motion: Motion }).motion.follow_system).toEqual({
      brand: false,
      recording: false,
      interface: true,
    });
  });

  it('lets an admin choose the logo eye pace and saves it with the instance switches', async () => {
    const user = userEvent.setup();
    const stub = hub(['admin'], {}, { 'PUT /settings/appearance': ({ body }) => json(200, body) });
    mount();
    const pace = await screen.findByRole('combobox', { name: 'Logo eye pace' });
    expect(pace).toHaveValue('normal');
    await user.selectOptions(pace, 'lively');
    await waitFor(() => expect(stub.find('PUT', '/settings/appearance')).toHaveLength(1));
    expect((stub.find('PUT', '/settings/appearance')[0]?.body as { motion: Motion }).motion).toEqual({ ...DEFAULT_MOTION, brand_pace: 'lively' });
  });

  it('points the tab icon at the static copy when brand motion is off', async () => {
    hub(['viewer'], { categories: { brand: false, recording: true, interface: true } });
    mount('#/');
    await waitFor(() => expect(root.getAttribute('data-motion-brand')).toBe('off'));
    expect(document.querySelector('link[rel="icon"]')).toHaveAttribute('href', '/brand/helm-globe/favicon-helm-globe-static.svg');
  });
});

describe('animation test mode', () => {
  it('shows a banner while active, forces switches in this browser and ends with the sign-out', async () => {
    const user = userEvent.setup();
    hub(['admin'], { enabled: false });
    mount();
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('off'));
    await user.click(await screen.findByRole('checkbox', { name: /Test mode in this browser/ }));
    expect(await screen.findByText(/Animation test mode is on in this browser/)).toBeInTheDocument();
    await user.click(within(screen.getByRole('group', { name: 'Force on' })).getByRole('checkbox', { name: 'Recording indicator and control' }));
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('on'));
    expect(JSON.parse(localStorage.getItem(TEST_KEY) ?? '{}')).toMatchObject({ active: true, force: { categories: { recording: true } } });

    // Sign out is in the account menu, and asks for confirmation.
    await user.click(screen.getByRole('button', { name: ME.user_name }));
    await user.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    await user.click(await screen.findByRole('button', { name: 'Sign out' }));
    await waitFor(() => expect(localStorage.getItem(TEST_KEY)).toBeNull());
  });

  it('is ignored for someone who is not an admin', async () => {
    localStorage.setItem(TEST_KEY, JSON.stringify({ active: true, force: { categories: { recording: true } }, pauseScale: 0.1 }));
    hub(['viewer'], { enabled: false });
    mount('#/');
    await waitFor(() => expect(root.getAttribute('data-motion-recording')).toBe('off'));
    expect(screen.queryByText(/Animation test mode is on/)).not.toBeInTheDocument();
  });
});

describe('BrandEye', () => {
  function stubIcon(body = ICON, status = 200) {
    const fetch = vi.fn(async () => new Response(body, { status, headers: { 'Content-Type': 'image/svg+xml' } }));
    vi.stubGlobal('fetch', fetch);
    return fetch;
  }

  it('inlines the icon without its SMIL and with IDs of its own', async () => {
    const fetch = stubIcon();
    const { container } = render(
      <>
        <BrandEye />
        <BrandEye />
      </>,
    );
    await waitFor(() => expect(container.querySelectorAll('[data-eye="live"]')).toHaveLength(2));
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith('/brand/helm-globe/favicon-helm-globe.svg');
    expect(container.querySelectorAll('animate, animateTransform')).toHaveLength(0);
    const ids = Array.from(container.querySelectorAll('[id]')).map((e) => e.id);
    expect(new Set(ids).size).toBe(ids.length);
    const clip = container.querySelector('clipPath use');
    expect(ids).toContain(clip?.getAttribute('href')?.slice(1));
    for (const part of ['lid', 'sclera', 'iris', 'pupil']) expect(container.querySelector(`[data-part="${part}"]`)).not.toBeNull();
  });

  it('moves the eye parts when an action plays', async () => {
    stubIcon();
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 16));
    vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id));
    const { container } = render(<BrandEye />);
    await waitFor(() => expect(container.querySelector('[data-eye="live"]')).not.toBeNull());
    const lid = container.querySelector('[data-part="lid"]') as Element;
    const rest = lid.getAttribute('d');
    const seen = new Set<string>();
    const watch = new MutationObserver(() => seen.add(lid.getAttribute('d') ?? ''));
    watch.observe(lid, { attributes: true });
    act(() => playEye('blink'));
    await waitFor(() => expect([...seen].some((d) => d !== rest)).toBe(true));
    await waitFor(() => expect(lid.getAttribute('d')).toBe(rest), { timeout: 2000 });
    watch.disconnect();
  });

  it('gives the logo eye the instance pace', async () => {
    const setPace = vi.spyOn(EyeScheduler.prototype, 'setPace');
    hub(['viewer'], { brand_pace: 'lively' }, { 'GET /brand/helm-globe/favicon-helm-globe.svg': () => new Response(ICON, { status: 200 }) });
    mount('#/');
    await waitFor(() => expect(setPace).toHaveBeenCalledWith('lively'));
    setPace.mockRestore();
  });

  it('falls back to the static file when the icon cannot load', async () => {
    stubIcon('nope', 404);
    const { container } = render(<BrandEye />);
    await waitFor(() => expect(container.querySelector('[data-eye="fallback"]')).not.toBeNull());
    expect(container.querySelector('img')).toHaveAttribute('src', '/brand/helm-globe/favicon-helm-globe-static.svg');
  });
});
