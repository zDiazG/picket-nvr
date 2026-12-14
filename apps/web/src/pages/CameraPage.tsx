import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { HubError, getCamera, getCoverage } from '../api/client.ts';
import type { Camera, Interval } from '../api/types.ts';
import { useHotkeys } from '../lib/keyboard.ts';
import { RECENT_DAYS, useClips, type ClipItem } from '../lib/clips.ts';
import { describeHubError } from '../lib/errors.ts';
import { useRetained, type Resource } from '../lib/resource.ts';
import { ClipPlayer } from '../components/ClipPlayer.tsx';
import { DAY_MS, FUTURE_MS, clampEnd, edgeForDay, presentEnd, spanEnding } from '../lib/window.ts';
import { CoverageBar } from '../components/CoverageBar.tsx';
import { HlsPlayer, type PlayerFailure } from '../components/HlsPlayer.tsx';
import { LiveView } from '../components/LiveView.tsx';
import { CaptureControl } from '../components/CaptureControl.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import { RecentClips } from '../components/RecentClips.tsx';
import { Transport, togglePlayback, toggleFullscreen } from '../components/Transport.tsx';
import { addDays, archiveWindow, dayBounds, dayOfEdge, formatClock, formatUtc, nowMs, parseClock, playlistUrl, useTimeZone, ymdOf, type Window } from '../lib/time.ts';
import { CaptureBadge } from './LivePage.tsx';
import { t, useT } from '../i18n/index.ts';

/** What the J and L keys move, whatever step the menu holds. */
const QUICK_SECONDS = 10;
const DEFAULT_STEP_SECONDS = 60;

export function failureText(f: PlayerFailure): string {
  if (f.stalled) return t('playback.stalled');
  if (f.httpStatus === 410) return t('playback.expired');
  if (f.httpStatus === 404) return t('playback.notFound');
  if (f.httpStatus === 403 || f.httpStatus === 401) return t('playback.forbidden');
  return t('playback.failed');
}

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const t = setInterval(() => setNow(nowMs()), intervalMs);
    return () => clearInterval(t);
  }, [intervalMs]);
  return now;
}

/** Remounts the page per camera so no state leaks between cameras. */
/** Moves a player to a time in seconds; kept out of the component so the state it holds stays untouched. */
function seekTo(player: HTMLVideoElement, seconds: number): void {
  player.currentTime = seconds;
}

export function CameraRoute() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  const at = Date.parse(params.get('at') ?? '');
  // ?at=<UTC time> opens the recording at that moment, as the Media page's 24/7 cards link it.
  return <CameraPage key={id} id={id} startAt={Number.isNaN(at) ? null : at} />;
}

