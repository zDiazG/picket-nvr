import { cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer } from './components/HlsPlayer.tsx';
import { FakeHls, instances, loaded as sources, resetHls } from './test/hls-mock.ts';

// With Media Source Extensions, hls.js is the first choice. The setup file provides the check hls.js makes.
vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const SRC = '/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:00Z';
const originalSupported = FakeHls.isSupported;

const videoOf = (container: HTMLElement) => container.querySelector('video') as HTMLVideoElement;

beforeEach(() => {
  resetHls();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  FakeHls.isSupported = originalSupported;
});

describe('with Media Source Extensions, hls.js comes before the browser HLS', () => {
  it('plays through hls.js and does not hand the stream to the browser', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const { container } = render(<HlsPlayer src={SRC} controls={false} />);
    await waitFor(() => expect(instances).toHaveLength(1));
    expect(sources).toContain(SRC);
    expect(videoOf(container).getAttribute('src')).toBeNull();
  });

  it('falls back to the browser HLS when hls.js reports no support', async () => {
    const isSupported = vi.fn(() => false);
    FakeHls.isSupported = isSupported;
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const { container } = render(<HlsPlayer src={SRC} controls={false} />);
    await waitFor(() => expect(videoOf(container).getAttribute('src')).toBe(SRC));
    expect(isSupported).toHaveBeenCalled();
    expect(instances).toHaveLength(0);
  });
});
