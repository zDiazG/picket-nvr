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
    // The camera name is the first line of the title; the time is its own line after it.
    expect(cards.map((c) => c.querySelector('p span')?.textContent)).toEqual(['Garage', 'Front door', 'Garage']);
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
    expect(await screen.findByRole('alert')).toHaveTextContent('The storage node cannot be reached right now. Nothing was changed.');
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

describe('Media page, 24/7 recording', () => {
  const hourAgoStart = () => {
    const now = Date.now();
    return new Date(now - (now % 3_600_000) - 3_600_000);
  };
  const coverage = () => {
    const h = hourAgoStart();
    return json(200, {
      camera_id: 'cam01',
      intervals: [{ start_utc: h.toISOString(), end_utc: new Date(h.getTime() + 47 * 60_000).toISOString(), state: 'recorded', media_ids: ['00000000-0000-4000-8000-0000000000aa'] }],
      next_cursor: null,
    });
  };
  const routes = {
    'GET /cameras/cam01/clips': () => json(200, { clips: [clipAt(1, 'cam01', 0.2)], next_cursor: null }),
    'GET /cameras/cam01/coverage': coverage,
  };

  it('shows 24/7 hours below the day clips by default, marked as 24/7 and SD, and plays an hour as a playlist', async () => {
    open([withActions('cam01', 'Front door', FULL)], routes);
    const user = userEvent.setup();
    const strip = await screen.findByText(/24\/7 recording · 1 h/);
    const cards = await screen.findAllByRole('article');
    expect(cards.map((c) => c.getAttribute('data-kind'))).toEqual(['manual', 'continuous']);
    const hour = cards[1] as HTMLElement;
    expect(within(hour).getByTestId('badge-247')).toHaveTextContent('24/7 · SD');
    expect(within(hour).getByText(/· SD · 24\/7$/)).toBeInTheDocument();
    expect(within(hour).getByText('47 min · 24/7 recording')).toBeInTheDocument();
    await user.click(strip);
    await user.click(within(hour).getByRole('button', { name: /^Play/ }));
    expect(hour.querySelector('video')).not.toBeNull();
    expect(within(hour).queryByRole('link', { name: /^Download/ })).toBeNull();
  });

  it('hides the hours with the toggle, remembers it, and shows only them with the type filter', async () => {
    open([withActions('cam01', 'Front door', FULL)], routes);
    const user = userEvent.setup();
    await screen.findByText(/24\/7 recording · 1 h/);
    await user.click(screen.getByRole('checkbox', { name: 'Show 24/7' }));
    expect(screen.queryByText(/24\/7 recording · 1 h/)).toBeNull();
    expect(localStorage.getItem('picket.media.show247')).toBe('off');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Type' }), 'continuous');
    const cards = await screen.findAllByRole('article');
    expect(cards.map((c) => c.getAttribute('data-kind'))).toEqual(['continuous']);
  });

  it('links an hour to its start on the camera page, and a manual clip has no such link', async () => {
    open([withActions('cam01', 'Front door', FULL)], routes);
    const cards = await screen.findAllByRole('article');
    const hour = cards[1] as HTMLElement;
    const heading = hour.querySelector('p[title]')?.getAttribute('title');
    expect(heading).toBeTruthy();
    const link = within(hour).getByRole('link', { name: `Open ${heading} in the camera timeline` });
    expect(link).toHaveTextContent('Open in timeline');
    const href = link.getAttribute('href') ?? '';
    expect(href).toContain('#/camera/cam01?at=');
    expect(new URLSearchParams(href.split('?')[1]).get('at')).toBe(hourAgoStart().toISOString());
    expect(within(cards[0] as HTMLElement).queryByRole('link', { name: /in the camera timeline$/ })).toBeNull();
    expect(within(cards[0] as HTMLElement).queryByText('Open in timeline')).toBeNull();
  });

  it('asks no coverage for a camera with only the live grant', async () => {
    const hub = open([withActions('cam01', 'Front door', ['view_live'])], routes);
    await screen.findAllByRole('article');
    expect(hub.find('GET', '/cameras/cam01/coverage')).toHaveLength(0);
    expect(screen.queryByText(/24\/7 recording · /)).toBeNull();
  });

  it('puts the hours in a tab of their own in the tab layout', async () => {
    localStorage.setItem('picket.dev.continuousLayout', 'tab');
    open([withActions('cam01', 'Front door', FULL)], routes);
    const user = userEvent.setup();
    let cards = await screen.findAllByRole('article');
    expect(cards.map((c) => c.getAttribute('data-kind'))).toEqual(['manual']);
    expect(screen.queryByRole('checkbox', { name: 'Show 24/7' })).toBeNull();
    await user.click(screen.getByRole('tab', { name: '24/7' }));
    cards = await screen.findAllByRole('article');
    expect(cards.map((c) => c.getAttribute('data-kind'))).toEqual(['continuous']);
  });
});
