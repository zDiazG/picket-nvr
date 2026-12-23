import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { audioCodec, avcCodec, mseSupported, startMse } from './mse.ts';

/** An initial segment: a box header, then an avcC box with profile 0x64, compatibility 0x00 and level 0x1f. */
const INIT = Uint8Array.from([
  0, 0, 0, 12, 0x66, 0x74, 0x79, 0x70, 0, 0, 0, 0,
  0, 0, 0, 15, 0x61, 0x76, 0x63, 0x43, 1, 0x64, 0x00, 0x1f, 0xff, 0xe1, 0,
]);

describe('avcCodec', () => {
  it('reads the codec string from the avcC box', () => {
    expect(avcCodec(INIT)).toBe('avc1.64001f');
  });

  it('is null for a stream without avcC (another codec)', () => {
    expect(avcCodec(Uint8Array.from([0, 0, 0, 8, 0x66, 0x74, 0x79, 0x70, 1, 2, 3, 4, 5, 6, 7, 8]))).toBeNull();
  });
});

class FakeBuffer extends EventTarget {
  mode = '';
  updating = false;
  appended: Uint8Array[] = [];
  appendDelayMs = 0;
  appendBuffer(data: Uint8Array) {
    this.appended.push(data);
    observeAppend?.(data);
    this.updating = true;
    const finish = () => {
      this.updating = false;
      this.dispatchEvent(new Event('updateend'));
    };
    if (this.appendDelayMs) setTimeout(finish, this.appendDelayMs);
    else queueMicrotask(finish);
  }
  remove() {}
}

let buffer: FakeBuffer;
let types: string[];
let observeAppend: ((data: Uint8Array) => void) | null;
class FakeSource extends EventTarget {
  static isTypeSupported = (t: string) => {
    types.push(t);
    return !t.includes('unsupported');
  };
  constructor() {
    super();
    queueMicrotask(() => this.dispatchEvent(new Event('sourceopen')));
  }
  addSourceBuffer() {
    return buffer;
  }
}

function streamOf(chunks: Uint8Array[], end: 'close' | 'hang' = 'close') {
  let at = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      const next = chunks[at++];
      if (next) controller.enqueue(next);
      else if (end === 'close') controller.close();
      else return new Promise(() => {});
    },
  });
}

function video() {
  const el = document.createElement('video');
  vi.spyOn(el, 'load').mockImplementation(() => {});
  return el;
}

