import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setCsrfToken } from './api/client.ts';
import { LiveView } from './components/LiveView.tsx';
import { apiError, json, liveSession, stubHub } from './test/hub.ts';

const mse = vi.hoisted(() => ({
  starts: [] as Array<{ url: string; onFail: (playing: boolean) => void; onStartupSettled?: () => void; canAutoSeek?: () => boolean }>,
  crossfade: vi.fn().mockResolvedValue(undefined),
}));

vi.mock('./lib/mse.ts', () => ({
  mseSupported: () => true,
  startMse: (_video: HTMLVideoElement, url: string, handlers: { onFail: (playing: boolean) => void; onStartupSettled?: () => void; canAutoSeek?: () => boolean }) => {
    mse.starts.push({ url, onFail: handlers.onFail, onStartupSettled: handlers.onStartupSettled, canAutoSeek: handlers.canAutoSeek });
    return () => undefined;
  },
}));
vi.mock('./lib/liveAudio.ts', () => ({ crossfadeLiveAudio: mse.crossfade }));
vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

beforeEach(() => {
  mse.starts.length = 0;
  setCsrfToken('csrf-token-abcdefghijklmnopqrstuvwxyz0123');
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setCsrfToken(null);
});

function routes(upgrade: (calls: number) => Response) {
  let upgradeCalls = 0;
  const hub = stubHub({
    'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
    'POST /live-sessions/*/upgrade': () => upgrade(++upgradeCalls),
    'DELETE /live-sessions/*': () => new Response(null, { status: 204 }),
  });
  return { hub, get upgradeCalls() { return upgradeCalls; } };
}

function readyUpgrade() {
  return json(200, {
    hd_state: 'ready', retry_after_ms: 0, hd_path: '/api/v1/live-sessions/session-1/hd',
    hd_playlist_path: null, hd_reason: null, source: 'storage', degraded_reason: null,
  });
}

function addTimeline(video: HTMLVideoElement, currentTime: number, end: number) {
  let time = currentTime;
  let seekWrites = 0;
  Object.defineProperty(video, 'currentTime', {
    configurable: true,
    get: () => time,
    set: (value: number) => { time = value; seekWrites++; },
  });
  Object.defineProperty(video, 'readyState', { configurable: true, value: HTMLMediaElement.HAVE_CURRENT_DATA });
  Object.defineProperty(video, 'buffered', {
    configurable: true,
    value: { length: 1, start: () => 0, end: () => end },
  });
  return { get seekWrites() { return seekWrites; } };
}

async function flushEffects() {
  await act(async () => {
    for (let i = 0; i < 8; i++) await Promise.resolve();
  });
}

