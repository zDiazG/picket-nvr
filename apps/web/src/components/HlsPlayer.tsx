import type Hls from 'hls.js';
import type { BufferCodecsData, ErrorData, HlsConfig, LevelLoadedData } from 'hls.js';
import { useCallback, useEffect, useRef, useState } from 'react';
import { mseSupported, startMse } from '../lib/mse.ts';
import { getAudioPreference, setAudioCamera, setAudioVolume, useAudioPreference } from '../lib/audio.ts';
import { AudioControl } from './AudioControl.tsx';
import { parseNextTag } from '../lib/archiveRun.ts';
import { t, useT } from '../i18n/index.ts';

export type PlayerStatus = 'loading' | 'playing' | 'reconnecting' | 'error';

export interface PlayerFailure {
  /** HTTP status of the failing manifest or fragment request, when there was one. */
  httpStatus: number | null;
  message: string;
  /** The archive played no frame in STALL_MS: the recording cannot be decoded in this browser. */
  stalled?: boolean;
}

/**
 * How long an archive may stay without a frame before the player gives up. Measured on a working
 * 24/7 playlist that starts playing about 14 s after load, with about 70 non-fatal append errors
 * before it does, so a short timeout or an error count would reject it.
 */
export const STALL_MS = 30_000;

/** A fragment of the playlist as hls.js reports it: its place in playlist time and its wall clock. */
export interface PlaylistFragment {
  start: number;
  duration: number;
  programDateTime?: number | null;
}

/**
 * Playlist time (seconds) of a wall-clock instant. Playlist time leaves out gaps, so the offset
 * comes from the last fragment that starts at or before the instant, not from the first fragment:
 * the offset inside that fragment is clamped to the fragment. Null when no fragment carries a
 * program date time, since then there is no wall clock to map from.
 */
export function playlistOffset(fragments: PlaylistFragment[], targetMs: number): number | null {
  const dated = fragments.filter((f): f is PlaylistFragment & { programDateTime: number } => typeof f.programDateTime === 'number');
  if (dated.length === 0) return null;
  let frag = dated[0]!;
  for (const f of dated) if (f.programDateTime <= targetMs) frag = f;
  const within = Math.min(Math.max((targetMs - frag.programDateTime) / 1000, 0), frag.duration);
  return frag.start + within;
}

interface Props {
  src: string | null;
  /** Live streams chase the edge with low latency settings; VOD buffers further. */
  live?: boolean;
  /** This stream has no HLS representation and must fail instead of falling back. */
  mseOnly?: boolean;
  muted?: boolean;
  controls?: boolean;
  /**
   * Gives the player the viewer's sound control, keyed by camera. Sound is off unless the
   * viewer turned it on for this camera; one camera at a time has sound. With this set, the
   * native controls are replaced by the sound control, and `muted` and `controls` do not apply.
   */
  audioId?: string;
  /** Overrides the stored sound preference for synchronized multi-profile playback. */
  audioMuted?: boolean;
  /** Hides the camera sound control while this profile is in the background. */
  showAudioControl?: boolean;
  className?: string;
  /** Accessible text to show while reconnecting after the owning live session failed. */
  statusMessage?: string;
  /** Gives the parent the video element, for its own transport controls. */
  mediaRef?: (el: HTMLVideoElement | null) => void;
  /** Called for decoded frames, or once on `playing` where frame callbacks are unavailable. */
  onFrame?: (video: HTMLVideoElement) => void;
  /** Called once when the first live buffer burst has finished startup positioning. */
  onStartupSettled?: () => void;
  /** Lets the parent own live edge seeks while profiles are being aligned. */
  canAutoSeek?: () => boolean;
  /**
   * Called about once a second while playing, with the position in seconds of
   * playlist time and, when the playlist carries EXT-X-PROGRAM-DATE-TIME, the wall
   * clock time of the frame in ms. Playlist time leaves out gaps, wall time does not.
   */
  onTime?: (seconds: number, wallMs: number | null) => void;
  /**
   * The stream cannot recover on its own: the server refused it (401, 403, 404, 410)
   * or retries ran out. The parent decides whether to ask for a new session.
   */
  onFailure?: (f: PlayerFailure) => void;
  onStatus?: (s: PlayerStatus) => void;
  /**
   * Wall clock (ms) the viewer asked for, on an archive playlist. The player starts there: after
   * the playlist loads, and again after a rebuild, from the last wall time it reported (or this
   * one before any). The playlist starts at the first segment that overlaps it, so the position
   * inside that segment is reached by a seek, not by the playlist.
   */
  seekAt?: number;
  /**
   * An archive playlist ended and names the wall clock (ms) where the next audio run starts. The
   * parent starts a new playlist there; it is not called for a live stream, nor for a NEXT that
   * does not lie after the run's own start.
   */
  onRunEnd?: (wallMs: number) => void;
}

