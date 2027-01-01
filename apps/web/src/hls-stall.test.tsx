import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer, STALL_MS } from './components/HlsPlayer.tsx';
import { instances, loaded, resetHls } from './test/hls-mock.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const A = '/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:00Z&to=2026-11-14T11:00:00Z';
const B = '/api/v1/cameras/cam01/playlist?from=2026-11-14T12:00:00Z&to=2026-11-14T13:00:00Z';
const MANIFEST = 'hlsManifestParsed';
const ERROR = 'hlsError';
const bufferAppendNoProgress = { type: 'mediaError', details: 'bufferAppendNoProgress', fatal: false };

beforeEach(() => {
  resetHls();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function hlsReady(n = 0) {
  await vi.waitFor(() => expect(instances[n]).toBeDefined());
}
const status = (container: HTMLElement) => container.querySelector('[role="status"]')?.textContent ?? null;

describe('archive stall', () => {
  it('fails after STALL_MS without a frame, and destroys hls.js', async () => {
    const onFailure = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => vi.advanceTimersByTime(STALL_MS - 1));
    expect(onFailure).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(1));
    expect(onFailure).toHaveBeenCalledWith(expect.objectContaining({ stalled: true, httpStatus: null }));
    expect(instances[0]!.destroy).toHaveBeenCalled();
    expect(status(view.container)).toBe('Stream unavailable');
  });

  it('does not stall on many non-fatal append errors before the timer runs out', async () => {
    const onFailure = vi.fn();
    render(<HlsPlayer src={A} controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    // The working 24/7 playlist logs about 70 of these before it plays; the count alone must not fail it.
    for (let i = 0; i < 70; i++) {
      act(() => instances[0]!.emit(ERROR, bufferAppendNoProgress));
      act(() => vi.advanceTimersByTime(200));
    }
    expect(onFailure).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(STALL_MS));
    expect(onFailure).toHaveBeenCalledTimes(1);
  });

  it('a frame that plays before the timer runs out clears the stall', async () => {
    const onFailure = vi.fn();
    const video = render(<HlsPlayer src={A} controls={false} onFailure={onFailure} />).container.querySelector('video') as HTMLVideoElement;
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => vi.advanceTimersByTime(STALL_MS / 2));
    act(() => {
      video.dispatchEvent(new Event('playing'));
    });
    act(() => vi.advanceTimersByTime(STALL_MS * 4));
    expect(onFailure).not.toHaveBeenCalled();
    expect(instances[0]!.destroy).not.toHaveBeenCalled();
  });

  it('a live stream is never failed by this timer', async () => {
    const onFailure = vi.fn();
    render(<HlsPlayer src={A} live controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => vi.advanceTimersByTime(STALL_MS * 4));
    expect(onFailure).not.toHaveBeenCalled();
  });
});

describe('source change without reload', () => {
  it('destroys the old hls.js instance, clears a failed state and requests the new playlist', async () => {
    const onFailure = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => vi.advanceTimersByTime(STALL_MS));
    expect(status(view.container)).toBe('Stream unavailable');
    vi.useRealTimers();

    view.rerender(<HlsPlayer src={B} controls={false} onFailure={onFailure} />);
    expect(instances[0]!.destroy).toHaveBeenCalled();
    await hlsReady(1);
    expect(instances).toHaveLength(2);
    expect(loaded).toContain(B);
    expect(status(view.container)).toBe('Loading');
  });

  it('the old playlist timer does not fail the new one', async () => {
    const onFailure = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => vi.advanceTimersByTime(STALL_MS / 2));
    vi.useRealTimers();
    view.rerender(<HlsPlayer src={B} controls={false} onFailure={onFailure} />);
    await hlsReady(1);
    vi.useFakeTimers();
    act(() => vi.advanceTimersByTime(STALL_MS * 2));
    expect(onFailure).not.toHaveBeenCalled();
  });
});

describe('live frame status', () => {
  it('keeps the neutral placeholder while the first live playlist is still loading', async () => {
    const onFailure = vi.fn();
    const view = render(<HlsPlayer src={A} live controls={false} onFailure={onFailure} />);
    await hlsReady();
    vi.useFakeTimers();
    act(() => vi.advanceTimersByTime(STALL_MS * 4));
    expect(onFailure).not.toHaveBeenCalled();
    expect(screen.getByRole('status')).toHaveTextContent('Loading');
    expect(screen.getByRole('status').className).toContain('inset-0');
    expect(screen.getByRole('status').className).toContain('bg-neutral-900');
    expect(view.container.querySelector('video')).toBeVisible();
  });

  it('keeps the last frame visible and moves reconnect status to a small corner indicator', async () => {
    const view = render(<HlsPlayer src={A} live controls={false} />);
    await hlsReady();
    const video = view.container.querySelector('video')!;
    Object.defineProperty(video, 'paused', { value: false, configurable: true });
    act(() => video.dispatchEvent(new Event('playing')));
    act(() => video.dispatchEvent(new Event('waiting')));

    const indicator = screen.getByRole('status');
    expect(indicator).toHaveTextContent('Loading');
    expect(indicator.className).toContain('right-2');
    expect(indicator.className).not.toContain('inset-0');
    expect(video).toBeVisible();
  });
});
