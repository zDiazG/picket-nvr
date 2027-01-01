import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer, playlistOffset } from './components/HlsPlayer.tsx';
import { configs, instances, resetHls } from './test/hls-mock.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const PLAYLIST = '/api/v1/cameras/cam01/playlist?from=2026-11-14T10:09:30Z&to=2026-11-14T11:00:00Z';
const LEVEL_LOADED = 'hlsLevelLoaded';
const ERROR = 'hlsError';
/** The playlist's first segment starts at 10:05:00 UTC and the playlist lasts 600 s. */
const levelAt = (firstAt: number | null) => ({ details: { fragments: [{ start: 0, duration: 600, programDateTime: firstAt }], totalduration: 600 } });
const at = (iso: string) => Date.parse(iso);

function mount(seekAt?: number) {
  const view = render(<HlsPlayer src={PLAYLIST} controls={false} seekAt={seekAt} />);
  const video = view.container.querySelector('video') as HTMLVideoElement;
  // jsdom has no media pipeline; a plain property stands in for the position it would hold.
  Object.defineProperty(video, 'currentTime', { configurable: true, writable: true, value: 0 });
  return video;
}

beforeEach(() => {
  resetHls();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/** Waits until the player has loaded hls.js and created instance n (the import is asynchronous). */
async function hlsReady(n = 0) {
  await vi.waitFor(() => expect(instances[n]).toBeDefined());
}

describe('archive playback starts at the requested instant', () => {
  it('seeks to the requested wall clock once the playlist has loaded', async () => {
    const video = mount(at('2026-11-14T10:09:30Z'));
    await hlsReady();
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(at('2026-11-14T10:05:00Z'))));
    // 10:09:30 is 270 s into a playlist that starts at 10:05:00.
    expect(video.currentTime).toBe(270);
  });

  it('keeps the playlist start when the playlist carries no program date time', async () => {
    const video = mount(at('2026-11-14T10:09:30Z'));
    await hlsReady();
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(null)));
    expect(video.currentTime).toBe(0);
  });

  it('seeks on a later level when the first one has no program date time', async () => {
    const video = mount(at('2026-11-14T10:09:30Z'));
    await hlsReady();
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(null)));
    expect(video.currentTime).toBe(0);
    // The first level gave no time to seek by, so the seek has not happened yet and a later level still does it.
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(at('2026-11-14T10:05:00Z'))));
    expect(video.currentTime).toBe(270);
  });

  it('leaves the start alone on a live or unrequested player and sends no fixed start position', async () => {
    const video = mount();
    await hlsReady();
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(at('2026-11-14T10:05:00Z'))));
    expect(video.currentTime).toBe(0);
    expect(configs[0]).not.toHaveProperty('startPosition');
  });

  it('after a rebuild resumes at the last wall time it reported, not at the first request', async () => {
    vi.useFakeTimers();
    const video = mount(at('2026-11-14T10:09:30Z'));
    await hlsReady();
    act(() => instances[0]!.emit(LEVEL_LOADED, levelAt(at('2026-11-14T10:05:00Z'))));
    expect(video.currentTime).toBe(270);

    // The viewer has moved on to 10:12:00; the player then reports that position.
    instances[0]!.playingDate = new Date('2026-11-14T10:12:00Z');
    act(() => {
      video.dispatchEvent(new Event('timeupdate'));
    });

    // A network failure rebuilds the player after the backoff.
    act(() => instances[0]!.emit(ERROR, { fatal: true, type: 'networkError', details: 'manifestLoadError' }));
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    await hlsReady(1);
    expect(instances).toHaveLength(2);
    video.currentTime = 0;
    act(() => instances[1]!.emit(LEVEL_LOADED, levelAt(at('2026-11-14T10:05:00Z'))));
    // 10:12:00 is 420 s into the same playlist.
    expect(video.currentTime).toBe(420);
  });
});

describe('playlist time from the wall clock', () => {
  const ms = (iso: string) => Date.parse(iso);
  // Three fragments with a 25 min hole in the wall clock: playlist time has no hole.
  const gapped = [
    { start: 0, duration: 300, programDateTime: ms('2026-11-14T10:00:00Z') },
    { start: 300, duration: 300, programDateTime: ms('2026-11-14T10:05:00Z') },
    { start: 600, duration: 300, programDateTime: ms('2026-11-14T10:30:00Z') },
  ];

  it('maps an instant after a wall clock gap to the fragment that holds it', () => {
    // 10:31:00 is 60 s into the fragment that starts at 10:30:00, which starts at playlist 600 s.
    expect(playlistOffset(gapped, ms('2026-11-14T10:31:00Z'))).toBe(660);
  });

  it('does not count the gap: the offset differs from the wall clock distance to the first fragment', () => {
    // A first-fragment formula would give 1860 s, past the 900 s playlist.
    const wallDistance = (ms('2026-11-14T10:31:00Z') - gapped[0]!.programDateTime) / 1000;
    expect(wallDistance).toBe(1860);
    expect(playlistOffset(gapped, ms('2026-11-14T10:31:00Z'))).toBe(660);
  });

  it('clamps an instant inside a gap to the end of the fragment before it', () => {
    // 10:20:00 falls in the hole: the last fragment before it ends at 10:10:00 in wall time.
    expect(playlistOffset(gapped, ms('2026-11-14T10:20:00Z'))).toBe(600);
  });

  it('starts at the first fragment when the instant is before the playlist', () => {
    expect(playlistOffset(gapped, ms('2026-11-14T09:00:00Z'))).toBe(0);
  });

  it('returns null without program date times', () => {
    expect(playlistOffset([{ start: 0, duration: 300, programDateTime: null }], ms('2026-11-14T10:00:00Z'))).toBeNull();
  });

  it('seeks a player through the gap to the playlist offset', async () => {
    const video = mount(ms('2026-11-14T10:31:00Z'));
    await hlsReady();
    act(() =>
      instances[0]!.emit(LEVEL_LOADED, { details: { fragments: gapped, totalduration: 900 } }),
    );
    expect(video.currentTime).toBe(660);
  });
});

