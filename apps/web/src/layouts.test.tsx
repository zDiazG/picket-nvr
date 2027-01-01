import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, apiError, camera, json, liveSession, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** The account layout, as the hub answers it; the other user settings stay unset. */
const settings = (layout: string) => ({
  'GET /me/settings': () => json(200, { theme: null, scale: null, density: null, layout }),
});

function hubFor(layout: string, extra: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, ME),
    ...settings(layout),
    'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door'), camera('cam02', 'Garage')], next_cursor: null }),
    'GET /cameras/cam01': () => json(200, camera('cam01', 'Front door')),
    'GET /cameras/cam01/coverage': () => json(200, { camera_id: 'cam01', intervals: [], next_cursor: null }),
    'GET /cameras/cam01/clips': () => json(200, { camera_id: 'cam01', clips: [], next_cursor: null }),
    'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
    'GET /events': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
    'GET /exports': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
    'POST /cameras/cam01/live': () => json(201, liveSession('cam01', 'session-1')),
    'POST /cameras/cam02/live': () => json(201, liveSession('cam02', 'session-2')),
    'DELETE /live-sessions/session-1': () => new Response(null, { status: 204 }),
    'DELETE /live-sessions/session-2': () => new Response(null, { status: 204 }),
    ...extra,
  });
}

function mountAt(hash: string) {
  window.location.hash = hash;
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

describe('live wall layouts', () => {
  it('classic has no Focus button and no focus attribute on the list', async () => {
    hubFor('classic');
    mountAt('#/');
    const list = await screen.findByRole('list', { name: 'Cameras' });
    expect(list).not.toHaveAttribute('data-focus-wall');
    expect(screen.queryByRole('button', { name: /large/ })).toBeNull();
  });

  it('workspace makes the first camera large; Focus promotes another without a new live session', async () => {
    const user = userEvent.setup();
    const hub = hubFor('workspace');
    mountAt('#/');
    const list = await screen.findByRole('list', { name: 'Cameras' });
    expect(list).toHaveAttribute('data-focus-wall');
    const front = screen.getByRole('link', { name: 'Front door' }).closest('li')!;
    const garage = screen.getByRole('link', { name: 'Garage' }).closest('li')!;
    expect(front).toHaveAttribute('data-focused');
    expect(garage).not.toHaveAttribute('data-focused');
    await waitFor(() => expect(hub.find('POST', '/cameras/cam02/live')).toHaveLength(1));
    expect(hub.find('POST', '/cameras/cam01/live')[0]?.body).toMatchObject({ profile_preference: 'sd' });
    expect(hub.find('POST', '/cameras/cam02/live')[0]?.body).toMatchObject({ profile_preference: 'sd' });
    expect(hub.calls.some((call) => call.path.endsWith('/upgrade'))).toBe(false);

    await user.click(within(garage).getByRole('button', { name: 'Show Garage large' }));
    expect(garage).toHaveAttribute('data-focused');
    expect(front).not.toHaveAttribute('data-focused');
    expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1);
    expect(hub.find('POST', '/cameras/cam02/live')).toHaveLength(1);
  });
});

describe('camera page layouts', () => {
  it('wall: Escape hides the overlay controls, and the page starts with them shown', async () => {
    const user = userEvent.setup();
    hubFor('wall');
    mountAt('#/camera/cam01');
    const page = await waitForWall();
    expect(page).toHaveAttribute('data-controls', 'shown');
    await user.click(screen.getByRole('heading', { name: 'Front door' }));
    await user.keyboard('{Escape}');
    expect(page).toHaveAttribute('data-controls', 'hidden');
  });

  it('wall: Escape closes the clips and PTZ drawer first and keeps the controls shown', async () => {
    const user = userEvent.setup();
    hubFor('wall');
    mountAt('#/camera/cam01');
    const page = await waitForWall();
    await user.click(screen.getByRole('button', { name: 'Clips and PTZ' }));
    expect(page).toHaveAttribute('data-panels', 'open');
    await user.keyboard('{Escape}');
    expect(page).not.toHaveAttribute('data-panels');
    expect(page).toHaveAttribute('data-controls', 'shown');
  });

  it('workspace: the side panel collapses to a rail, and the choice is kept for the user', async () => {
    const user = userEvent.setup();
    hubFor('workspace');
    const first = mountAt('#/camera/cam01');
    const toggle = await screen.findByRole('button', { name: 'Show or hide the camera panels' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById('cam-side')).not.toHaveAttribute('hidden');
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(document.getElementById('cam-side')).toHaveAttribute('hidden');
    expect(localStorage.getItem(`picket.camera.side.${ME.id}`)).toBe('closed');
    first.unmount();
    mountAt('#/camera/cam01');
    const again = await screen.findByRole('button', { name: 'Show or hide the camera panels' });
    expect(again).toHaveAttribute('aria-expanded', 'false');
    await user.click(again);
    expect(again).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById('cam-side')).not.toHaveAttribute('hidden');
  });

  it('workspace: arrow keys move between the panel tabs and move focus with them', async () => {
    const user = userEvent.setup();
    hubFor('workspace');
    mountAt('#/camera/cam01');
    const tabs = await screen.findAllByRole('tab');
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    tabs[0]!.focus();
    await user.keyboard('{ArrowRight}');
    expect(tabs[1]).toHaveAttribute('aria-selected', 'true');
    expect(tabs[1]).toHaveFocus();
    expect(tabs[0]).toHaveAttribute('tabindex', '-1');
    await user.keyboard('{End}');
    expect(tabs[tabs.length - 1]).toHaveAttribute('aria-selected', 'true');
  });
});

async function waitForWall(): Promise<HTMLElement> {
  await screen.findByRole('heading', { name: 'Front door' });
  const page = document.querySelector('.wall-camera') as HTMLElement | null;
  expect(page).not.toBeNull();
  return page!;
}

describe('side menu setting', () => {
  it('is disabled with a hint in the workspace layout, and enabled in classic', async () => {
    hubFor('workspace');
    mountAt('#/settings/appearance');
    const rail = await screen.findByRole('radio', { name: /Icons only/ });
    expect(rail).toBeDisabled();
    expect(screen.getByText(/Not used in the workspace layout/)).toBeInTheDocument();
  });

  it('on a phone is off for the drawer, whatever the account layout, because the phone draws classic', async () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q === '(max-width: 639px)', media: q, addEventListener() {}, removeEventListener() {} }));
    hubFor('workspace');
    mountAt('#/settings/appearance');
    const rail = await screen.findByRole('radio', { name: /Icons only/ });
    expect(rail).toBeDisabled();
    expect(screen.getByText(/The menu is a drawer below 1024 px/)).toBeInTheDocument();
    expect(screen.queryByText(/Not used in the workspace layout/)).toBeNull();
  });

  it('stays editable in classic', async () => {
    hubFor('classic');
    mountAt('#/settings/appearance');
    const rail = await screen.findByRole('radio', { name: /Icons only/ });
    expect(rail).toBeEnabled();
    expect(screen.queryByText(/Not used in the workspace layout/)).toBeNull();
  });
});