export const LIVE_CONFIG: Partial<HlsConfig> = {
  lowLatencyMode: true,
  liveSyncDurationCount: 2,
  liveMaxLatencyDurationCount: 6,
  maxLiveSyncPlaybackRate: 1.15,
  maxBufferLength: 6,
  backBufferLength: 10,
  manifestLoadingMaxRetry: 2,
  levelLoadingMaxRetry: 2,
  fragLoadingMaxRetry: 3,
};

export const VOD_CONFIG: Partial<HlsConfig> = {
  lowLatencyMode: false,
  maxBufferLength: 30,
  maxMaxBufferLength: 60,
  backBufferLength: 60,
};

const REFUSED = new Set([401, 403, 404, 410]);
const NATIVE_HLS = 'application/vnd.apple.mpegurl';

/**
 * hls.js is loaded on first use, so a page that plays live video through MSE never fetches it.
 * The promise is kept: a second player waits for the same download.
 */
let hlsLoad: Promise<typeof import('hls.js').default> | null = null;
export function loadHls(): Promise<typeof import('hls.js').default> {
  hlsLoad ??= import('hls.js').then((m) => m.default);
  return hlsLoad;
}
const MAX_RETRIES = 6;
/** The sound icon fades this long after the pointer stops moving over the player. */
const IDLE_MS = 2500;

export function backoffMs(attempt: number): number {
  return Math.min(1000 * 2 ** attempt, 15_000);
}