describe('focused live profile recovery', () => {
  it('aligns independent HD and SD timelines before handing off', async () => {
    const { hub } = routes(() => readyUpgrade());
    const view = render(<LiveView cameraId="cam01" profilePreference="auto" />);
    await waitFor(() => expect(mse.starts.some((s) => s.url.includes('/hd/live.mp4'))).toBe(true));
    const videos = view.container.querySelectorAll('video');
    const sd = videos[0]!;
    const hd = videos[1]!;
    addTimeline(sd, 9, 10);
    const hdTimeline = addTimeline(hd, 0.5, 3);

    act(() => hd.dispatchEvent(new Event('playing')));
    expect(hd.currentTime).toBe(0.5);
    expect(view.container.querySelector('[data-visible-profile]')).toHaveAttribute('data-visible-profile', 'sd');
    const sdStream = mse.starts.find((stream) => stream.url.endsWith('/sd/live.mp4'))!;
    act(() => sdStream.onStartupSettled?.());
    act(() => hd.dispatchEvent(new Event('playing')));
    expect(hd.currentTime).toBe(2);
    const hdStream = mse.starts.find((stream) => stream.url.includes('/hd/live.mp4'))!;
    expect(hdStream.canAutoSeek?.()).toBe(false);
    expect(screen.getByRole('status', { name: /standard quality/ })).toBeInTheDocument();
    act(() => hd.dispatchEvent(new Event('playing')));
    await waitFor(() => expect(screen.getByRole('status', { name: /HD is live/ })).toBeInTheDocument());
    expect(hdTimeline.seekWrites).toBe(1);
    expect(hdStream.canAutoSeek?.()).toBe(true);
    expect(hub.calls.filter((call) => call.method === 'POST' && call.path.endsWith('/upgrade'))).toHaveLength(1);
  });

  it('hands off after three seconds if the independent timelines cannot align', async () => {
    vi.useFakeTimers();
    routes(() => readyUpgrade());
    const view = render(<LiveView cameraId="cam01" profilePreference="auto" />);
    await flushEffects();
    const videos = view.container.querySelectorAll('video');
    const sd = videos[0]!;
    const hd = videos[1]!;
    addTimeline(sd, 0, 10);
    addTimeline(hd, 0, 3);
    const sdStream = mse.starts.find((stream) => stream.url.endsWith('/sd/live.mp4'))!;
    act(() => sdStream.onStartupSettled?.());
    act(() => hd.dispatchEvent(new Event('playing')));
    expect(hd.currentTime).toBe(0);
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    act(() => hd.dispatchEvent(new Event('playing')));
    await act(async () => { await vi.advanceTimersByTimeAsync(150); });
    expect(screen.getByRole('status', { name: /HD is live/ })).toBeInTheDocument();
  });

  it('stops polling after a profile-pinned conflict and shows the hub reason', async () => {
    vi.useFakeTimers();
    const { hub } = routes(() => apiError(409, 'profile_pinned', 'This session is pinned to SD.'));
    render(<LiveView cameraId="cam01" profilePreference="auto" />);
    await flushEffects();
    expect(hub.calls.filter((call) => call.method === 'POST' && call.path.endsWith('/upgrade'))).toHaveLength(1);
    expect(screen.getByRole('status', { name: /This session is pinned to SD/ })).toBeInTheDocument();

    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await flushEffects();
    expect(hub.calls.filter((call) => call.method === 'POST' && call.path.endsWith('/upgrade'))).toHaveLength(1);
  });

  it('opens an auto session after a cached grid session pinned to SD', async () => {
    const preferences = new Map<string, string>();
    const hub = stubHub({
      'POST /cameras/cam01/live': ({ body }) => {
        const request = body as { session_id: string; profile_preference: string };
        preferences.set(request.session_id, request.profile_preference);
        return json(201, {
          ...liveSession('cam01', request.session_id),
          profile_preference: request.profile_preference,
          hd_state: 'unavailable',
        });
      },
      'POST /live-sessions/*/upgrade': ({ url }) => {
        const sessionId = url.pathname.split('/').at(-2)!;
        return preferences.get(sessionId) === 'sd'
          ? apiError(409, 'profile_pinned', 'This session is pinned to SD.')
          : readyUpgrade();
      },
      'DELETE /live-sessions/*': () => new Response(null, { status: 204 }),
    });
    const grid = render(<LiveView cameraId="cam01" profilePreference="sd" />);
    await waitFor(() => expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(1));
    grid.unmount();

    render(<LiveView cameraId="cam01" profilePreference="auto" />);
    await waitFor(() => expect(hub.find('POST', '/cameras/cam01/live')).toHaveLength(2));
    await waitFor(() => expect(mse.starts.some((stream) => stream.url.includes('/hd/live.mp4'))).toBe(true));
    expect(hub.find('POST', '/cameras/cam01/live').map((call) => (call.body as { profile_preference: string }).profile_preference)).toEqual(['sd', 'auto']);
    expect(hub.calls.filter((call) => call.method === 'POST' && call.path.endsWith('/upgrade'))).toHaveLength(1);
  });

  it('retries HD after a failure at ten seconds and backs off after another unavailable response', async () => {
    vi.useFakeTimers();
    let upgrades = 0;
    const { hub } = routes(() => {
      upgrades++;
      return upgrades === 1 ? readyUpgrade() : json(200, {
        hd_state: 'unavailable', retry_after_ms: 0, hd_path: '/api/v1/live-sessions/session-1/hd',
        hd_playlist_path: null, hd_reason: 'camera_hd_down', source: 'storage', degraded_reason: null,
      });
    });
    render(<LiveView cameraId="cam01" profilePreference="auto" />);
    await flushEffects();
    expect(upgrades).toBe(1);
    const hdStream = mse.starts.find((stream) => stream.url.includes('/hd/live.mp4'))!;
    act(() => hdStream.onFail(false));

    await act(async () => { await vi.advanceTimersByTimeAsync(9_999); });
    await flushEffects();
    expect(upgrades).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    await flushEffects();
    expect(upgrades).toBe(2);

    await act(async () => { await vi.advanceTimersByTimeAsync(19_999); });
    await flushEffects();
    expect(upgrades).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    await flushEffects();
    expect(upgrades).toBe(3);
    await act(async () => { await vi.advanceTimersByTimeAsync(39_999); });
    await flushEffects();
    expect(upgrades).toBe(3);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    await flushEffects();
    expect(upgrades).toBe(4);
    await act(async () => { await vi.advanceTimersByTimeAsync(59_999); });
    await flushEffects();
    expect(upgrades).toBe(4);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    await flushEffects();
    expect(upgrades).toBe(5);
    expect(hub.calls.filter((call) => call.method === 'POST' && call.path.endsWith('/upgrade'))).toHaveLength(5);
  });
});
