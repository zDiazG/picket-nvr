import { useCallback, useEffect, useRef, useState } from 'react';
import { HubError, createLiveSession, deleteLiveSession, newSessionId } from '../api/client.ts';
import type { LiveSession } from '../api/types.ts';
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
 * Owns the live session of one camera: creates it, plays it, ends it on unmount and
 * asks for a new one when the stream is refused or the hub cannot be reached.
 */
export function LiveView({ cameraId, className, controls = false, mediaRef, onPlaying }: Props) {
  const tr = useT();
  const [phase, setPhase] = useState<Phase>({ kind: 'starting' });
  const [generation, setGeneration] = useState(0);
  const failures = useRef(0);

  // Nothing is playing until the player says so; leaving the camera clears the report.
  useEffect(() => () => onPlaying?.(false), [onPlaying]);
  // The session effect reads the latest callback without restarting the session when it changes.
  const playingRef = useRef(onPlaying);
  useEffect(() => {
    playingRef.current = onPlaying;
  }, [onPlaying]);

  useEffect(() => {
    const ctl = new AbortController();
    const sessionId = newSessionId();
    let timer: ReturnType<typeof setTimeout> | undefined;

    createLiveSession(cameraId, sessionId, ctl.signal)
      .then((s) => {
        if (!ctl.signal.aborted) setPhase({ kind: 'ready', src: liveManifestPath(s) });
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
      // Best effort: the hub also ends sessions that nobody reads for a while.
      void deleteLiveSession(sessionId).catch(() => undefined);
    };
  }, [cameraId, generation]);

  const onFailure = useCallback((_f: PlayerFailure) => {
    // Refused or out of retries: start over with a fresh session.
    const wait = backoffMs(failures.current++);
    setTimeout(() => setGeneration((g) => g + 1), wait);
  }, []);

  const onStatus = useCallback(
    (s: string) => {
      if (s === 'playing') failures.current = 0;
      onPlaying?.(s === 'playing');
    },
    [onPlaying],
  );

  if (phase.kind === 'ready') {
    return (
      <HlsPlayer
        src={phase.src}
        live
        controls={controls}
        audioId={cameraId}
        mediaRef={mediaRef}
        className={className}
        onFailure={onFailure}
        onStatus={onStatus}
      />
    );
  }
  return (
    <div
      className={`flex items-center justify-center bg-black px-3 text-center text-sm text-white/80 ${className ?? ''}`}
      role="status"
    >
      {phase.kind === 'starting'
        ? tr('live.starting')
        : phase.retryIn === null
          ? phase.message
          : tr('live.retryIn', { message: phase.message, seconds: phase.retryIn })}
    </div>
  );
}
