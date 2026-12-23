import { render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, camera, json, liveSession, stubHub } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  window.location.hash = '#/';
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** Cameras whose live session the page asked for. */
const started: string[] = [];

/** A viewer whose first camera allows recordings only, and whose second camera allows live too. */
function viewerHub() {
  started.length = 0;
  const archiveOnly = { ...camera('cam01', 'Front door'), actions: ['view_archive'] };
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles: ['viewer'] }),
    'GET /cameras': () => json(200, { cameras: [archiveOnly, camera('cam02', 'Garage')], next_cursor: null }),
    'GET /events': () => json(200, { events: [], next_cursor: null }),
    'POST /cameras/cam02/live': ({ body }: { body: unknown }) => {
      started.push('cam02');
      return json(201, liveSession('cam02', (body as { session_id: string }).session_id));
    },
    'POST /cameras/cam01/live': () => {
      started.push('cam01');
      return json(403, { error: 'forbidden' });
    },
    'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
  });
}

describe('Live grid for a recordings-only camera', () => {
  it('shows the capture badge and "Recordings only" in place of a player', async () => {
    const hub = viewerHub();
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    const link = await screen.findByRole('link', { name: 'Front door' });
    const tile = link.closest('li');
    expect(tile).not.toBeNull();
    const scope = within(tile!);
    expect(scope.getByText('Recordings only')).toBeInTheDocument();
    expect(tile!.querySelector('video')).toBeNull();
    expect(scope.getByText(/capturing/i)).toBeInTheDocument();
    expect(link).toHaveAttribute('href', '#/camera/cam01');
    await waitFor(() => expect(started).toEqual(['cam02']));
    const liveRequest = hub.find('POST', '/cameras/cam02/live')[0];
    expect(liveRequest?.body).toMatchObject({ profile_preference: 'sd' });
    expect(hub.calls.some((call) => call.path.endsWith('/upgrade'))).toBe(false);
  });

  it('keeps the player and no note on a camera the viewer may watch live', async () => {
    const hub = viewerHub();
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    const link = await screen.findByRole('link', { name: 'Garage' });
    const tile = link.closest('li')!;
    await waitFor(() => expect(tile.querySelector('video')).not.toBeNull());
    expect(within(tile).queryByText('Recordings only')).toBeNull();
    // Only the camera the viewer may watch live starts a live session.
    expect(started).toEqual(['cam02']);
    expect(hub.find('POST', '/cameras/cam02/live')[0]?.body).toMatchObject({ profile_preference: 'sd' });
    expect(hub.calls.some((call) => call.path.endsWith('/upgrade'))).toBe(false);
  });
});
