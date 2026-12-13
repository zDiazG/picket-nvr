import { cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer } from './components/HlsPlayer.tsx';
import { instances, loaded as sources, resetHls } from './test/hls-mock.ts';

// Counts how often the hls.js module is loaded: it must not load where the browser plays HLS itself.
const loaded = vi.hoisted(() => ({ count: 0 }));
vi.mock('hls.js', async () => {
  loaded.count++;
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const SRC = '/api/v1/cameras/cam01/index.m3u8';

beforeEach(() => {
  resetHls();
  loaded.count = 0;
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('hls.js is loaded on demand', () => {
  it('uses the browser HLS and never loads hls.js when the browser plays it', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const { container } = render(<HlsPlayer src={SRC} controls={false} />);
    const video = container.querySelector('video') as HTMLVideoElement;
    await waitFor(() => expect(video.getAttribute('src')).toBe(SRC));
    expect(loaded.count).toBe(0);
    expect(instances).toHaveLength(0);
  });

  it('loads hls.js only when the browser has no HLS of its own', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('');
    render(<HlsPlayer src={SRC} controls={false} />);
    await waitFor(() => expect(instances).toHaveLength(1));
    expect(loaded.count).toBe(1);
    expect(sources).toContain(SRC);
  });
});