beforeEach(() => {
  buffer = new FakeBuffer();
  types = [];
  observeAppend = null;
  vi.stubGlobal('MediaSource', FakeSource);
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:live', revokeObjectURL: () => {} }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('startMse', () => {
  it('is supported when the browser has Media Source Extensions', () => {
    expect(mseSupported()).toBe(true);
  });

  it('plays the stream: the codec comes from the initial segment, even when it arrives in pieces, and data is appended in order', async () => {
    const fragment = Uint8Array.from([9, 9, 9]);
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body: streamOf([INIT.slice(0, 10), INIT.slice(10), fragment], 'hang') })));
    const onReady = vi.fn();
    const stop = startMse(video(), '/live.mp4', { onReady, onFail: vi.fn() });
    await vi.waitFor(() => expect(buffer.appended.length).toBe(2));
    expect(types).toEqual(['video/mp4; codecs="avc1.64001f"']);
    expect(buffer.mode).toBe('sequence');
    expect(Array.from(buffer.appended[0] ?? [])).toEqual(Array.from(INIT));
    expect(Array.from(buffer.appended[1] ?? [])).toEqual([9, 9, 9]);
    expect(onReady).toHaveBeenCalledTimes(1);
    stop();
  });

  it('fails when the hub refuses the stream, so the player falls back to HLS', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, body: null })));
    const onFail = vi.fn();
    startMse(video(), '/live.mp4', { onReady: vi.fn(), onFail });
    await vi.waitFor(() => expect(onFail).toHaveBeenCalledWith(false));
  });

  it('fails when the browser cannot play the codec', async () => {
    const odd = Uint8Array.from([...INIT]);
    vi.stubGlobal('MediaSource', Object.assign(class extends FakeSource {}, { isTypeSupported: () => false }));
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body: streamOf([odd], 'hang') })));
    const onFail = vi.fn();
    startMse(video(), '/live.mp4', { onReady: vi.fn(), onFail });
    await vi.waitFor(() => expect(onFail).toHaveBeenCalledWith(false));
  });

  it('fails when the stream ends, and says whether it had started playing', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body: streamOf([INIT]) })));
    const onFail = vi.fn();
    startMse(video(), '/live.mp4', { onReady: vi.fn(), onFail });
    await vi.waitFor(() => expect(onFail).toHaveBeenCalledTimes(1));
    expect(onFail).toHaveBeenCalledWith(false);
  });

  it('stops quietly: no failure is reported after stop', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body: streamOf([INIT], 'hang') })));
    const onFail = vi.fn();
    const stop = startMse(video(), '/live.mp4', { onReady: vi.fn(), onFail });
    await vi.waitFor(() => expect(buffer.appended.length).toBe(1));
    stop();
    await new Promise((r) => setTimeout(r, 20));
    expect(onFail).not.toHaveBeenCalled();
  });

  it.each([0.5, 2, 4])('catches up once after a split %.1f second startup burst', async (seconds) => {
    const el = video();
    let bufferedEnd = 0;
    let currentTime = 0;
    let seekWrites = 0;
    Object.defineProperty(el, 'currentTime', {
      configurable: true,
      get: () => currentTime,
      set: (value: number) => { currentTime = value; seekWrites++; },
    });
    Object.defineProperty(el, 'buffered', {
      configurable: true,
      get: () => ({ length: bufferedEnd > 0 ? 1 : 0, start: () => 0, end: () => bufferedEnd }),
    });
    observeAppend = (data) => {
      if (data.length < INIT.length) bufferedEnd += data.length * 0.5;
    };
    const fragments = Array.from({ length: Math.round(seconds / 0.5) }, () => Uint8Array.of(1));
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body: streamOf([INIT, ...fragments], 'hang') })));
    const onStartupSettled = vi.fn();
    const stop = startMse(el, '/live.mp4', {
      onReady: () => el.dispatchEvent(new Event('playing')),
      onFail: vi.fn(),
      onStartupSettled,
    });
    await vi.waitFor(() => expect(onStartupSettled).toHaveBeenCalledTimes(1), { timeout: 1000 });
    expect(seekWrites).toBe(seconds > 1.5 ? 1 : 0);
    expect(bufferedEnd - currentTime).toBeLessThanOrEqual(1.2);
    stop();
  });

  it('settles startup after the cap when fragments keep arriving without a quiet gap', async () => {
    let at = 0;
    const chunks = [INIT, ...Array.from({ length: 20 }, () => Uint8Array.of(1))];
    const body = new ReadableStream<Uint8Array>({
      async pull(controller) {
        await new Promise((resolve) => setTimeout(resolve, 80));
        const next = chunks[at++];
        if (next) controller.enqueue(next);
        else controller.close();
      },
    });
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body })));
    const el = video();
    const onStartupSettled = vi.fn();
    const start = performance.now();
    const stop = startMse(el, '/live.mp4', {
      onReady: () => el.dispatchEvent(new Event('playing')),
      onFail: vi.fn(),
      onStartupSettled,
    });
    await vi.waitFor(() => expect(onStartupSettled).toHaveBeenCalledTimes(1), { timeout: 1250 });
    expect(performance.now() - start).toBeLessThan(1200);
    stop();
  });

  it.each([
    { profile: 'SD', canAutoSeek: true, expectedSeeks: 1 },
    { profile: 'HD during handoff', canAutoSeek: false, expectedSeeks: 0 },
  ])('settles a dense cached GOP for $profile without reconnecting', async ({ canAutoSeek, expectedSeeks }) => {
    let at = 0;
    const fragment = Uint8Array.of(1);
    const chunks = [INIT, ...Array.from({ length: 250 }, () => fragment), ...Array.from({ length: 20 }, () => fragment)];
    const body = new ReadableStream<Uint8Array>({
      async pull(controller) {
        if (at >= chunks.length) return new Promise(() => {});
        if (at > 250) await new Promise((resolve) => setTimeout(resolve, 16));
        controller.enqueue(chunks[at++]!);
      },
    });
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, body })));
    buffer.appendDelayMs = 3;
    const el = video();
    let bufferedEnd = 0;
    let currentTime = 0;
    let seekWrites = 0;
    Object.defineProperty(el, 'currentTime', {
      configurable: true,
      get: () => currentTime,
      set: (value: number) => { currentTime = value; seekWrites++; },
    });
    Object.defineProperty(el, 'buffered', {
      configurable: true,
      get: () => ({ length: bufferedEnd > 0 ? 1 : 0, start: () => 0, end: () => bufferedEnd }),
    });
    observeAppend = (data) => {
      if (data[0] === 1) bufferedEnd += data.length / 62;
    };
    const onFail = vi.fn();
    const onStartupSettled = vi.fn();
    const start = performance.now();
    const stop = startMse(el, '/live.mp4', {
      onReady: () => el.dispatchEvent(new Event('playing')),
      onFail,
      onStartupSettled,
      canAutoSeek: () => canAutoSeek,
    });
    await vi.waitFor(() => expect(onStartupSettled).toHaveBeenCalledTimes(1), { timeout: 1000 });
    expect(performance.now() - start).toBeLessThan(900);
    expect(onFail).not.toHaveBeenCalled();
    expect(buffer.appended.length).toBeLessThan(25);
    expect(seekWrites).toBe(expectedSeeks);
    if (canAutoSeek) expect(bufferedEnd - currentTime).toBeLessThanOrEqual(1.2);
    stop();
  });
});

describe('audio in the live stream', () => {
  it('names the AAC codec only when the initial segment has an audio track', () => {
    const withAudio = new Uint8Array([0, 0, 0, 0, 0x6d, 0x70, 0x34, 0x61, 0, 0]);
    const videoOnly = new Uint8Array([0, 0, 0, 0, 0x61, 0x76, 0x63, 0x31, 0, 0]);
    expect(audioCodec(withAudio)).toBe('mp4a.40.2');
    expect(audioCodec(videoOnly)).toBeNull();
  });
});