function CameraPage({ id, startAt }: { id: string; startAt: number | null }) {
  const tr = useT();
  const timeZone = useTimeZone();
  const now = useNow(30_000);
  const today = ymdOf(now, timeZone);

  const [camera, setCamera] = useState<Camera | null>(null);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [recording, setRecording] = useState(false);
  // The right edge of the timeline; null follows the present (a few hours ahead of now).
  const [pinnedEnd, setPinnedEnd] = useState<number | null>(null);
  const [intervals, setIntervals] = useState<Interval[]>([]);
  const [coverageError, setCoverageError] = useState<string | null>(null);
  const [archive, setArchive] = useState<Window | null>(null);
  /** A ?at= link is opening its recording: no live session starts until that is decided. */
  const [opening, setOpening] = useState(startAt !== null);
  /** A clip file playing in place of the recording: its URL, where it starts and where playback began. */
  const [clip, setClip] = useState<{ url: string; start: number; end: number; at: number } | null>(null);
  const [positionMs, setPositionMs] = useState<number | null>(null);
  const [playError, setPlayError] = useState<string | null>(null);
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const [stepSeconds, setStepSeconds] = useState(DEFAULT_STEP_SECONDS);
  const [speed, setSpeed] = useState(1);

  const following = pinnedEnd === null;
  const end = pinnedEnd ?? presentEnd(now);
  const bounds = useMemo(() => spanEnding(end, timeZone), [end, timeZone]);
  // What the page asks the hub for. While following, the requests run to the end of today, so they
  // change once a day, not with every move of the bar toward the present edge.
  const requestStart = bounds.startMs;
  const requestEnd = following ? dayBounds(today, timeZone).endMs : bounds.endMs;
  const weekStart = dayBounds(addDays(today, -RECENT_DAYS), timeZone).startMs;
  // The clip load runs to the end of today whatever the bar shows, so the recent list does not
  // narrow when the bar is pinned to a past day. Markers outside the bar are not drawn.
  const todayEnd = dayBounds(today, timeZone).endMs;
  const clipRange = useMemo(
    () => ({ fromMs: Math.min(requestStart, weekStart), toMs: todayEnd }),
    [requestStart, weekStart, todayEnd],
  );
  // One clip load serves the timeline markers and the recent list; the last answer stays while a new range loads.
  const clips = useRetained(useClips(id, clipRange, 60_000));
  const clipData = clips.status === 'ready' ? clips.data : null;
  const markers = useMemo(() => clipData ?? [], [clipData]);
  // A clip counts when it overlaps the week, so one that began before the week and ran into it is listed.
  const recentData = useMemo(() => clipData?.filter((c) => (c.endMs ?? c.startMs) > weekStart) ?? null, [clipData, weekStart]);
  const recentClips: Resource<ClipItem[]> = recentData ? { status: 'ready', data: recentData } : clips;

  /** Moves the right edge; reaching the present edge again follows the present. */
  const setEnd = useCallback(
    (target: number) => {
      const at = nowMs();
      setPinnedEnd(target >= presentEnd(at) ? null : clampEnd(target, at));
    },
    [setPinnedEnd],
  );
  /** Shows the day of a moment when the bar does not already show it. */
  const reveal = useCallback(
    (ms: number) => {
      if (ms < bounds.startMs || ms > bounds.endMs) setEnd(edgeForDay(ymdOf(ms, timeZone), nowMs(), timeZone));
    },
    [bounds, timeZone, setEnd],
  );

  useEffect(() => {
    const ctl = new AbortController();
    getCamera(id, ctl.signal)
      .then(setCamera)
      .catch((e: unknown) => {
        if (!ctl.signal.aborted) setCameraError(e instanceof HubError ? describeHubError(e) : t('camera.notFound'));
      });
    return () => ctl.abort();
  }, [id]);

  // Coverage of the bar, up to now; refreshed each minute while the bar follows the present.
  useEffect(() => {
    const ctl = new AbortController();
    const load = () => {
      const to = Math.min(requestEnd, nowMs());
      if (to <= requestStart) {
        setIntervals([]);
        return;
      }
      getCoverage(id, formatUtc(requestStart), formatUtc(to), ctl.signal)
        .then((iv) => {
          setIntervals(iv);
          setCoverageError(null);
        })
        .catch((e: unknown) => {
          if (!ctl.signal.aborted) setCoverageError(e instanceof HubError ? describeHubError(e) : t('camera.coverageError'));
        });
    };
    load();
    const timer = following ? setInterval(load, 60_000) : undefined;
    return () => {
      ctl.abort();
      clearInterval(timer);
    };
  }, [id, requestStart, requestEnd, following]);

  /** The clip file that covers this moment, the newest when several do. Clips play in full HD. */
  const clipAt = useCallback(
    (ms: number): ClipItem | null => {
      let found: ClipItem | null = null;
      for (const m of markers) {
        if (m.playUrl && m.endMs !== null && ms >= m.startMs && ms < m.endMs && (!found || m.startMs > found.startMs)) found = m;
      }
      return found;
    },
    [markers],
  );

  const play = useCallback(
    (ms: number) => {
      const hit = clipAt(ms);
      if (hit?.playUrl && hit.endMs !== null) {
        setPlayError(null);
        setClip({ url: hit.playUrl, start: hit.startMs, end: hit.endMs, at: ms });
        setPositionMs(ms);
        setArchive({ fromMs: hit.startMs, toMs: hit.endMs });
        return;
      }
      setClip(null);
      reveal(ms);
      const w = archiveWindow(ms, dayBounds(ymdOf(ms, timeZone), timeZone).endMs, nowMs());
      if (!w) return;
      setPlayError(null);
      setPositionMs(w.fromMs);
      setArchive(w);
    },
    [clipAt, reveal, timeZone, setClip, setPlayError, setPositionMs, setArchive],
  );

  // A link with ?at= plays the recording there after the clip markers are known (a clip file covering
  // that moment plays in full HD); a moment in the future is ignored. A new ?at= in the address bar
  // plays from its moment too, through the same path, without a reload.
  const openedAt = useRef<number | null>(null);
  useEffect(() => {
    if (startAt === null || clips.status === 'loading' || openedAt.current === startAt) return;
    // Started from a timer, like a click, not inside the effect. The guard is set when it fires, so
    // a cleanup before then (Strict Mode, a reload of the markers) leaves the next run to start it.
    const timer = setTimeout(() => {
      openedAt.current = startAt;
      setOpening(false);
      if (startAt < nowMs()) play(startAt);
    }, 0);
    return () => clearTimeout(timer);
  }, [startAt, clips.status, play]);

  const goLive = () => {
    setClip(null);
    setArchive(null);
    setPositionMs(null);
    setPlayError(null);
    setPinnedEnd(null);
  };

  /** Moves the playback position, crossing midnight when needed. Stepping forward into the present goes live. */
  const doJump = (seconds: number) => {
    if (clip && archive) {
      // Inside the clip the step stays on the clip file; past its ends the recording takes over.
      const target = (positionMs ?? clip.at) + seconds * 1000;
      if (video && target >= clip.start && target < clip.end) {
        seekTo(video, (target - clip.start) / 1000);
        setPositionMs(target);
        return;
      }
      setClip(null);
    }
    const base = archive ? (positionMs ?? archive.fromMs) : nowMs();
    const target = base + seconds * 1000;
    if (target >= nowMs() - 1000) {
      if (seconds > 0) goLive();
      else return;
      return;
    }
    reveal(target);
    const w = archiveWindow(target, dayBounds(ymdOf(target, timeZone), timeZone).endMs, nowMs());
    if (w) {
      setPlayError(null);
      setPositionMs(w.fromMs);
      setArchive(w);
    }
  };

  // The day the picker shows: the day of the moment playing, else the day of the bar's right edge.
  const shownDay = archive && positionMs !== null ? ymdOf(positionMs, timeZone) : dayOfEdge(end, FUTURE_MS, timeZone);

  // The player reports about four times a second; the page shows whole seconds, so a change inside the
  // same second keeps the state and the page does not render.
  const showPosition = useCallback((ms: number) => {
    setPositionMs((prev) => (prev !== null && Math.floor(prev / 1000) === Math.floor(ms / 1000) ? prev : ms));
  }, [setPositionMs]);

  const goTo = (text: string): string | null => {
    const ms = parseClock(text, shownDay, timeZone);
    if (ms === null) return t('playback.timeHint');
    if (ms >= nowMs() - 1000) return t('playback.futureTime');
    play(ms);
    return null;
  };

  // Left and right step by the chosen amount; j and l move 10 s; k and space pause; g goes live; f is full screen.
  useHotkeys({
    ArrowLeft: () => doJump(-stepSeconds),
    ArrowRight: () => doJump(stepSeconds),
    j: () => doJump(-QUICK_SECONDS),
    l: () => doJump(QUICK_SECONDS),
    k: () => togglePlayback(video),
    ' ': () => togglePlayback(video),
    g: goLive,
    f: () => toggleFullscreen(video),
  });

  const src = archive && !clip ? playlistUrl(id, archive.fromMs, archive.toMs) : null;
  const panBy = (delta: number) => setEnd(end + delta);

  if (cameraError) {
    return (
      <div className="space-y-2">
        <p role="alert" className="text-danger">{cameraError}</p>
        <Link to="/" className="text-accent hover:underline">{tr('camera.backToCameras')}</Link>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-5xl space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/" className="text-accent hover:underline">{tr('nav.live')}</Link>
        <span className="text-muted" aria-hidden="true">/</span>
        <h1 className="text-base font-semibold">{camera?.name ?? id}</h1>
        {camera && <CaptureBadge camera={camera} />}
      </div>

      <div className="overflow-hidden rounded-lg border border-line bg-panel">
        <div className="relative">
        {clip ? (
          <ClipPlayer
            key={`${clip.url}@${clip.at}`}
            src={clip.url}
            start={clip.start}
            at={clip.at}
            mediaRef={setVideo}
            className="aspect-video w-full"
            onTime={showPosition}
            onFailure={() => setPlayError(t('playback.clipFailed'))}
          />
        ) : archive && src ? (
          <HlsPlayer
            key={src}
            src={src}
            audioId={id}
            controls={false}
            mediaRef={setVideo}
            className="aspect-video w-full"
            // The requested instant: the playlist starts at the segment that holds it, so the player seeks there.
            seekAt={archive.fromMs}
            // Wall clock from the playlist when it has it; otherwise playlist time, which skips gaps.
            onTime={(sec, wall) => showPosition(wall ?? archive.fromMs + sec * 1000)}
            onFailure={(f) => setPlayError(failureText(f))}
            // The run ended: the next audio run starts at its own playlist, from where this one stopped.
            onRunEnd={play}
          />
        ) : opening ? (
          <div className="aspect-video w-full bg-black" aria-hidden="true" />
        ) : (
          <LiveView key={id} cameraId={id} className="aspect-video w-full" mediaRef={setVideo} />
        )}
        {recording && <span className="rec-dot pointer-events-none absolute right-3 top-3" role="img" aria-label={tr('camera.recordingAria')} />}
        </div>
        <div className="border-t border-line">
          <Transport
            video={video}
            live={!archive}
            badge={
              <span className={`rounded px-1.5 py-0.5 text-xs font-semibold ${archive ? 'bg-panel2 text-muted' : 'bg-danger text-on-status'}`}>
                {archive ? tr('camera.playback') : tr('camera.live')}
              </span>
            }
            stepSeconds={stepSeconds}
            onStepSeconds={setStepSeconds}
            onStep={(d) => doJump(d * stepSeconds)}
            onGoTo={goTo}
            speed={speed}
            onSpeed={setSpeed}
            onLive={goLive}
            extra={camera && <CaptureControl cameraId={camera.id} onActive={setRecording} />}
          />
          {((archive && positionMs !== null) || playError) && (
            <div className="flex flex-wrap items-center gap-2 px-3 pb-2 text-sm">
              {archive && positionMs !== null && (
                <span className="tabular-nums" data-testid="position-label">
                  {ymdOf(positionMs, timeZone)} {formatClock(positionMs, timeZone)}
                </span>
              )}
              {playError && <span role="alert" className="text-danger">{playError}</span>}
            </div>
          )}
        </div>
      </div>

      <section className="space-y-2 rounded-lg border border-line bg-panel p-2" aria-label={tr('camera.recordingsAria')}>
        <div className="flex flex-wrap items-center gap-1">
          <button type="button" className="btn !min-h-7 !px-2" onClick={() => setEnd(end - DAY_MS)} aria-label={tr('camera.earlierDay')}>
            &lsaquo;
          </button>
          <input
            type="date"
            className="field !w-auto !min-h-7 !px-1.5 text-sm"
            value={shownDay}
            max={today}
            aria-label={tr('camera.dayAria')}
            onChange={(e) => e.target.value && setEnd(edgeForDay(e.target.value, nowMs(), timeZone))}
          />
          <button type="button" className="btn !min-h-7 !px-2" onClick={() => setEnd(end + DAY_MS)} disabled={following} aria-label={tr('camera.laterDay')}>
            &rsaquo;
          </button>
          <button type="button" className="btn !min-h-7 !px-2 text-sm" onClick={() => setPinnedEnd(null)} disabled={following}>
            {tr('camera.today')}
          </button>
        </div>
        <CoverageBar
          intervals={intervals}
          fromMs={bounds.startMs}
          toMs={bounds.endMs}
          nowMs={now}
          timeZone={timeZone}
          positionMs={archive ? positionMs : following ? now : null}
          onPick={play}
          onPan={panBy}
          items={markers}
        />
        {coverageError && <p role="alert" className="text-danger">{coverageError}</p>}
        <p className="text-xs text-muted">{tr('camera.barHint')}</p>
      </section>

      {camera && canMove(camera) && <PtzControl camera={camera} />}

      <RecentClips cameraId={id} clips={recentClips} cameraName={camera?.name ?? id} timeZone={timeZone} onPlay={play} />
    </div>
  );
}
