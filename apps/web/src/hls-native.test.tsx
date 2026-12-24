import { act, cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer } from './components/HlsPlayer.tsx';
import { instances, resetHls } from './test/hls-mock.ts';

// Without Media Source Extensions hls.js cannot play. This file never loads it on purpose: the
// count of module loads stays at zero, so the check is exact.
const loaded = vi.hoisted(() => ({ count: 0 }));
vi.mock('hls.js', async () => {
  loaded.count++;
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const SRC = '/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:00Z';

beforeEach(() => {
  resetHls();
  // Remove the setup file's stand-in: no Media Source Extensions at all.
  delete (window as { ManagedMediaSource?: unknown }).ManagedMediaSource;
  loaded.count = 0;
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('without Media Source Extensions, hls.js is never loaded', () => {
  it('uses the browser HLS', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const { container } = render(<HlsPlayer src={SRC} controls={false} />);
    await waitFor(() => expect((container.querySelector('video') as HTMLVideoElement).getAttribute('src')).toBe(SRC));
    expect(loaded.count).toBe(0);
    expect(instances).toHaveLength(0);
  });

  it('marks native live playback ready after the first playing event', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const onStartupSettled = vi.fn();
    const { container } = render(<HlsPlayer src="/api/v1/live-sessions/id/sd/index.m3u8" live onStartupSettled={onStartupSettled} />);
    const video = container.querySelector('video')!;
    await waitFor(() => expect(video.getAttribute('src')).toBe('/api/v1/live-sessions/id/sd/index.m3u8'));
    act(() => video.dispatchEvent(new Event('playing')));
    expect(onStartupSettled).toHaveBeenCalledTimes(1);
  });

  it('reports the player as unavailable when the browser has no HLS either', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('');
    const onFailure = vi.fn();
    render(<HlsPlayer src={SRC} controls={false} onFailure={onFailure} />);
    await waitFor(() => expect(onFailure).toHaveBeenCalledTimes(1));
    expect(loaded.count).toBe(0);
  });

  it('does not fall back to HLS for an MSE-only HD stream', async () => {
    const onFailure = vi.fn();
    const { container } = render(<HlsPlayer src="/api/v1/live-sessions/id/hd/live.mp4" live mseOnly onFailure={onFailure} />);
    await waitFor(() => expect(onFailure).toHaveBeenCalledTimes(1));
    expect(loaded.count).toBe(0);
    expect(instances).toHaveLength(0);
    expect((container.querySelector('video') as HTMLVideoElement).getAttribute('src')).toBeNull();
  });
});
