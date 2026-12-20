import { useCallback, useEffect, useRef, useState } from 'react';
import { HubError } from '../api/client.ts';
import type { LiveSession } from '../api/types.ts';
import { acquireLiveSession, type LiveSessionLease } from '../lib/liveSessionCache.ts';
import { HlsPlayer, backoffMs, type PlayerFailure } from './HlsPlayer.tsx';
import { t, useT } from '../i18n/index.ts';
import { describeHubError } from '../lib/errors.ts';

/** The manifest the player loads: the HLS path when the hub gives one, else the session path itself. */
export function liveManifestPath(s: LiveSession): string {
  return s.playlist_path ?? s.connect_path;
}

type Phase =
  | { kind: 'starting' }
  | { kind: 'ready'; src: string }
  | { kind: 'failed'; message: string; retryIn: number | null };

interface Props {
  cameraId: string;
  className?: string;
  controls?: boolean;
  mediaRef?: (el: HTMLVideoElement | null) => void;
  /** Reports whether live frames are moving. False while the session starts, fails or is gone. */
  onPlaying?: (playing: boolean) => void;
}

/**
 * Owns one exclusive live session lease and asks for a new session when playback is refused.
 */
export function LiveView({ cameraId, className, controls = false, mediaRef, onPlaying }: Props) {
  const tr = useT();
  const [phase, setPhase] = useState<Phase>({ kind: 'starting' });
  const [generation, setGeneration] = useState(0);
  const [lastSrc, setLastSrc] = useState<string | null>(null);
  const [hasPlayed, setHasPlayed] = useState(false);
  const failures = useRef(0);
  const leaseRef = useRef<LiveSessionLease | null>(null);

  // Nothing is playing until the player says so; leaving the camera clears the report.
  useEffect(() => () => onPlaying?.(false), [onPlaying]);
  // The session effect reads the latest callback without restarting the session when it changes.
  const playingRef = useRef(onPlaying);
  useEffect(() => {
    playingRef.current = onPlaying;
  }, [onPlaying]);

  useEffect(() => {
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;

    acquireLiveSession(cameraId, ctl.signal)
      .then((lease) => {
        if (ctl.signal.aborted) {
          lease.release();
          return;
        }
        leaseRef.current = lease;
        const src = liveManifestPath(lease.session);
        setLastSrc(src);
        setPhase({ kind: 'ready', src });
      })
      .catch((err: unknown) => {
        if (ctl.signal.aborted) return;
        const message =
          err instanceof HubError
            ? err.code === 'codec_unsupported'
              ? t('live.codecUnsupported')
              : describeHubError(err)
            : t('live.hubUnreachable');
        // A refused grant or codec will not fix itself; anything else is worth retrying.
        playingRef.current?.(false);
        const permanent = err instanceof HubError && [401, 403, 404, 409].includes(err.status);
        if (permanent) {
          setPhase({ kind: 'failed', message, retryIn: null });
          return;
        }
        const wait = backoffMs(failures.current++);
        setPhase({ kind: 'failed', message, retryIn: Math.round(wait / 1000) });
        timer = setTimeout(() => setGeneration((g) => g + 1), wait);
      });

    return () => {
      ctl.abort();
      clearTimeout(timer);
      const lease = leaseRef.current;
      leaseRef.current = null;
      lease?.release();
    };
  }, [cameraId, generation]);

  const onFailure = useCallback((_f: PlayerFailure) => {
    // A failed stream cannot be reused; end it before the retry effect starts.
    leaseRef.current?.release(false);
    leaseRef.current = null;
    const wait = backoffMs(failures.current++);
    setTimeout(() => setGeneration((g) => g + 1), wait);
  }, []);

  const onStatus = useCallback(
    (s: string) => {
      if (s === 'playing') {
        failures.current = 0;
        setHasPlayed(true);
      }
      onPlaying?.(s === 'playing');
    },
    [onPlaying],
  );

  const retryMessage = phase.kind === 'failed'
    ? phase.retryIn === null
      ? phase.message
      : tr('live.retryIn', { message: phase.message, seconds: phase.retryIn })
    : undefined;

  if (phase.kind === 'ready' || (phase.kind === 'failed' && hasPlayed && lastSrc !== null)) {
    return (
      <HlsPlayer
        src={phase.kind === 'ready' ? phase.src : lastSrc}
        live
        controls={controls}
        audioId={cameraId}
        mediaRef={mediaRef}
        className={className}
        onFailure={onFailure}
        onStatus={onStatus}
        statusMessage={retryMessage}
      />
    );
  }
  const message = phase.kind === 'starting' ? tr('live.starting') : retryMessage;
  return (
    <div
      className={`flex items-center justify-center gap-2 bg-neutral-900 px-3 text-center text-sm text-white/80 ${className ?? ''}`}
      role="status"
      aria-live="polite"
    >
      {(phase.kind === 'starting' || phase.retryIn !== null) && (
        <span className="size-3 shrink-0 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" />
      )}
      {message}
    </div>
  );
}
