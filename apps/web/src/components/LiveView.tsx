import { useCallback, useEffect, useRef, useState } from 'react';
import { HubError, upgradeLiveSession } from '../api/client.ts';
import type { LiveDegradedReason, LiveProfilePreference, LiveSession, LiveUnavailableReason } from '../api/types.ts';
import { acquireLiveSession, type LiveSessionLease as Lease } from '../lib/liveSessionCache.ts';
import { crossfadeLiveAudio } from '../lib/liveAudio.ts';
import { distanceFromLiveEdge, LIVE_EDGE_SECONDS, timeAtLiveEdgeDistance } from '../lib/liveAlignment.ts';
import { mseSupported } from '../lib/mse.ts';
import { HlsPlayer, backoffMs, type PlayerFailure } from './HlsPlayer.tsx';
import { useT, type MessageKey } from '../i18n/index.ts';
import { describeHubError } from '../lib/errors.ts';

/** SD is always available first; the HLS playlist selects MSE or hls.js in HlsPlayer. */
export function liveManifestPath(session: LiveSession): string {
  return session.sd_playlist_path;
}

type Profile = 'sd' | 'hd';
type Phase = 'starting' | 'ready' | 'failed';

interface Props {
  cameraId: string;
  className?: string;
  controls?: boolean;
  mediaRef?: (el: HTMLVideoElement | null) => void;
  profilePreference?: LiveProfilePreference;
  onPlaying?: (playing: boolean) => void;
}

const pause = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

const HD_REASON_KEY: Record<LiveUnavailableReason, MessageKey> = {
  pool_disabled: 'live.hdReason.pool_disabled',
  camera_hd_down: 'live.hdReason.camera_hd_down',
  camera_sd_down: 'live.hdReason.camera_sd_down',
  storage_down_budget_exhausted: 'live.hdReason.storage_down_budget_exhausted',
  fallback_unavailable: 'live.hdReason.fallback_unavailable',
  unsupported_profile: 'live.hdReason.unsupported_profile',
};
const DEGRADED_REASON_KEY: Record<LiveDegradedReason, MessageKey> = {
  storage_unreachable: 'live.degradedReason.storage_unreachable',
  storage_live_unavailable: 'live.degradedReason.storage_live_unavailable',
};

/** Starts SD immediately and upgrades a focused view without replacing its live session. */
export function LiveView(props: Props) {
  const profilePreference = props.profilePreference ?? 'sd';
  return <LiveViewSession key={`${props.cameraId}\u0000${profilePreference}`} {...props} />;
}

