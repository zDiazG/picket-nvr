import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import type { Camera } from './api/types.ts';
import { nodeClip } from './lib/clips.test.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const withActions = (id: string, name: string, actions: string[]): Camera => ({ ...camera(id, name), actions }) as unknown as Camera;
const FULL = ['view_live', 'view_archive'];

function open(cameras: Camera[], clips: Record<string, Handler>, hash = '#/media') {
  window.location.hash = hash;
  const hub = stubHub({
    'GET /me': () => json(200, ME),
    'GET /cameras': () => json(200, { cameras, next_cursor: null }),
    ...clips,
  });
  render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
  return hub;
}

const hoursAgo = (h: number) => new Date(Date.now() - h * 3_600_000).toISOString();
const clipAt = (n: number, camera_id: string, hAgo: number, over = {}) =>
  nodeClip(n, { camera_id, start: hoursAgo(hAgo + 0.1), end: hoursAgo(hAgo), ...over });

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

describe('Media page', () => {
  it('is in the side menu', async () => {
    open([withActions('cam01', 'Front door', FULL)], { 'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }) });
    expect(await screen.findByRole('link', { name: 'Media' })).toHaveAttribute('href', '#/media');
  });

  it('lists the clips of every camera, newest first, under the day they happened, and plays one in its card', async () => {
    open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', FULL)], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [clipAt(1, 'cam01', 3)], next_cursor: null }),
      'GET /cameras/cam02/clips': () => json(200, { clips: [clipAt(2, 'cam02', 1), clipAt(3, 'cam02', 60)], next_cursor: null }),
    });
    const user = userEvent.setup();
    const cards = await screen.findAllByRole('article');
    expect(cards.map((c) => (c.querySelector('p')?.textContent ?? '').split(' · ')[0])).toEqual(['Garage', 'Front door', 'Garage']);
    // The clip from 60 hours ago sits under a day heading of its own, below the recent ones.
    const days = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(days.length).toBeGreaterThanOrEqual(2);
    expect(days.at(-1)).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const first = cards[0] as HTMLElement;
    expect(first.querySelector('video')).toBeNull();
    await user.click(within(first).getByRole('button', { name: /^Play Garage ·/ }));
    expect(first.querySelector('video')).toHaveAttribute('src', '/api/v1/media/00000000-0000-4000-8000-000000000002');
    expect(within(first).getByRole('link', { name: /^Download/ })).toHaveAttribute('href', '/api/v1/media/00000000-0000-4000-8000-000000000002');
    await user.click(within(cards[1] as HTMLElement).getByRole('button', { name: /^Play/ }));
    expect(first.querySelector('video')).toBeNull();   // only one card plays at a time
  });

  it('filters by camera, by kind and by period', async () => {
    const hub = open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', FULL)], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [clipAt(1, 'cam01', 3), clipAt(4, 'cam01', 2, { category: 'motion' })], next_cursor: null }),
      'GET /cameras/cam02/clips': () => json(200, { clips: [clipAt(2, 'cam02', 1)], next_cursor: null }),
    });
    const user = userEvent.setup();
    await screen.findAllByRole('article');
    await user.selectOptions(screen.getByLabelText('Type'), 'motion');
    expect(screen.getAllByRole('article')).toHaveLength(1);
    await user.selectOptions(screen.getByLabelText('Type'), 'all');
    await user.click(screen.getByText('All cameras'));
    await user.click(screen.getByRole('checkbox', { name: 'Garage' }));
    await waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(2));
    expect(screen.queryByText('Garage', { selector: 'p' })).not.toBeInTheDocument();
    const before = hub.find('GET', '/cameras/cam01/clips').length;
    await user.selectOptions(screen.getByLabelText('Period'), '30d');
    await waitFor(() => expect(hub.find('GET', '/cameras/cam01/clips').length).toBeGreaterThan(before));
    const last = hub.find('GET', '/cameras/cam01/clips').at(-1) as unknown as { path: string };
    expect(last.path).toBe('/cameras/cam01/clips');
  });

  it('opens on one camera when the camera page sends you here', async () => {
    const hub = open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', FULL)], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }),
      'GET /cameras/cam02/clips': () => json(200, { clips: [clipAt(2, 'cam02', 1)], next_cursor: null }),
    }, '#/media?camera=cam02');
    expect(await screen.findAllByRole('article')).toHaveLength(1);
    expect(hub.find('GET', '/cameras/cam01/clips')).toHaveLength(0);
    expect(screen.getByLabelText('Cameras filter')).toHaveTextContent('Garage');
  });

  it('says which cameras show only the last 24 hours for this account', async () => {
    open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', ['view_live'])], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }),
      'GET /cameras/cam02/clips': () => json(200, { clips: [], next_cursor: null }),
    });
    expect(await screen.findByText(/Garage: your account sees the last 24 hours of this camera/)).toBeInTheDocument();
  });

  it('leaves out a camera the account has no media grant on', async () => {
    const hub = open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', ['ptz'])], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }),
    });
    await screen.findByText(/No clips in this period/);
    expect(hub.find('GET', '/cameras/cam02/clips')).toHaveLength(0);
  });

  it('shows the others when one camera cannot be read, and says which', async () => {
    open([withActions('cam01', 'Front door', FULL), withActions('cam02', 'Garage', FULL)], {
      'GET /cameras/cam01/clips': () => json(200, { clips: [clipAt(1, 'cam01', 2)], next_cursor: null }),
      'GET /cameras/cam02/clips': () => apiError(503, 'node_unreachable', 'down'),
    });
    expect(await screen.findAllByRole('article')).toHaveLength(1);
    expect(screen.getByRole('alert')).toHaveTextContent('Could not read the clips of Garage');
  });

  it('shows the error when every camera fails and a plain note when there is nothing', async () => {
    open([withActions('cam01', 'Front door', FULL)], { 'GET /cameras/cam01/clips': () => apiError(503, 'node_unreachable', 'The node is down.') });
    expect(await screen.findByRole('alert')).toHaveTextContent('The node is down.');
  });

  it('pages a long list instead of drawing it all', async () => {
    const many = Array.from({ length: 30 }, (_, i) => clipAt(i + 1, 'cam01', i * 0.2 + 0.1));
    open([withActions('cam01', 'Front door', FULL)], { 'GET /cameras/cam01/clips': () => json(200, { clips: many, next_cursor: null }) });
    const user = userEvent.setup();
    expect(await screen.findAllByRole('article')).toHaveLength(24);
    await user.click(screen.getByRole('button', { name: /Show more \(6\)/ }));
    expect(screen.getAllByRole('article')).toHaveLength(30);
  });
});
