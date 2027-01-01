import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { CoverageBar } from './components/CoverageBar.tsx';
import { loaded, resetHls } from './test/hls-mock.ts';
import { useRetained, type Resource } from './lib/resource.ts';
import { presentEnd, spanEnding } from './lib/window.ts';
import { ME, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

// The bar is spied so the render count of the page is visible: CameraPage renders CoverageBar on every render.
vi.mock('./components/CoverageBar.tsx', async (importOriginal) => {
  const mod = await importOriginal<typeof import('./components/CoverageBar.tsx')>();
  return { ...mod, CoverageBar: vi.fn(mod.CoverageBar) };
});

const NOW = '2026-11-14T18:00:00Z';
const SPAN = spanEnding(presentEnd(Date.parse(NOW)), 'UTC');
/** The x position (of 1000 px) of a moment on the bar, as the bar reads it. */
const xAt = (iso: string) => ((Date.parse(iso) - SPAN.startMs) / (SPAN.endMs - SPAN.startMs)) * 1000;
const notYet = () => apiError(501, 'not_implemented', 'Not implemented yet.');
const RECORDED = [{ start_utc: '2026-11-14T00:00:00Z', end_utc: '2026-11-14T18:00:00Z', state: 'recorded' }];
/** A manual clip file inside the last day, so the recent list has a row to keep. */
const CLIP = {
  clip_id: 'clip-1', camera_id: 'cam01', category: 'manual', start: '2026-11-14T17:00:00Z', end: '2026-11-14T17:01:00Z',
  actual_profile: 'main', part_index: null, recorded_by: { kind: 'system', name: null },
};

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** Opens the camera page at NOW with a fake clock that moves only when a test advances it. */
/** The camera name of each recent clip row: the name is its own line, so the list is searched, not the page. */
const clipNames = () => within(screen.getByRole('list', { name: 'Clips' })).getAllByText('Front door');

async function openCamera(routes: Record<string, Handler> = {}) {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(new Date(NOW));
  window.location.hash = '#/camera/cam01';
  const hub = stubHub({
    'GET /me': () => json(200, ME),
    'GET /cameras/cam01': () => json(200, camera('cam01', 'Front door')),
    'GET /cameras/cam01/coverage': () => json(200, { camera_id: 'cam01', intervals: RECORDED, next_cursor: null }),
    'GET /cameras/cam01/clips': () => json(200, { camera_id: 'cam01', clips: [], next_cursor: null }),
    'GET /events': notYet,
    'GET /exports': notYet,
    'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
    ...routes,
  });
  render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
  const bar = await screen.findByTestId('coverage-bar');
  await waitFor(() => expect(hub.find('GET', '/cameras/cam01/capture')).toHaveLength(1));
  // Let the effects of the first answers run (their intervals start) before a test moves the clock.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  vi.spyOn(bar, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 1000, top: 0, height: 27, right: 1000, bottom: 27, x: 0, y: 0, toJSON: () => ({}) });
  return { hub, bar };
}

/** Requests the page sends to each source, by path. */
function counts(hub: ReturnType<typeof stubHub>) {
  return {
    coverage: hub.find('GET', '/cameras/cam01/coverage').length,
    events: hub.find('GET', '/events').length,
    exports: hub.find('GET', '/exports').length,
    clips: hub.find('GET', '/cameras/cam01/clips').length,
    capture: hub.find('GET', '/cameras/cam01/capture').length,
  };
}

describe('camera page requests', () => {
  it('a page open for two minutes asks each source once a minute, not on every move of the bar', async () => {
    const { hub } = await openCamera();
    const before = counts(hub);
    // The bar's edge moves every 30 seconds while following; the requests must not.
    // A minute per step: a poll's state update renders (and its request starts) when its act ends.
    for (let minute = 0; minute < 2; minute++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
    }
    const after = counts(hub);
    // The hub answers 501 for events and exports: each was asked once, then remembered for the session.
    expect({
      coverage: after.coverage - before.coverage,
      events: after.events - before.events,
      exports: after.exports - before.exports,
      clips: after.clips - before.clips,
      capture: after.capture - before.capture,
    }).toEqual({ coverage: 2, events: 0, exports: 0, clips: 2, capture: 0 });
  });

  it('keeps the recent clip row on screen through a refresh', async () => {
    const { hub } = await openCamera({
      'GET /cameras/cam01/clips': () => json(200, { camera_id: 'cam01', clips: [CLIP], next_cursor: null }),
    });
    await waitFor(() => expect(clipNames().length).toBeGreaterThan(0));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    // One load when the page opens and one refresh after a minute.
    expect(hub.find('GET', '/cameras/cam01/clips').length).toBe(2);
    expect(clipNames().length).toBeGreaterThan(0);
    expect(screen.queryByText(/loading/i)).toBeNull();
  });

  it('keeps today\'s clips in the recent list when the bar is pinned to yesterday', async () => {
    let lastTo = '';
    const { hub } = await openCamera({
      'GET /cameras/cam01/clips': ({ url }) => {
        // Answers the clips that overlap the requested range, as the hub does.
        const from = Date.parse(url.searchParams.get('from') ?? '');
        const to = Date.parse(url.searchParams.get('to') ?? '');
        lastTo = url.searchParams.get('to') ?? '';
        const hit = [CLIP].filter((c) => Date.parse(c.end) > from && Date.parse(c.start) < to);
        return json(200, { camera_id: 'cam01', clips: hit, next_cursor: null });
      },
    });
    await waitFor(() => expect(clipNames().length).toBeGreaterThan(0));
    // Pin the bar to yesterday: today's clip must stay in the recent list.
    fireEvent.click(screen.getByRole('button', { name: 'Earlier by a day' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(hub.find('GET', '/cameras/cam01/clips').length).toBeGreaterThanOrEqual(1);
    expect(lastTo).toBe('2026-11-15T00:00:00Z');
    expect(clipNames().length).toBeGreaterThan(0);
  });

  it('a burst of position updates inside one second does not render the page again', async () => {
    const { bar } = await openCamera();
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T10:00:00Z') });
    await waitFor(() => expect(screen.getByText('PLAYBACK')).toBeInTheDocument());
    const video = document.querySelector('video') as HTMLVideoElement;
    // jsdom has no media pipeline; a plain property stands in for the playback position.
    Object.defineProperty(video, 'currentTime', { configurable: true, writable: true, value: 0 });

    const renders = vi.mocked(CoverageBar).mock.calls.length;
    act(() => {
      for (let i = 1; i <= 50; i++) {
        video.currentTime = i * 0.02;   // fifty updates across the first second
        video.dispatchEvent(new Event('timeupdate'));
      }
    });
    expect(vi.mocked(CoverageBar).mock.calls.length - renders).toBeLessThanOrEqual(1);
    expect(loaded.length).toBeGreaterThan(0);
  });
});

describe('useRetained', () => {
  it('keeps the last ready answer while a newer request loads, and shows failures at once', () => {
    const ready: Resource<number[]> = { status: 'ready', data: [1, 2] };
    const { result, rerender } = renderHook(({ res }: { res: Resource<number[]> }) => useRetained(res), {
      // The annotation on `ready` narrows to the ready variant; widen it so rerender accepts other states.
      initialProps: { res: ready as Resource<number[]> },
    });
    const loading: Resource<number[]> = { status: 'loading' };
    const failed: Resource<number[]> = { status: 'error', message: 'down' };
    rerender({ res: loading });
    expect(result.current).toEqual(ready);
    rerender({ res: failed });
    expect(result.current).toEqual(failed);
  });

  it('shows loading when nothing was ready before', () => {
    const { result } = renderHook(() => useRetained<number[]>({ status: 'loading' }));
    expect(result.current).toEqual({ status: 'loading' });
  });
});
