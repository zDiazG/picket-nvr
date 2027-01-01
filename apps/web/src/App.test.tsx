import { presentEnd, spanEnding } from './lib/window.ts';
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { configs, instances, loaded, resetHls } from './test/hls-mock.ts';
import { CSRF, ME, SESSION, apiError, camera, json, liveSession, stubHub } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

function mount() {
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

beforeEach(() => {
  resetHls();
  localStorage.clear();
  setCsrfToken(null);
  window.location.hash = '';
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const liveRoutes = {
  'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door')], next_cursor: null }),
  'POST /cameras/cam01/live': ({ body }: { body: unknown }) =>
    json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
  'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
};

/** Signs out the way a user does: the account menu, its Sign out item, then the confirmation. */
async function signOutFromMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: ME.user_name }));
  await user.click(screen.getByRole('menuitem', { name: 'Sign out' }));
  await user.click(await screen.findByRole('button', { name: 'Sign out' }));
}

describe('session flow', () => {
  it('keeps SD on HLS and does not request HD when MSE is unavailable', async () => {
    localStorage.setItem(`picket.live-profile.${ME.id}`, 'hd');
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      ...liveRoutes,
    });

    mount();

    expect(await screen.findByRole('status', { name: 'HD is not available in this browser.' })).toBeInTheDocument();
    await waitFor(() => expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1));
    expect((hub.find('POST', '/cameras/cam01/live')[0]?.body as { profile_preference: string }).profile_preference).toBe('sd');
    expect(hub.calls.some((call) => call.path.endsWith('/upgrade'))).toBe(false);
  });

  it('shows the sign-in form when there is no session and setup is done', async () => {
    stubHub({
      'GET /me': () => apiError(401, 'unauthorized'),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    });
    mount();
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByText(/first admin/i)).not.toBeInTheDocument();
  });

  it('signs in, loads the camera and starts its live stream with the CSRF token', async () => {
    const user = userEvent.setup();
    let signedIn = false;
    const hub = stubHub({
      'GET /me': () => (signedIn ? json(200, ME) : apiError(401, 'unauthorized')),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
      'POST /session': () => {
        signedIn = true;
        return json(200, SESSION);
      },
      ...liveRoutes,
    });
    mount();
    await user.type(await screen.findByLabelText('User name'), 'owner');
    await user.type(screen.getByLabelText('Password'), 'correct horse battery');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(await screen.findByText('Front door')).toBeInTheDocument();
    expect(hub.find('POST', '/session')[0]?.body).toEqual({ user_name: 'owner', password: 'correct horse battery' });
    // Sign-in itself carries no token; the live session request does.
    expect(hub.find('POST', '/session')[0]?.headers.get('X-CSRF-Token')).toBeNull();
    await waitFor(() => expect(loaded).toHaveLength(1));
    const live = hub.find('POST', '/cameras/cam01/live')[0];
    expect(live?.headers.get('X-CSRF-Token')).toBe(CSRF);
    const sessionId = (live?.body as { session_id: string }).session_id;
    expect(loaded[0]).toBe(`/api/v1/live-sessions/${sessionId}/sd/index.m3u8`);
    expect(configs[0]).toMatchObject({ lowLatencyMode: true });
  });

  it('shows the error for a wrong password and stays on the form', async () => {
    const user = userEvent.setup();
    stubHub({
      'GET /me': () => apiError(401, 'unauthorized'),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
      'POST /session': () => apiError(401, 'invalid_credentials'),
    });
    mount();
    await user.type(await screen.findByLabelText('User name'), 'owner');
    await user.type(screen.getByLabelText('Password'), 'nope');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('User name or password not accepted.');
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
  });

  it('tells the user when sign-in is throttled', async () => {
    const user = userEvent.setup();
    stubHub({
      'GET /me': () => apiError(401, 'unauthorized'),
      'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
      'POST /session': () =>
        new Response(JSON.stringify({ code: 'rate_limited', message: 'slow', request_id: 'r' }), {
          status: 429,
          headers: { 'Content-Type': 'application/json', 'Retry-After': '42' },
        }),
    });
    mount();
    await user.type(await screen.findByLabelText('User name'), 'owner');
    await user.type(screen.getByLabelText('Password'), 'x');
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('in 42 s');
  });

  it('restores a session after a reload and signs out with the token from /me', async () => {
    const user = userEvent.setup();
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'DELETE /session': () => new Response(null, { status: 204 }),
      ...liveRoutes,
    });
    mount();
    expect(await screen.findByText('Front door')).toBeInTheDocument();
    await signOutFromMenu(user);
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    const del = hub.find('DELETE', '/session');
    expect(del).toHaveLength(1);
    expect(del[0]?.headers.get('X-CSRF-Token')).toBe(CSRF);
  });

  it('still returns to sign-in when the sign-out request fails', async () => {
    const user = userEvent.setup();
    stubHub({
      'GET /me': () => json(200, ME),
      'DELETE /session': () => apiError(503, 'node_unreachable'),
      ...liveRoutes,
    });
    mount();
    await signOutFromMenu(user);
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
  });

  it('reports an unreachable hub with a retry', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('network')));
    mount();
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot be reached');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });

  it('explains a session that waits for a second step instead of showing the app', async () => {
    stubHub({ 'GET /me': () => json(200, { ...ME, session: { ...ME.session, state: 'totp_required' } }) });
    mount();
    expect(await screen.findByText(/one-time code/)).toBeInTheDocument();
    expect(screen.queryByText('Live')).not.toBeInTheDocument();
  });
});

