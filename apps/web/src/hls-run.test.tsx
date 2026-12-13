import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer, STALL_MS } from './components/HlsPlayer.tsx';
import { instances, resetHls } from './test/hls-mock.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const A = '/api/v1/cameras/cam01/playlist?from=2026-11-14T10:00:00Z&to=2026-11-14T11:00:00Z';
const LEVEL_LOADED = 'hlsLevelLoaded';
const MANIFEST = 'hlsManifestParsed';
const BUFFER_CODECS = 'hlsBufferCodecs';
const START = Date.parse('2026-11-14T10:00:00Z');
const NEXT = '2026-11-14T10:30:00Z';

/** A playlist of one run: the first segment at START, and an optional NEXT tag. */
function level(next: string | null, start = START) {
  const m3u8 = ['#EXTM3U', '#EXT-X-ENDLIST', ...(next ? [`#EXT-X-PICKET-NEXT:${next}`] : [])].join('\n');
  return { details: { fragments: [{ start: 0, duration: 600, programDateTime: start }], totalduration: 600, m3u8 } };
}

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

async function ready(view: ReturnType<typeof render>) {
  await vi.waitFor(() => expect(instances[0]).toBeDefined());
  return view.container.querySelector('video') as HTMLVideoElement;
}
const note = (c: HTMLElement) => c.querySelector('[role="note"]');

describe('run continuation', () => {
  it('starts the next run at the NEXT tag when the run ends', async () => {
    const onRunEnd = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onRunEnd={onRunEnd} />);
    const video = await ready(view);
    act(() => instances[0]!.emit(LEVEL_LOADED, level(NEXT)));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(onRunEnd).toHaveBeenCalledWith(Date.parse(NEXT));
  });

  it('does nothing at the end of a playlist without a NEXT tag', async () => {
    const onRunEnd = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onRunEnd={onRunEnd} />);
    const video = await ready(view);
    act(() => instances[0]!.emit(LEVEL_LOADED, level(null)));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(onRunEnd).not.toHaveBeenCalled();
  });

  it('does not loop when NEXT is not after the run start', async () => {
    const onRunEnd = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onRunEnd={onRunEnd} />);
    const video = await ready(view);
    act(() => instances[0]!.emit(LEVEL_LOADED, level(new Date(START).toISOString())));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    act(() => instances[0]!.emit(LEVEL_LOADED, level('2026-11-14T09:00:00Z')));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(onRunEnd).not.toHaveBeenCalled();
  });

  it('is not called for a live stream', async () => {
    const onRunEnd = vi.fn();
    const view = render(<HlsPlayer src={A} live controls={false} onRunEnd={onRunEnd} />);
    const video = await ready(view);
    act(() => instances[0]!.emit(LEVEL_LOADED, level(NEXT)));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    expect(onRunEnd).not.toHaveBeenCalled();
  });

  it('keeps the stall clock off across the hand-over', async () => {
    const onFailure = vi.fn();
    const onRunEnd = vi.fn();
    const view = render(<HlsPlayer src={A} controls={false} onFailure={onFailure} onRunEnd={onRunEnd} />);
    const video = await ready(view);
    vi.useFakeTimers();
    act(() => instances[0]!.emit(MANIFEST, {}));
    act(() => instances[0]!.emit(LEVEL_LOADED, level(NEXT)));
    act(() => {
      video.dispatchEvent(new Event('ended'));
    });
    act(() => vi.advanceTimersByTime(STALL_MS * 2));
    expect(onRunEnd).toHaveBeenCalledTimes(1);
    expect(onFailure).not.toHaveBeenCalled();
  });
});

describe('video-only run', () => {
  it('shows the no-audio note when the init segment declares video only', async () => {
    const view = render(<HlsPlayer src={A} controls={false} audioId="cam01" />);
    await ready(view);
    act(() => instances[0]!.emit(BUFFER_CODECS, { video: { codec: 'avc1' } }));
    expect(note(view.container)?.textContent).toBe('No audio in this stretch');
    expect(view.container.querySelector('button[aria-label="Sound"]')).toBeDisabled();
  });

  it('hides the note when the run has audio, in either form', async () => {
    const view = render(<HlsPlayer src={A} controls={false} audioId="cam01" />);
    await ready(view);
    act(() => instances[0]!.emit(BUFFER_CODECS, { video: { codec: 'avc1' }, audio: { codec: 'mp4a' } }));
    expect(note(view.container)).toBeNull();
    expect(view.container.querySelector('button[aria-label="Sound"]')).not.toBeDisabled();
    act(() => instances[0]!.emit(BUFFER_CODECS, { audiovideo: { codec: 'avc1,mp4a' } }));
    expect(note(view.container)).toBeNull();
  });

  it('forgets the answer when the source changes, until the new stream says', async () => {
    const view = render(<HlsPlayer src={A} controls={false} />);
    await ready(view);
    act(() => instances[0]!.emit(BUFFER_CODECS, { video: { codec: 'avc1' } }));
    expect(note(view.container)).not.toBeNull();
    view.rerender(<HlsPlayer src={A.replace('10:00', '12:00')} controls={false} />);
    expect(note(view.container)).toBeNull();
  });

  it('never shows the note on live video', async () => {
    const view = render(<HlsPlayer src={A} live controls={false} />);
    await ready(view);
    act(() => instances[0]!.emit(BUFFER_CODECS, { video: { codec: 'avc1' } }));
    expect(note(view.container)).toBeNull();
  });
});
