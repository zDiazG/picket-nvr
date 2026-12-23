import { LIVE_EDGE_SECONDS } from './liveAlignment.ts';

/**
 * Live video a fraction of a second behind the camera, with Media Source Extensions.
 *
 * HLS cuts a segment at a keyframe and the cameras send one every few seconds, so an HLS picture
 * is always seconds behind. The hub also serves the node's fragments as they arrive; they are
 * appended here as they come and the player stays close to the live edge. The hub starts each
 * viewer on a keyframe, so nothing here looks into the video.
 */

/** Wanted distance behind the newest buffered frame, and how far behind triggers a jump. */
const STARTUP_CATCHUP_SECONDS = 1.5;
const JUMP_SECONDS = 3;
const STARTUP_RATE_WINDOW_MS = 100;
const STARTUP_REALTIME_MAX_RATE = 2.5;
const STARTUP_MAX_WAIT_MS = 1000;
/** Buffer kept behind the playhead. */
const KEEP_SECONDS = 6;
const MAX_HEADER_BYTES = 256 * 1024;
const MAX_QUEUED_BYTES = 32 * 1024 * 1024;

export function mseSupported(): boolean {
  return typeof MediaSource !== 'undefined' && typeof ReadableStream !== 'undefined' && typeof fetch === 'function';
}

const hex = (n: number | undefined) => (n ?? 0).toString(16).padStart(2, '0');

/** The `avc1.PPCCLL` codec string from the avcC box of an initial segment, or null for another codec. */
export function avcCodec(init: Uint8Array): string | null {
  for (let i = 4; i + 8 <= init.length; i++) {
    if (init[i] === 0x61 && init[i + 1] === 0x76 && init[i + 2] === 0x63 && init[i + 3] === 0x43) {
      return `avc1.${hex(init[i + 5])}${hex(init[i + 6])}${hex(init[i + 7])}`;
    }
  }
  return null;
}

/** The AAC codec string when the initial segment carries an audio track (an `mp4a` sample entry), else null. */
export function audioCodec(init: Uint8Array): string | null {
  for (let i = 4; i + 4 <= init.length; i++) {
    if (init[i] === 0x6d && init[i + 1] === 0x70 && init[i + 2] === 0x34 && init[i + 3] === 0x61) return 'mp4a.40.2';
  }
  return null;
}

export interface MseHandlers {
  /** The first data is queued; the caller starts playback. */
  onReady: () => void;
  /** The stream cannot be played or has ended. `playing` tells whether it had started. */
  onFail: (playing: boolean) => void;
  /** The first buffered burst is complete and startup positioning has been considered. */
  onStartupSettled?: () => void;
  /** Return false while another component owns startup and drift seeks. */
  canAutoSeek?: () => boolean;
}