export function HlsPlayer({ src, live = false, mseOnly = false, muted = live, controls = true, audioId, audioMuted, showAudioControl = true, className, statusMessage, mediaRef, onFrame, onStartupSettled, canAutoSeek, onTime, onFailure, onStatus, seekAt, onRunEnd }: Props) {
  const tr = useT();
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const setVideo = useCallback(
    (el: HTMLVideoElement | null) => {
      videoRef.current = el;
      mediaRef?.(el);
    },
    [mediaRef],
  );
  const [status, setStatus] = useState<PlayerStatus>('loading');
  const [hasPlayed, setHasPlayed] = useState(false);
  // Callbacks change on every render; keep the latest in refs so the stream is not rebuilt.
  const cb = useRef({ onTime, onFailure, onStatus, onFrame, onStartupSettled, canAutoSeek, seekAt, onRunEnd });
  useEffect(() => {
    cb.current = { onTime, onFailure, onStatus, onFrame, onStartupSettled, canAutoSeek, seekAt, onRunEnd };
  });
  // Audio presence of the stream, keyed by source so a new playlist starts with no answer yet.
  const [codecs, setCodecs] = useState<{ src: string; silent: boolean } | null>(null);
  const silentRun = !live && src !== null && codecs?.src === src && codecs.silent;

  // Sound. The preference is shared: this player is audible only when it is the camera named there.
  const pref = useAudioPreference();
  const audible = audioId !== undefined && pref.camera === audioId && !silentRun;
  // The browser refuses sound before a user gesture (a reload resets that). Play muted then,
  // and the next gesture on the page enables it.
  const [blocked, setBlocked] = useState(false);
  // Pointer activity over the player wakes the sound icon; it fades again when the pointer rests.
  const [awake, setAwake] = useState(false);
  const idleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const wake = useCallback(() => {
    setAwake(true);
    clearTimeout(idleTimer.current);
    idleTimer.current = setTimeout(() => setAwake(false), IDLE_MS);
  }, []);
  useEffect(() => () => clearTimeout(idleTimer.current), []);
  const soundBlocked = audible && blocked;
  const effectiveMuted = audioMuted ?? (audioId === undefined ? muted : !(audible && !blocked));

  const enableSound = useCallback(() => {
    const video = videoRef.current;
    if (!video || audioId === undefined) return;
    setAudioCamera(audioId);
    setBlocked(false);
    video.muted = false;
    void video.play().catch((err: unknown) => {
      if (isNotAllowed(err)) {
        video.muted = true;
        setBlocked(true);
      }
    });
  }, [audioId]);

  useEffect(() => {
    const video = videoRef.current;
    if (video && audioId !== undefined) video.volume = pref.volume;
  }, [audioId, pref.volume]);

  // A block belongs to the audible camera only: when sound moves away, forget it (adjusted during render).
  const [wasAudible, setWasAudible] = useState(audible);
  if (wasAudible !== audible) {
    setWasAudible(audible);
    if (!audible) setBlocked(false);
  }

  // First gesture anywhere on the page after a blocked start enables sound for the audible camera.
  useEffect(() => {
    if (!soundBlocked || audioId === undefined) return;
    const onGesture = () => {
      if (getAudioPreference().camera === audioId) enableSound();
    };
    window.addEventListener('click', onGesture);
    window.addEventListener('keydown', onGesture);
    return () => {
      window.removeEventListener('click', onGesture);
      window.removeEventListener('keydown', onGesture);
    };
  }, [soundBlocked, audioId, enableSound]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !src) return;
    let disposed = false;
    let hls: Hls | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    let mediaRecovered = false;
    let reportsMseStartup = false;
    let startupReported = false;
    const reportStartupSettled = () => {
      if (startupReported) return;
      startupReported = true;
      cb.current.onStartupSettled?.();
    };
    // Where to resume: the requested instant, then the last wall time the player reported.
    let resumeAt: number | null = cb.current.seekAt ?? null;
    // Set once this attempt has been moved to resumeAt, so the seek runs once per (re)build.
    let seeked = false;
    let frameCallback: number | undefined;
    const reportFrame = () => {
      cb.current.onFrame?.(video);
      if (typeof video.requestVideoFrameCallback === 'function') {
        frameCallback = video.requestVideoFrameCallback(reportFrame);
      }
    };

    const set = (s: PlayerStatus) => {
      setStatus(s);
      cb.current.onStatus?.(s);
    };
    const fail = (f: PlayerFailure) => {
      set('error');
      cb.current.onFailure?.(f);
    };
    // Starts playback. If the browser refuses sound, fall back to muted and say so.
    const play = () => {
      void video.play().catch((err: unknown) => {
        if (disposed || video.muted || !isNotAllowed(err)) return;
        video.muted = true;
        setBlocked(true);
        void video.play().catch(() => undefined);
      });
    };

    const onPlaying = () => {
      attempt = 0;
      mediaRecovered = false;
      setHasPlayed(true);
      if (typeof video.requestVideoFrameCallback !== 'function') cb.current.onFrame?.(video);
      if (live && !reportsMseStartup) reportStartupSettled();
      disarmStall();
      set('playing');
    };
    // A seek by the viewer starts the stall clock again; data already there at the new position stops it.
    const onSeeking = () => {
      if (!live) armStall();
    };
    const onSeeked = () => {
      if (coveredNow()) disarmStall();
    };
    const onTimeUpdate = () => {
      if (coveredNow()) disarmStall();
      const wall = hls?.playingDate?.getTime() ?? null;
      if (seeked && wall !== null && !video.seeking) resumeAt = wall;
      cb.current.onTime?.(video.currentTime, wall);
    };
    const onWaiting = () => {
      if (!video.paused) set('loading');
    };
    // The run ends at its last segment. Carry on where the next audio run starts, if the playlist says so.
    const onEnded = () => {
      if (live || disposed) return;
      const next = nextRunAt;
      if (next === null || next <= runStartAt) return;
      disarmStall();
      cb.current.onRunEnd?.(next);
    };
    // Where this playlist starts on the wall clock, and where the next run starts (from its NEXT tag).
    let runStartAt = Number.NEGATIVE_INFINITY;
    let nextRunAt: number | null = null;
    video.addEventListener('playing', onPlaying);
    if (typeof video.requestVideoFrameCallback === 'function') frameCallback = video.requestVideoFrameCallback(reportFrame);
    video.addEventListener('timeupdate', onTimeUpdate);
    video.addEventListener('waiting', onWaiting);
    video.addEventListener('seeking', onSeeking);
    video.addEventListener('seeked', onSeeked);
    video.addEventListener('ended', onEnded);

    // Moves the player to resumeAt. The playlist's first fragment carries the wall clock of the
    // playlist start, so the offset is the difference between the two.
    const seekToResume = (details: LevelLoadedData['details']) => {
      runStartAt = details.fragments.find((f) => typeof f.programDateTime === 'number')?.programDateTime ?? Number.NEGATIVE_INFINITY;
      nextRunAt = parseNextTag(details.m3u8);
      if (seeked || resumeAt === null) return;
      const offset = playlistOffset(details.fragments, resumeAt);
      if (offset === null) return;
      seeked = true;
      video.currentTime = Number.isFinite(details.totalduration) ? Math.min(offset, details.totalduration) : offset;
      armStall();
    };

    // Archive stall: no frame for STALL_MS after the playlist loads or after a seek means the
    // recording cannot be decoded here. Live streams are not watched this way.
    let stallTimer: ReturnType<typeof setTimeout> | undefined;
    const disarmStall = () => clearTimeout(stallTimer);
    const armStall = () => {
      disarmStall();
      if (live) return;
      stallTimer = setTimeout(() => {
        if (disposed) return;
        hls?.destroy();
        hls = null;
        fail({ httpStatus: null, message: '', stalled: true });
      }, STALL_MS);
    };
    // A frame is ready at the current position: the stream is moving, so there is no stall.
    const coveredNow = () => {
      for (let i = 0; i < video.buffered.length; i++) {
        if (video.buffered.start(i) <= video.currentTime && video.currentTime < video.buffered.end(i)) return true;
      }
      return false;
    };

    // The browser's own HLS: the last choice, for a browser without Media Source Extensions.
    const playNative = () => {
      if (video.canPlayType(NATIVE_HLS)) {
        video.src = src;
        play();
      } else {
        fail({ httpStatus: null, message: t('player.unsupported') });
      }
    };

    const start = () => {
      if (disposed) return;
      hls?.destroy();
      hls = null;
      seeked = false;
      disarmStall();
      set(attempt === 0 ? 'loading' : 'reconnecting');

      // Order: hls.js, then the browser's HLS. hls.js is only fetched where Media Source Extensions
      // exist, since it cannot play without them; the check does not import it.
      if (!hasMediaSource()) {
        playNative();
        return;
      }
      loadHls().then(
        (Hls) => {
          if (disposed) return;
          if (Hls.isSupported()) build(Hls);
          else playNative();
        },
        () => {
          if (!disposed) playNative();
        },
      );
    };

    const build = (Hls: typeof import('hls.js').default) => {
      if (disposed) return;
      const h = new Hls(live ? LIVE_CONFIG : VOD_CONFIG);
      hls = h;
      h.on(Hls.Events.ERROR, (_e, data: ErrorData) => {
        console.debug('hls', data.type, data.details, data.fatal ? 'fatal' : '');
        if (!data.fatal || disposed) return;
        const httpStatus = data.response?.code ?? null;
        if (httpStatus !== null && REFUSED.has(httpStatus)) {
          h.destroy();
          fail({ httpStatus, message: data.details });
          return;
        }
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !mediaRecovered) {
          mediaRecovered = true;
          h.recoverMediaError();
          return;
        }
        if (attempt >= MAX_RETRIES) {
          h.destroy();
          fail({ httpStatus, message: data.details });
          return;
        }
        // Network trouble or a stuck decoder: rebuild after a growing pause.
        h.destroy();
        set('reconnecting');
        retryTimer = setTimeout(start, backoffMs(attempt++));
      });
      h.loadSource(src);
      h.attachMedia(video);
      h.on(Hls.Events.MANIFEST_PARSED, () => {
        armStall();
        play();
      });
      h.on(Hls.Events.LEVEL_LOADED, (_e, data: LevelLoadedData) => seekToResume(data.details));
      h.on(Hls.Events.BUFFER_CODECS, (_e, data: BufferCodecsData) => {
        // Audio is declared by the init segment: `audio` alone or `audiovideo`. Neither means video only.
        const silent = data.audio === undefined && data.audiovideo === undefined;
        setCodecs({ src, silent });
      });
    };

    // Live SD prefers the hub's low-latency stream and falls back to HLS. HD has no HLS form.
    let stopMse: (() => void) | null = null;
    let mseRetries = 0;
    const supportedMse = live && mseSupported();
    const mseUrl = supportedMse
      ? mseOnly && src.endsWith('/live.mp4') ? src
        : !mseOnly && src.endsWith('/index.m3u8') ? src.replace(/index\.m3u8$/, 'live.mp4')
          : null
      : null;
    const beginMse = (url: string) => {
      reportsMseStartup = true;
      startupReported = false;
      set(mseRetries === 0 ? 'loading' : 'reconnecting');
      stopMse = startMse(video, url, {
        onReady: play,
        onStartupSettled: reportStartupSettled,
        canAutoSeek: () => cb.current.canAutoSeek?.() ?? true,
        onFail: (wasPlaying) => {
          stopMse = null;
          if (disposed) return;
          if (mseOnly) {
            fail({ httpStatus: null, message: 'MSE live stream failed' });
            return;
          }
          if (wasPlaying && mseRetries++ < 3) retryTimer = setTimeout(() => beginMse(url), 500);
          else {
            reportsMseStartup = false;
            startupReported = false;
            start();
          }
        },
      });
    };
    if (mseOnly && !mseUrl) fail({ httpStatus: null, message: 'MSE is unavailable for this stream' });
    else if (mseUrl) beginMse(mseUrl);
    else start();

    return () => {
      disposed = true;
      stopMse?.();
      clearTimeout(retryTimer);
      disarmStall();
      video.removeEventListener('playing', onPlaying);
      if (frameCallback !== undefined && typeof video.cancelVideoFrameCallback === 'function') video.cancelVideoFrameCallback(frameCallback);
      video.removeEventListener('timeupdate', onTimeUpdate);
      video.removeEventListener('waiting', onWaiting);
      video.removeEventListener('seeking', onSeeking);
      video.removeEventListener('seeked', onSeeked);
      video.removeEventListener('ended', onEnded);
      hls?.destroy();
      video.removeAttribute('src');
      video.load();
    };
  }, [src, live, mseOnly]);

  return (
    <div className={`relative ${hasPlayed ? 'bg-black' : 'bg-neutral-900'} ${className ?? ''}`} onPointerMove={audioId === undefined ? undefined : wake} onPointerDown={audioId === undefined ? undefined : wake}>
      <video
        ref={setVideo}
        className="h-full w-full object-contain"
        muted={effectiveMuted}
        controls={audioId === undefined ? controls : false}
        playsInline
        autoPlay
      />
      {src && status !== 'playing' && (
        <div
          className={hasPlayed
            ? 'pointer-events-none absolute right-2 top-2 z-10 flex items-center gap-2 rounded-control bg-black px-2 py-1 text-xs text-white'
            : 'pointer-events-none absolute inset-0 flex items-center justify-center gap-2 bg-neutral-900 text-sm text-white/80'}
          role="status"
          aria-live="polite"
        >
          <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" />
          {statusMessage ?? (status === 'loading' ? tr('player.loading') : status === 'reconnecting' ? tr('player.reconnecting') : tr('player.unavailable'))}
        </div>
      )}
      {silentRun && (
        <p className="pointer-events-none absolute bottom-2 left-2 z-10 rounded-control bg-black/60 px-2 py-1 text-xs text-white" role="note">
          {tr('player.noAudio')}
        </p>
      )}
      {audioId !== undefined && showAudioControl && (
        <div className="absolute bottom-2 right-2 z-10">
          <AudioControl
            awake={awake}
            silent={silentRun}
            on={audible && !blocked}
            blocked={soundBlocked}
            volume={pref.volume}
            onToggle={() => {
              if (audible && !blocked) setAudioCamera(null);
              else enableSound();
            }}
            onVolume={setAudioVolume}
          />
        </div>
      )}
    </div>
  );
}

/** True where hls.js can play: Media Source Extensions, or the newer ManagedMediaSource. */
function hasMediaSource(): boolean {
  return typeof window.MediaSource !== 'undefined' || typeof (window as { ManagedMediaSource?: unknown }).ManagedMediaSource !== 'undefined';
}

function isNotAllowed(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'NotAllowedError';
}
