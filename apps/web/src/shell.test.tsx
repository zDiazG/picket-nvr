import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

function mount(hash: string) {
  window.location.hash = hash;
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

const notYet = () => apiError(501, 'not_implemented', 'Not implemented yet.');

/** A hub that signs the user in with the given roles and answers the camera list. */
function hub(roles: string[], routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door'), camera('cam02', 'Garage')], next_cursor: null }),
    ...routes,
  });
}

const navLinks = () => within(screen.getByRole('navigation', { name: 'Main' })).getAllByRole('link').map((a) => a.textContent);

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.documentElement.removeAttribute('style');
  delete document.documentElement.dataset.themeBase;
  localStorage.clear();
});

describe('navigation by role', () => {
  it('shows every area to an admin', async () => {
    hub(['admin']);
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(navLinks()).toEqual(['Live', 'Media', 'Events', 'Exports', 'Cameras', 'Users', 'Settings', 'System']);
  });

  it('hides Users from an operator but keeps Cameras and System', async () => {
    hub(['operator']);
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(navLinks()).toEqual(['Live', 'Media', 'Events', 'Exports', 'Cameras', 'Settings', 'System']);
  });

  it('shows a viewer only what a viewer may use', async () => {
    hub(['viewer']);
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    expect(navLinks()).toEqual(['Live', 'Media', 'Events', 'Exports', 'Settings']);
  });

  it('moves between pages and marks the current one', async () => {
    const user = userEvent.setup();
    hub(['admin'], { 'GET /events': () => json(200, { events: [], next_cursor: null }) });
    mount('#/');
    await user.click(await screen.findByRole('link', { name: 'Events' }));
    expect(await screen.findByRole('heading', { name: 'Events' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Events' })).toHaveAttribute('aria-current', 'page');
  });

  it('keeps Live highlighted on a camera page', async () => {
    hub(['viewer'], { 'GET /cameras/cam01': () => json(200, camera('cam01', 'Front door')) });
    mount('#/camera/cam01');
    expect(await screen.findByRole('heading', { name: 'Front door' })).toBeInTheDocument();
    // The highlight follows the router's location, which HashRouter updates after the hash change
    // event. Wait for that update rather than reading the link once the heading is on screen.
    const nav = () => within(screen.getByRole('navigation', { name: 'Main' }));
    await waitFor(() => expect(nav().getByRole('link', { name: 'Live' })).toHaveAttribute('aria-current', 'page'));
    // The camera page's back link leads Live > camera.
    expect(screen.getAllByRole('link', { name: 'Live' }).every((a) => a.getAttribute('href') === '#/')).toBe(true);
  });

  it('sends the retired Recordings address to Live, replacing the entry', async () => {
    hub(['viewer']);
    mount('#/recordings');
    await waitFor(() => expect(window.location.hash).toBe('#/'));
    await waitFor(() => expect(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Live' })).toHaveAttribute('aria-current', 'page'));
  });

  it('sends deeper Recordings addresses to Live too', async () => {
    hub(['viewer']);
    mount('#/recordings/cam01');
    await waitFor(() => expect(window.location.hash).toBe('#/'));
  });
});

describe('role gating of direct links', () => {
  it.each([
    ['viewer', '#/users'],
    ['operator', '#/users'],
    ['viewer', '#/cameras'],
    ['viewer', '#/system'],
    ['operator', '#/cameras/new'],
    ['viewer', '#/settings/nodes'],
  ])('shows Not found to %s at %s without asking the hub for the data', async (role, hash) => {
    const h = hub([role]);
    mount(hash);
    expect(await screen.findByRole('heading', { name: 'Not found' })).toBeInTheDocument();
    const asked = h.calls.map((c) => c.path);
    expect(asked).not.toContain('/users');
    expect(asked).not.toContain('/health/overview');
    expect(asked).not.toContain('/nodes');
  });

  it('lists only the settings sections a viewer may open and opens the first one', async () => {
    hub(['viewer'], { 'GET /me/notifications': notYet });
    mount('#/settings');
    const sub = await screen.findByRole('navigation', { name: 'Settings' });
    expect(within(sub).getAllByRole('link').map((a) => a.textContent)).toEqual(['Notifications', 'Appearance', 'Account']);
    // An older hub answers 501: the controls stay, the choices cannot be stored.
    expect(await screen.findByText(/cannot store notification choices/)).toBeInTheDocument();
  });

  it('gives an admin every settings section', async () => {
    hub(['admin'], { 'GET /about': () => json(200, { name: 'Picket', version: '0.5.0', license: 'AGPL-3.0-or-later', source_url: 'https://example.org/src' }) });
    mount('#/settings');
    const sub = await screen.findByRole('navigation', { name: 'Settings' });
    expect(within(sub).getAllByRole('link').map((a) => a.textContent)).toEqual([
      'General',
      'Storage and retention',
      'Notifications',
      'Appearance',
      'Account',
      'Sign-up',
      'Nodes',
      'Live pools',
    ]);
    expect(await screen.findByText(/Picket 0\.5\.0/)).toBeInTheDocument();
  });

  it('saves the HD idle period and shows pool state to an admin', async () => {
    const user = userEvent.setup();
    const hubApi = hub(['admin'], {
      'GET /settings/live': () => json(200, { hd_idle_seconds: 10800 }),
      'GET /live-pools': () => json(200, { pools: [{
        camera_id: 'cam01', sd_state: 'ready', sd_viewers: 1, hd_state: 'idle', hd_viewers: 0,
        hd_idle_seconds: 10800, hd_last_viewer_utc: null, hd_idle_deadline_utc: null, hd_reason: null,
      }] }),
      'PUT /settings/live': ({ body }) => json(200, body),
    });
    mount('#/settings/live');
    const idle = await screen.findByRole('combobox', { name: 'HD idle after no viewers' });
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    await user.selectOptions(idle, '3600');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Live pool setting saved.');
    expect(hubApi.find('PUT', '/settings/live')[0]?.body).toEqual({ hd_idle_seconds: 3600 });
    await waitFor(() => expect(hubApi.find('GET', '/live-pools')).toHaveLength(2));

    await user.selectOptions(idle, '0');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(hubApi.find('PUT', '/settings/live')).toHaveLength(2));
    expect(hubApi.find('PUT', '/settings/live')[1]?.body).toEqual({ hd_idle_seconds: 0 });
  });
});

describe('501 answers', () => {
  it('shows a calm "Not available yet" state for events and no events', async () => {
    hub(['admin'], { 'GET /events': notYet });
    mount('#/events');
    const note = await screen.findByRole('status');
    expect(note).toHaveTextContent('Not available yet');
    expect(note).toHaveTextContent(/this page will list detections and alerts/i);
    expect(screen.queryByRole('list', { name: 'Events' })).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('does the same for exports, users, nodes and the health overview', async () => {
    hub(['admin'], {
      'GET /exports': notYet,
      'GET /users': notYet,
      'GET /nodes': notYet,
      'GET /health': () => json(200, { ready: true }),
      'GET /about': notYet,
      'GET /health/overview': notYet,
    });
    for (const [hash, title] of [
      ['#/exports', 'Exports'],
      ['#/users', 'Users'],
      ['#/settings/nodes', 'Settings'],
    ] as const) {
      const { unmount } = mount(hash);
      await screen.findByRole('heading', { name: title });
      expect(await screen.findByText('Not available yet')).toBeInTheDocument();
      unmount();
    }
    mount('#/system');
    await screen.findByRole('heading', { name: 'System' });
    expect((await screen.findAllByText('Not available yet')).length).toBeGreaterThan(0);
    expect(await screen.findByText('ready')).toBeInTheDocument();
  });

  it('treats a 500 as an error, not as "not available yet"', async () => {
    hub(['admin'], { 'GET /events': () => apiError(500, 'internal', 'The hub failed.') });
    mount('#/events');
    expect(await screen.findByRole('alert')).toHaveTextContent('The hub failed.');
    expect(screen.queryByText('Not available yet')).not.toBeInTheDocument();
  });

  it('says so when the hub refuses with 403', async () => {
    hub(['viewer'], { 'GET /exports': () => apiError(403, 'forbidden') });
    mount('#/exports');
    expect(await screen.findByRole('alert')).toHaveTextContent(/may not open this page/);
  });
});

describe('pages with data', () => {
  it('lists events with camera names and filters by severity through the hub', async () => {
    const user = userEvent.setup();
    const ev = (id: string, severity: string, label: string) => ({
      id, camera_id: 'cam01', producer_node_id: 'vision-1', source: 'detector', severity, label, sub_label: null,
      attributes: [], description: null, retain: false, false_positive: null, zones: [],
      start_utc: '2026-11-14T17:00:00Z', end_utc: '2026-11-14T17:00:12Z', revision: 1, state: 'closed',
      footage: { state: 'available' }, has_thumbnail: true, reviewed: false,
    });
    const h = hub(['viewer'], {
      'GET /events': ({ url }) =>
        json(200, { events: url.searchParams.get('severity') === 'alert' ? [ev('e1', 'alert', 'person')] : [ev('e1', 'alert', 'person'), ev('e2', 'detection', 'car')], next_cursor: null }),
    });
    mount('#/events');
    const list = await screen.findByRole('list', { name: 'Events' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(within(list).getAllByText(/Front door/)).toHaveLength(2);
    await user.selectOptions(screen.getByLabelText('Severity'), 'alert');
    await vi.waitFor(() => expect(within(screen.getByRole('list', { name: 'Events' })).getAllByRole('listitem')).toHaveLength(1));
    expect(h.calls.filter((c) => c.path === '/events').length).toBeGreaterThanOrEqual(2);
  });

  it('shows export jobs with the quota and a download link only for a finished job', async () => {
    const job = (id: string, state: string) => ({
      id, camera_id: 'cam02', from_utc: '2026-11-14T10:00:00Z', to_utc: '2026-11-14T10:05:00Z', state,
      byte_length: state === 'ready' ? 52_000_000 : null, created_utc: '2026-11-14T10:10:00Z',
      expires_utc: null, created_by_user_id: ME.id, failure_code: null,
    });
    hub(['viewer'], { 'GET /exports': () => json(200, { jobs: [job('x1', 'ready'), job('x2', 'running')], quota: { used_bytes: 52_000_000, max_bytes: 10_000_000_000 } }) });
    mount('#/exports');
    expect(await screen.findByText(/Quota in use: 52 MB of 10 GB/)).toBeInTheDocument();
    const links = screen.getAllByRole('link', { name: 'Download' });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute('href', '/api/v1/exports/x1/download');
  });

  it('shows hub readiness, nodes and free space on the system page', async () => {
    hub(['operator'], {
      'GET /health': () => json(200, { ready: true }),
      'GET /about': () => json(200, { name: 'Picket', version: '0.5.0', license: 'AGPL-3.0-or-later', source_url: 'https://example.org/src' }),
      'GET /health/overview': () =>
        json(200, {
          generated_utc: '2026-11-14T18:00:00Z',
          nodes: [{ node_id: 'storage-1', role: 'storage', state: 'reachable', last_contact_utc: '2026-11-14T17:59:50Z', stale: false, open_alerts: 0, reserve: { free_bytes: 800_000_000_000, reserve_bytes: 100_000_000_000 } }],
          cameras: [{ camera_id: 'cam01', name: 'Front door', state: camera('cam01', 'x').state }],
        }),
    });
    mount('#/system');
    expect(await screen.findByRole('cell', { name: 'storage-1' })).toBeInTheDocument();
    expect(screen.getByRole('meter')).toHaveAttribute('aria-valuenow', '100');
    expect(screen.getByText(/800 GB free/)).toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Camera health' })).toHaveTextContent('Front door');
  });

  it('lists the cameras with an Add camera button for an admin only', async () => {
    hub(['admin']);
    const { unmount } = mount('#/cameras');
    expect(await screen.findByRole('link', { name: 'Front door' })).toHaveAttribute('href', '#/cameras/cam01');
    expect(screen.getByRole('link', { name: 'Add camera' })).toBeInTheDocument();
    unmount();
    hub(['operator']);
    mount('#/cameras');
    await screen.findByRole('link', { name: 'Front door' });
    expect(screen.queryByRole('link', { name: 'Add camera' })).not.toBeInTheDocument();
  });
});

describe('appearance', () => {
  it('saves the theme to the account and applies it at once', async () => {
    const user = userEvent.setup();
    const settings = { theme: null, scale: null, camera_layout: { group_id: null, columns: null }, motion: null };
    const api = hub(['viewer'], {
      'GET /settings/appearance': notYet,
      'GET /me/settings': () => json(200, settings),
      'PUT /me/settings': (req) => json(200, req.body),
    });
    mount('#/settings/appearance');
    await user.click(await screen.findByRole('radio', { name: 'amoled' }));
    expect(api.find('PUT', '/me/settings').at(-1)?.body).toMatchObject({ theme: 'amoled' });
    await waitFor(() => expect(document.documentElement.dataset.themeBase).toBe('amoled'));
    expect(document.documentElement.style.getPropertyValue('--tok-bg')).toBe('#000000');
    expect(localStorage.getItem('picket.theme')).toBeNull();
  });
});

describe('side menu below 1024 px', () => {
  beforeEach(() => {
    // A phone-width screen: the drawer, not the sidebar, is the menu.
    window.matchMedia = ((q: string) => ({ matches: false, media: q, addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia;
  });
  afterEach(() => {
    delete (window as { matchMedia?: unknown }).matchMedia;
  });

  const menuButton = () => screen.getByRole('button', { name: 'Show the side menu in full' });

  it('opens from the top bar, moves focus into the drawer and returns it on Escape', async () => {
    const user = userEvent.setup();
    hub(['admin']);
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    const button = menuButton();
    expect(button).toHaveAttribute('aria-expanded', 'false');
    await user.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('link', { name: 'Live' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(button).toHaveFocus();
  });

  it('keeps Tab and Shift+Tab inside the drawer', async () => {
    const user = userEvent.setup();
    hub(['admin']);
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    await user.click(menuButton());
    // The drawer's focusable stops are its page links; sign out lives in the account menu.
    const stops = [...screen.getByRole('navigation', { name: 'Main' }).querySelectorAll<HTMLElement>('a[href], button:not([disabled])')];
    const first = stops[0]!;
    const last = stops[stops.length - 1]!;
    expect(last).toHaveAttribute('href');
    expect(screen.getByRole('navigation', { name: 'Main' })).not.toHaveTextContent('Sign out');
    last.focus();
    await user.tab();
    expect(first).toHaveFocus();
    await user.tab({ shift: true });
    expect(last).toHaveFocus();
  });

  it('closes when a page is chosen', async () => {
    const user = userEvent.setup();
    hub(['admin'], { 'GET /events': () => json(200, { events: [], next_cursor: null }) });
    mount('#/');
    await screen.findByRole('navigation', { name: 'Main' });
    await user.click(menuButton());
    await user.click(screen.getByRole('link', { name: 'Events' }));
    expect(await screen.findByRole('heading', { name: 'Events' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show the side menu in full' })).toHaveAttribute('aria-expanded', 'false');
  });
});