describe('live grid', () => {
  it('lists cameras the viewer may watch live, and only starts live sessions for those', async () => {
    const view = camera('cam02', 'Hidden archive only');
    view.actions = ['view_archive'];
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door'), view], next_cursor: null }),
      'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
      'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
    });
    const { unmount } = mount();
    expect(await screen.findByText('Front door')).toBeInTheDocument();
    // A camera with recordings only is listed, with no player and no live session of its own.
    expect(await screen.findByText('Hidden archive only')).toBeInTheDocument();
    expect(screen.getByText('Recordings only')).toBeInTheDocument();
    await waitFor(() => expect(loaded).toHaveLength(1));
    expect(hub.calls.filter((c) => c.method === 'POST' && c.path === '/cameras/cam02/live')).toHaveLength(0);
    unmount();
    expect(hub.calls.some((c) => c.method === 'DELETE' && c.path.startsWith('/live-sessions/'))).toBe(false);
  });

  it('asks for a new session when the stream is refused', async () => {
    let n = 0;
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door')], next_cursor: null }),
      'POST /cameras/cam01/live': ({ body }) => {
        n++;
        return json(201, liveSession('cam01', (body as { session_id: string }).session_id));
      },
    });
    mount();
    await waitFor(() => expect(instances).toHaveLength(1));
    instances[0]?.emit('hlsError', { fatal: true, type: 'networkError', details: 'manifestLoadError', response: { code: 404 } });
    await waitFor(() => expect(n).toBe(2), { timeout: 4000 });
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
  });

  it('uses a neutral placeholder while the first live session is starting', async () => {
    let answer!: () => void;
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door')], next_cursor: null }),
      'POST /cameras/cam01/live': ({ body }) => new Promise<Response>((resolve) => {
        answer = () => resolve(json(201, liveSession('cam01', (body as { session_id: string }).session_id)));
      }),
    });
    mount();
    await screen.findByText('Front door');
    const status = await screen.findByRole('status');
    expect(status).toHaveTextContent('Starting live view');
    expect(status.className).toContain('bg-neutral-900');
    expect(status.className).not.toContain('bg-black/75');
    expect(status.querySelector('[aria-hidden="true"]')).not.toBeNull();
    answer();
    await waitFor(() => expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1));
  });

  it('keeps the last decoded frame when a replacement live session fails', async () => {
    let starts = 0;
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door')], next_cursor: null }),
      'POST /cameras/cam01/live': ({ body }) => {
        starts++;
        if (starts > 1) return apiError(503, 'unavailable', 'Hub is unavailable.');
        return json(201, liveSession('cam01', (body as { session_id: string }).session_id));
      },
    });
    mount();
    await waitFor(() => expect(instances).toHaveLength(1));
    const video = document.querySelector('video')!;
    Object.defineProperty(video, 'paused', { value: false, configurable: true });
    act(() => video.dispatchEvent(new Event('playing')));
    act(() => instances[0]!.emit('hlsError', { fatal: true, type: 'networkError', details: 'manifestLoadError', response: { code: 404 } }));

    await waitFor(() => expect(starts).toBe(2), { timeout: 4000 });
    const status = await waitFor(() => {
      const message = screen.getAllByRole('status').find((element) => element.textContent?.includes('Hub is unavailable.'));
      expect(message).toBeDefined();
      return message!;
    });
    expect(document.querySelector('video')).toBe(video);
    expect(video).toBeVisible();
    expect(status.className).toContain('right-2');
    expect(status.className).not.toContain('inset-0');
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2);
  });

  it('does not retry a camera the user may not view', async () => {
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door')], next_cursor: null }),
      'POST /cameras/cam01/live': () => apiError(409, 'codec_unsupported', 'codec'),
    });
    mount();
    expect(await screen.findByText('This browser cannot play the camera codec.')).toBeInTheDocument();
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1);
  });
});