/** Plays `url` in `video`. Returns a function that stops it and frees the element. */
export function startMse(video: HTMLVideoElement, url: string, handlers: MseHandlers): () => void {
  const ctl = new AbortController();
  let stopped = false;
  let preservingFrame = false;
  let playing = false;
  let startupSettled = false;
  let startupStartedAt = 0;
  let startupWindowAt = 0;
  let startupWindowEnd: number | null = null;
  let startupTimer: ReturnType<typeof setInterval> | undefined;
  let timer: ReturnType<typeof setInterval> | undefined;
  let objectUrl: string | null = null;

  const fail = () => {
    if (stopped) return;
    stop(playing);
    handlers.onFail(playing);
  };

  function stop(preserveFrame = false) {
    if (!stopped) {
      stopped = true;
      clearInterval(timer);
      clearInterval(startupTimer);
      ctl.abort();
    }
    if (preserveFrame && playing) {
      preservingFrame = true;
      return;
    }
    if (preservingFrame || objectUrl) {
      video.removeAttribute('src');
      video.load();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = null;
      preservingFrame = false;
    }
  }

  void (async () => {
    try {
      const res = await fetch(url, { credentials: 'same-origin', signal: ctl.signal, cache: 'no-store' });
      if (!res.ok || !res.body) return fail();
      const reader = res.body.getReader();

      // The first bytes hold the initial segment, which names the codec.
      let head = new Uint8Array(0);
      let codec: string | null = null;
      while (codec === null) {
        const { done, value } = await reader.read();
        if (done || !value) return fail();
        const joined = new Uint8Array(head.length + value.length);
        joined.set(head);
        joined.set(value, head.length);
        head = joined;
        codec = avcCodec(head);
        if (codec === null && head.length > MAX_HEADER_BYTES) return fail();
      }
      // The source buffer must name every track it will receive: video, and the sound when the
      // stream has it. A buffer that names only the video drops the sound without an error.
      const sound = audioCodec(head);
      const videoOnly = `video/mp4; codecs="${codec}"`;
      const withSound = sound ? `video/mp4; codecs="${codec},${sound}"` : null;
      const type = withSound && MediaSource.isTypeSupported(withSound) ? withSound : videoOnly;
      if (!MediaSource.isTypeSupported(type)) return fail();

      const source = new MediaSource();
      objectUrl = URL.createObjectURL(source);
      video.src = objectUrl;
      await new Promise<void>((resolve) => source.addEventListener('sourceopen', () => resolve(), { once: true }));
      if (stopped) return;
      const buffer = source.addSourceBuffer(type);
      buffer.mode = 'sequence';   // the fragments carry the camera's clock; play them back to back

      const queue: Uint8Array[] = [head];
      let queuedBytes = head.byteLength;
      let pendingTrim = false;
      const latestBufferedEnd = () => video.buffered.length ? video.buffered.end(video.buffered.length - 1) : null;
      const pump = () => {
        if (stopped || buffer.updating) return;
        maybeSettleStartup();
        if (queue.length) {
          const next = queue.length === 1
            ? queue[0]!
            : (() => {
              const joined = new Uint8Array(queuedBytes);
              let offset = 0;
              for (const chunk of queue) {
                joined.set(chunk, offset);
                offset += chunk.byteLength;
              }
              return joined;
            })();
          queue.length = 0;
          queuedBytes = 0;
          try {
            buffer.appendBuffer(next as BufferSource);
          } catch {
            fail();
          }
        } else if (pendingTrim && video.buffered.length) {
          pendingTrim = false;
          const keepFrom = video.currentTime - KEEP_SECONDS;
          const start = video.buffered.start(0);
          if (keepFrom > start + 1) {
            try {
              buffer.remove(start, keepFrom);
            } catch {
              // The buffer may be closing; the next pass tries again.
            }
          }
        }
      };
      const settleStartup = () => {
        if (startupSettled || !playing) return;
        startupSettled = true;
        clearInterval(startupTimer);
        if (video.buffered.length && (handlers.canAutoSeek?.() ?? true)) {
          const end = video.buffered.end(video.buffered.length - 1);
          if (end - video.currentTime > STARTUP_CATCHUP_SECONDS) video.currentTime = end - LIVE_EDGE_SECONDS;
        }
        handlers.onStartupSettled?.();
      };
      const maybeSettleStartup = () => {
        if (startupSettled || !playing) return;
        const now = performance.now();
        const maxWaitElapsed = now - startupStartedAt >= STARTUP_MAX_WAIT_MS;
        if (maxWaitElapsed) {
          if (!buffer.updating) settleStartup();
          return;
        }
        if (buffer.updating || queue.length) return;
        if (queue.length) return;
        const end = latestBufferedEnd();
        if (end === null) return;
        if (startupWindowEnd === null) {
          startupWindowAt = now;
          startupWindowEnd = end;
          return;
        }
        const elapsed = now - startupWindowAt;
        if (elapsed < STARTUP_RATE_WINDOW_MS) return;
        const growthRate = (end - startupWindowEnd) / (elapsed / 1000);
        if (growthRate <= STARTUP_REALTIME_MAX_RATE) {
          settleStartup();
          return;
        }
        startupWindowAt = now;
        startupWindowEnd = end;
      };
      buffer.addEventListener('updateend', pump);
      buffer.addEventListener('error', fail);
      video.addEventListener('playing', () => {
        playing = true;
        startupStartedAt = performance.now();
        startupWindowAt = startupStartedAt;
        startupWindowEnd = latestBufferedEnd();
        startupTimer = setInterval(maybeSettleStartup, 25);
      }, { once: true });
      handlers.onReady();
      pump();

      // Stay near the live edge: jump when far behind, and catch up gently when a little behind.
      timer = setInterval(() => {
        if (stopped || !video.buffered.length) return;
        const end = video.buffered.end(video.buffered.length - 1);
        const behind = end - video.currentTime;
        if (startupSettled && (handlers.canAutoSeek?.() ?? true) && behind > JUMP_SECONDS) video.currentTime = end - LIVE_EDGE_SECONDS;
        video.playbackRate = !video.paused && behind > LIVE_EDGE_SECONDS * 1.5 ? 1.05 : 1;
        pendingTrim = true;
        pump();
      }, 250);

      for (;;) {
        const { done, value } = await reader.read();
        if (done) return fail();
        if (value) {
          queue.push(value);
          queuedBytes += value.byteLength;
          if (queuedBytes > MAX_QUEUED_BYTES) return fail(); // appends cannot keep up; reconnect
          pump();
        }
      }
    } catch {
      fail();
    }
  })();

  return stop;
}
