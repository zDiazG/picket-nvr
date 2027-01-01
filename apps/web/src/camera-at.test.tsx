import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { loaded, resetHls, instances } from './test/hls-mock.ts';
import { ME, apiError, camera, json, stubHub } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const PAST_A = '2026-12-12T17:50:00Z';
const PAST_B = '2026-12-12T21:00:00Z';

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

function hub(actions?: string[]) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
    'GET /cameras/cam01': () => json(200, { ...camera('cam01', 'Front door'), ...(actions ? { actions } : {}) }),
    'GET /cameras': () => json(200, { cameras: [{ ...camera('cam01', 'Front door'), ...(actions ? { actions } : {}) }], next_cursor: null }),
    'GET /cameras/cam01/coverage': () => json(200, { camera_id: 'cam01', intervals: [], next_cursor: null }),
    'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }),
    'GET /cameras/cam01/playlist': () => apiError(404, 'no_footage', 'none'),
    'GET /events': () => json(200, { events: [], next_cursor: null }),
    'GET /exports': () => json(200, { jobs: [], next_cursor: null }),
    'POST /cameras/cam01/live': () => json(201, {}),
    'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
  });
}

function mount(hash: string) {
  window.location.hash = hash;
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

describe('camera page opened with ?at=', () => {
  it('starts no live session for the moment it opens', async () => {
    const h = hub();
    mount(`#/camera/cam01?at=${PAST_A}`);
    await screen.findByRole('heading', { name: 'Front door' });
    // Give the open its turn, then check that the page never asked for live.
    await waitFor(() => expect(loaded.some((u) => u.includes('playlist'))).toBe(true));
    expect(h.find('POST', '/cameras/cam01/live')).toHaveLength(0);
  });

  it('sends the camera and the moment to the event form', async () => {
    hub(['view_live', 'view_archive', 'review']);
    mount(`#/camera/cam01?at=${PAST_A}`);
    await waitFor(() => expect(loaded.some((u) => u.includes('playlist'))).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: 'Mark event' }));
    expect(await screen.findByRole('form', { name: 'New event' })).toBeInTheDocument();
    expect(screen.getByLabelText('Start')).toHaveValue('2026-12-12T17:50');
  });

  it('offers no event button without the review grant', async () => {
    hub();
    mount(`#/camera/cam01?at=${PAST_A}`);
    await screen.findByRole('heading', { name: 'Front door' });
    expect(screen.queryByRole('button', { name: 'Mark event' })).toBeNull();
  });

  it('re-seeks to a new ?at= in the address bar without a reload', async () => {
    const h = hub();
    mount(`#/camera/cam01?at=${PAST_A}`);
    await screen.findByRole('heading', { name: 'Front door' });
    await waitFor(() => expect(loaded.some((u) => u.includes(encodeURIComponent('2026-12-12T17:50:00Z')) || u.includes('2026-12-12T17:50'))).toBe(true));
    const before = instances.length;
    window.location.hash = `#/camera/cam01?at=${PAST_B}`;
    await waitFor(() => expect(loaded.some((u) => u.includes('2026-12-12T21%3A00') || u.includes('2026-12-12T21:00'))).toBe(true));
    // The heading is the same page: the app did not reload or navigate away.
    expect(screen.getByRole('heading', { name: 'Front door' })).toBeInTheDocument();
    expect(instances.length).toBeGreaterThan(before);
    expect(h.find('POST', '/cameras/cam01/live')).toHaveLength(0);
  });
});

describe('the 501 memo', () => {
  it('asks the hub for events once per session and answers the rest at once', async () => {
    const h = stubHub({
      'GET /events': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
    });
    const { listEvents, forgetNotBuilt } = await import('./api/client.ts');
    forgetNotBuilt();
    await expect(listEvents({})).rejects.toMatchObject({ status: 501 });
    await expect(listEvents({})).rejects.toMatchObject({ status: 501 });
    expect(h.find('GET', '/events')).toHaveLength(1);
    forgetNotBuilt();
    await expect(listEvents({})).rejects.toMatchObject({ status: 501 });
    expect(h.find('GET', '/events')).toHaveLength(2);
  });
});