function LiveViewSession({ cameraId, className, controls = false, mediaRef, profilePreference = 'sd', onPlaying }: Props) {
  const tr = useT();
  const canPlayHd = mseSupported();
  const effectivePreference = canPlayHd ? profilePreference : 'sd';
  const [phase, setPhase] = useState<Phase>('starting');
  const [failure, setFailure] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);
  const [session, setSession] = useState<LiveSession | null>(null);
  const [hdReady, setHdReady] = useState(false);
  const [sdStartupSettled, setSdStartupSettled] = useState(false);
  const [upgradeState, setUpgradeState] = useState<'idle' | 'starting' | 'ready' | 'unavailable'>('idle');
  const [upgradeReason, setUpgradeReason] = useState<LiveUnavailableReason | null>(null);
  const [upgradeError, setUpgradeError] = useState<string | null>(null);
  const [hdRetryVersion, setHdRetryVersion] = useState(0);
  const [fallbackReason, setFallbackReason] = useState<string | null>(null);
  const [activeProfile, setActiveProfile] = useState<Profile>('sd');
  const [visibleProfile, setVisibleProfile] = useState<Profile>('sd');
  const [showSd, setShowSd] = useState(true);
  const [showHd, setShowHd] = useState(false);
  const sdRef = useRef<HTMLVideoElement | null>(null);
  const hdRef = useRef<HTMLVideoElement | null>(null);
  const leaseRef = useRef<Lease | null>(null);
  const failures = useRef(0);
  const hdLastFrame = useRef(0);
  const hdAlignmentStarted = useRef<number | null>(null);
  const hdSeekAttempted = useRef(false);
  const handoff = useRef(false);
  const fallback = useRef(false);

  useEffect(() => () => onPlaying?.(false), [onPlaying]);
  useEffect(() => {
    mediaRef?.(activeProfile === 'hd' ? hdRef.current : sdRef.current);
  }, [activeProfile, mediaRef]);

  const startDowngrade = useCallback((reason: string) => {
    if (fallback.current || activeProfile !== 'hd') return;
    fallback.current = true;
    handoff.current = false;
    setFallbackReason(reason);
    setHdRetryVersion((value) => value + 1);
    setShowSd(true);
    setShowHd(true);
    setVisibleProfile('hd');
    onPlaying?.(false);
  }, [activeProfile, onPlaying]);

  const finishHandoff = useCallback((from: Profile, to: Profile) => {
    if (handoff.current) return;
    handoff.current = true;
    void (async () => {
      setVisibleProfile(to);
      await pause(150);
      const fromVideo = from === 'sd' ? sdRef.current : hdRef.current;
      const toVideo = to === 'sd' ? sdRef.current : hdRef.current;
      if (fromVideo && toVideo) await crossfadeLiveAudio(cameraId, fromVideo, toVideo, 150);
      setActiveProfile(to);
      setFallbackReason(null);
      fallback.current = false;
      setShowSd(to === 'sd');
      setShowHd(to === 'hd');
      if (to === 'sd') setHdReady(false);
      onPlaying?.(true);
      handoff.current = false;
    })();
  }, [cameraId, onPlaying]);

  const onFrame = useCallback((profile: Profile, video: HTMLVideoElement) => {
    if (profile === 'hd') {
      const now = performance.now();
      hdLastFrame.current = now;
      if (activeProfile === 'sd' && !fallback.current && !handoff.current) {
        const sd = sdRef.current;
        if (sdStartupSettled && sd && sd.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
          hdAlignmentStarted.current ??= now;
          const sdDistance = distanceFromLiveEdge(sd);
          const hdDistance = distanceFromLiveEdge(video);
          if (sdDistance !== null && hdDistance !== null && Math.abs(sdDistance - hdDistance) <= 0.5) {
            finishHandoff('sd', 'hd');
          } else if (!hdSeekAttempted.current && sdDistance !== null) {
            hdSeekAttempted.current = true;
            const target = timeAtLiveEdgeDistance(video, Math.max(sdDistance, LIVE_EDGE_SECONDS));
            if (target !== null && Math.abs(video.currentTime - target) > 0.05) video.currentTime = target;
          } else if (now - hdAlignmentStarted.current >= 3000) {
            finishHandoff('sd', 'hd');
          }
        }
      }
      return;
    }
    if (fallback.current && activeProfile === 'hd' && !handoff.current) finishHandoff('hd', 'sd');
  }, [activeProfile, finishHandoff, sdStartupSettled]);

  useEffect(() => {
    if (activeProfile !== 'hd' || !showHd) return;
    const timer = window.setInterval(() => {
      if (hdLastFrame.current > 0 && performance.now() - hdLastFrame.current > 2000) {
        startDowngrade(tr('live.hdStalled'));
      }
    }, 250);
    return () => window.clearInterval(timer);
  }, [activeProfile, showHd, startDowngrade, tr]);

  useEffect(() => {
    const ctl = new AbortController();
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    const pollUpgrade = async (sessionId: string, attempt: number) => {
      try {
        const state = await upgradeLiveSession(sessionId, ctl.signal);
        if (ctl.signal.aborted) return;
        setUpgradeState(state.hd_state);
        setUpgradeReason(state.hd_reason);
        setUpgradeError(null);
        if (state.hd_state === 'ready') {
          setHdReady(true);
          setShowHd(true);
          hdAlignmentStarted.current = null;
          hdSeekAttempted.current = false;
          return;
        }
        if (state.retry_after_ms > 0) {
          retryTimer = window.setTimeout(() => void pollUpgrade(sessionId, 0), state.retry_after_ms);
        }
      } catch (error) {
        if (ctl.signal.aborted) return;
        if (error instanceof HubError && error.status === 409) {
          setUpgradeState('unavailable');
          setUpgradeReason(null);
          setUpgradeError(describeHubError(error));
          setHdReady(false);
          setShowHd(false);
          return;
        }
        if (error instanceof HubError && [401, 403, 404].includes(error.status)) {
          setUpgradeState('unavailable');
          setUpgradeReason('pool_disabled');
          setUpgradeError(describeHubError(error));
          return;
        }
        const delay = backoffMs(attempt);
        setUpgradeState('starting');
        retryTimer = window.setTimeout(() => void pollUpgrade(sessionId, attempt + 1), delay);
      }
    };

    acquireLiveSession(cameraId, ctl.signal, effectivePreference)
      .then((lease) => {
        if (ctl.signal.aborted) {
          lease.release();
          return;
        }
        leaseRef.current = lease;
        setSession(lease.session);
        setPhase('ready');
        setFailure(null);
        failures.current = 0;
        setHdReady(false);
        setSdStartupSettled(false);
        setUpgradeState('idle');
        setUpgradeReason(null);
        setUpgradeError(null);
        setFallbackReason(null);
        setActiveProfile('sd');
        setVisibleProfile('sd');
        setShowSd(true);
        setShowHd(false);
        fallback.current = false;
        handoff.current = false;
        hdLastFrame.current = 0;
        hdAlignmentStarted.current = null;
        hdSeekAttempted.current = false;
        if (effectivePreference === 'sd') return;
        setUpgradeState(lease.session.hd_state);
        setUpgradeReason(lease.session.hd_reason ?? null);
        if (lease.session.hd_state === 'ready') {
          setHdReady(true);
          setShowHd(true);
        } else {
          void pollUpgrade(lease.session.session_id, 0);
        }
      })
      .catch((error: unknown) => {
        if (ctl.signal.aborted) return;
        const message = error instanceof HubError
          ? error.code === 'codec_unsupported' ? tr('live.codecUnsupported') : describeHubError(error)
          : tr('live.hubUnreachable');
        onPlaying?.(false);
        const permanent = error instanceof HubError && [401, 403, 404, 409].includes(error.status);
        setFailure(message);
        setPhase(permanent ? 'failed' : 'starting');
        if (!permanent) {
          const wait = backoffMs(failures.current++);
          retryTimer = window.setTimeout(() => setGeneration((value) => value + 1), wait);
        }
      });

    return () => {
      ctl.abort();
      clearTimeout(retryTimer);
      const lease = leaseRef.current;
      leaseRef.current = null;
      lease?.release();
    };
  }, [cameraId, generation, effectivePreference, onPlaying, tr]);

  useEffect(() => {
    if (!hdRetryVersion || !session || effectivePreference === 'sd' || hdReady) return;
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    const schedule = () => {
      const delay = Math.min(10_000 * 2 ** attempt, 60_000);
      timer = window.setTimeout(() => {
        void (async () => {
          try {
            const state = await upgradeLiveSession(session.session_id, ctl.signal);
            if (ctl.signal.aborted) return;
            setUpgradeState(state.hd_state);
            setUpgradeReason(state.hd_reason);
            setUpgradeError(null);
            if (state.hd_state === 'ready') {
              hdLastFrame.current = 0;
              hdAlignmentStarted.current = null;
              hdSeekAttempted.current = false;
              setHdReady(true);
              setShowHd(true);
              return;
            }
          } catch (error) {
            if (ctl.signal.aborted) return;
            if (error instanceof HubError && (error.status === 409 || [401, 403, 404].includes(error.status))) {
              setUpgradeState('unavailable');
              setUpgradeReason(error.status === 409 ? null : 'pool_disabled');
              setUpgradeError(describeHubError(error));
              return;
            }
          }
          attempt++;
          schedule();
        })();
      }, delay);
    };
    schedule();
    return () => {
      ctl.abort();
      clearTimeout(timer);
    };
  }, [effectivePreference, hdReady, hdRetryVersion, session]);

  const onFailure = useCallback((profile: Profile, failureEvent: PlayerFailure) => {
    if (profile === 'hd' && activeProfile === 'hd') {
      startDowngrade(failureEvent.stalled ? tr('live.hdStalled') : tr('live.hdFailed'));
      return;
    }
    if (profile === 'hd') {
      setUpgradeState('unavailable');
      setUpgradeReason('camera_hd_down');
      setHdReady(false);
      setShowHd(false);
      setHdRetryVersion((value) => value + 1);
      return;
    }
    leaseRef.current?.release(false);
    leaseRef.current = null;
    const message = failureEvent.httpStatus
      ? describeHubError(new HubError(failureEvent.httpStatus, null))
      : tr('live.hubUnreachable');
    setFailure(message);
    setPhase('starting');
    onPlaying?.(false);
    const wait = backoffMs(failures.current++);
    window.setTimeout(() => setGeneration((value) => value + 1), wait);
  }, [activeProfile, onPlaying, startDowngrade, tr]);

  const onStatus = useCallback((profile: Profile, status: string) => {
    if (profile === activeProfile) onPlaying?.(status === 'playing');
  }, [activeProfile, onPlaying]);

  const sdPlaylistPath = session?.sd_playlist_path;
  const source = session?.source;
  const degraded = session?.degraded_reason ? tr(DEGRADED_REASON_KEY[session.degraded_reason]) : null;
  const reason = upgradeReason ? tr(HD_REASON_KEY[upgradeReason]) : null;
  const quality = !canPlayHd
    ? tr('live.quality.hdUnavailable')
    : activeProfile === 'hd' ? tr('live.quality.hd') : upgradeState === 'starting' ? tr('live.quality.hdStarting') : tr('live.quality.sd');
  const tooltip = [
    !canPlayHd ? tr('live.quality.hdUnavailable') : activeProfile === 'hd' ? tr('live.quality.hdReady') : upgradeState === 'starting' ? tr('live.quality.hdStartingSd') : tr('live.quality.sdSelected'),
    reason,
    degraded,
    upgradeError,
    source === 'hub_direct' ? tr('live.source.hubDirect') : null,
    fallbackReason,
  ].filter(Boolean).join(' · ');

  const showFrame = session !== null;
  const initialStatus = phase === 'starting' ? failure ?? tr('live.starting') : undefined;

  return (
    <div className={`relative overflow-hidden bg-neutral-900 ${className ?? ''}`} data-visible-profile={visibleProfile}>
      {showFrame && showSd && sdPlaylistPath && (
        <div className={`absolute inset-0 transition-opacity duration-150 motion-reduce:transition-none ${visibleProfile === 'sd' ? 'opacity-100' : 'opacity-0'}`} aria-hidden={visibleProfile !== 'sd'}>
          <HlsPlayer
            src={sdPlaylistPath}
            live
            controls={controls}
            audioId={activeProfile === 'sd' ? cameraId : undefined}
            audioMuted={activeProfile === 'sd' ? undefined : true}
            className="h-full w-full"
            mediaRef={(el) => { sdRef.current = el; if (activeProfile === 'sd') mediaRef?.(el); }}
            onFrame={(video) => onFrame('sd', video)}
            onStartupSettled={() => setSdStartupSettled(true)}
            onStatus={(status) => onStatus('sd', status)}
            onFailure={(event) => onFailure('sd', event)}
            statusMessage={initialStatus}
          />
        </div>
      )}
      {canPlayHd && showFrame && showHd && hdReady && (
        <div className={`absolute inset-0 transition-opacity duration-150 motion-reduce:transition-none ${visibleProfile === 'hd' ? 'opacity-100' : 'opacity-0'}`} aria-hidden={visibleProfile !== 'hd'}>
          <HlsPlayer
            src={`${session.hd_path}/live.mp4`}
            mseOnly
            live
            controls={false}
            audioId={activeProfile === 'hd' ? cameraId : undefined}
            audioMuted={activeProfile === 'hd' ? undefined : true}
            showAudioControl={activeProfile === 'hd'}
            className="h-full w-full"
            mediaRef={(el) => { hdRef.current = el; if (activeProfile === 'hd') mediaRef?.(el); }}
            onFrame={(video) => onFrame('hd', video)}
            canAutoSeek={() => activeProfile === 'hd'}
            onStatus={(status) => onStatus('hd', status)}
            onFailure={(event) => onFailure('hd', event)}
            statusMessage={fallbackReason ?? tr('live.hdStartingOnSd')}
          />
        </div>
      )}
      {!session && (
        <div className="absolute inset-0 flex items-center justify-center gap-2 bg-neutral-900 px-3 text-center text-sm text-white/80" role="status" aria-live="polite">
          {phase === 'starting' && <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden="true" />}
          {failure ?? tr('live.starting')}
        </div>
      )}
      {session && (
        <span
          className="absolute right-2 top-2 z-20 rounded-control bg-black px-2 py-1 text-xs font-medium text-white"
          title={tooltip}
          aria-label={tooltip}
          role="status"
        >
          {quality}
        </span>
      )}
      {session && (degraded || source === 'hub_direct') && (
        <span className="absolute left-2 top-9 z-20 rounded-control bg-amber-950 px-2 py-1 text-xs text-white" role="status" title={degraded ?? tr('live.source.hubDirect')}>
          {degraded ?? tr('live.source.hubDirect')}
        </span>
      )}
      {phase === 'failed' && session && (
        <div className="absolute right-2 top-2 z-20 rounded-control bg-black/70 px-2 py-1 text-xs text-white" role="status">{failure}</div>
      )}
    </div>
  );
}