describe('camera page', () => {
  // The bar's span when the page opens at 18:00 UTC: two days before the day of its right edge, four hours ahead.
  const SPAN = spanEnding(presentEnd(Date.parse('2026-11-14T18:00:00Z')), 'UTC');
  const xAt = (iso: string) => ((Date.parse(iso) - SPAN.startMs) / (SPAN.endMs - SPAN.startMs)) * 1000;

  async function openCamera(coverage: unknown[]) {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-14T18:00:00Z'));
    window.location.hash = '#/camera/cam01';
    const hub = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras/cam01': () => json(200, camera('cam01', 'Front door')),
      'GET /cameras/cam01/coverage': () => json(200, { camera_id: 'cam01', intervals: coverage, next_cursor: null }),
      'GET /events': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
      'GET /exports': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
      'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
      'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
    });
    mount();
    const bar = await screen.findByTestId('coverage-bar');
    await waitFor(() => expect(hub.find('GET', '/cameras/cam01/coverage').length).toBeGreaterThan(0));
    vi.spyOn(bar, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 1000, top: 0, height: 36, right: 1000, bottom: 36, x: 0, y: 0, toJSON: () => ({}) });
    return { hub, bar };
  }

  it('asks for the coverage of the bar up to now and draws the gaps, the days before it included', async () => {
    const { hub, bar } = await openCamera([
      { start_utc: '2026-11-14T00:00:00Z', end_utc: '2026-11-14T06:00:00Z', state: 'recorded' },
      { start_utc: '2026-11-14T08:00:00Z', end_utc: '2026-11-14T18:00:00Z', state: 'recorded' },
    ]);
    const req = hub.find('GET', '/cameras/cam01/coverage')[0];
    expect(req).toBeDefined();
    await waitFor(() => expect(bar.querySelectorAll('[data-state]').length).toBe(5));
    const states = [...bar.querySelectorAll('[data-state]')].map((e) => e.getAttribute('data-state'));
    // Nothing is known of the day before the first recording, so it is a gap; the hatched future covers the end.
    expect(states).toEqual(['gap', 'recorded', 'gap', 'recorded', 'gap']);
    expect(screen.getByTestId('future')).toBeInTheDocument();
  });

  it('plays the archive through the playlist route when a time is clicked', async () => {
    const { bar } = await openCamera([{ start_utc: '2026-11-14T00:00:00Z', end_utc: '2026-11-14T18:00:00Z', state: 'recorded' }]);
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T06:00:00Z') });
    await waitFor(() =>
      expect(loaded).toContain('/api/v1/cameras/cam01/playlist?from=2026-11-14T06%3A00%3A00Z&to=2026-11-14T18%3A00%3A00Z'),
    );
    expect(screen.getByText('PLAYBACK')).toBeInTheDocument();
    expect(screen.getByTestId('position-label')).toHaveTextContent('2026-11-14 06:00:00');
    expect(screen.getByRole('button', { name: 'Go live' })).toBeEnabled();
  });

  it('shows the wall clock time of the frame, not playlist time, when the playlist has dates', async () => {
    const { bar } = await openCamera([]);
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T06:00:00Z') });
    await waitFor(() => expect(instances.length).toBeGreaterThan(0));
    const player = instances[instances.length - 1];
    if (player) player.playingDate = new Date('2026-11-14T09:30:00Z'); // 3.5 h later: a 30 min gap skipped
    const video = document.querySelector('video') as HTMLVideoElement;
    Object.defineProperty(video, 'currentTime', { value: 3600, configurable: true });
    fireEvent(video, new Event('timeupdate'));
    await waitFor(() => expect(screen.getByTestId('position-label')).toHaveTextContent('09:30:00'));
  });

  it('ignores a click in the future part of the bar', async () => {
    const { bar } = await openCamera([]);
    const before = loaded.length;
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T20:00:00Z') }); // after now
    expect(loaded.length).toBe(before);
    expect(screen.queryByText('PLAYBACK')).not.toBeInTheDocument();
  });

  it('jumps relative to the playing position and shows expired footage', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} });
    const { bar } = await openCamera([{ start_utc: '2026-11-14T00:00:00Z', end_utc: '2026-11-14T18:00:00Z', state: 'recorded' }]);
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T12:00:00Z') });
    await waitFor(() => expect(screen.getByText('PLAYBACK')).toBeInTheDocument());
    await user.selectOptions(screen.getByLabelText('Step'), '600');
    await user.click(screen.getByRole('button', { name: 'Forward 10min' }));
    await waitFor(() => expect(screen.getByTestId('position-label')).toHaveTextContent('12:10:00'));
    expect(loaded[loaded.length - 1]).toContain('from=2026-11-14T12%3A10%3A00Z');

    const player = instances[instances.length - 1];
    player?.emit('hlsError', { fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 410 } });
    expect(await screen.findByRole('alert')).toHaveTextContent('expired');

    await user.click(screen.getByRole('button', { name: 'Go live' }));
    await waitFor(() => expect(screen.getByText('LIVE')).toBeInTheDocument());
  });

  it('crosses midnight when jumping back from early morning', async () => {
    const user = userEvent.setup({ advanceTimers: () => {} });
    const { bar } = await openCamera([]);
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T00:14:24Z') });
    await waitFor(() => expect(screen.getByText('PLAYBACK')).toBeInTheDocument());
    await user.selectOptions(screen.getByLabelText('Step'), '3600');
    await user.click(screen.getByRole('button', { name: 'Back 1h' }));
    await waitFor(() => expect(screen.getByTestId('position-label')).toHaveTextContent('2026-11-13 23:14:24'));
    expect(screen.getByLabelText('Day')).toHaveValue('2026-11-13');
  });
});
