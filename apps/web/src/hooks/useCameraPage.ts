import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { HubError, getCamera, getCoverage } from '../api/client.ts';
import type { Camera, Interval } from '../api/types.ts';
import { useHotkeys } from '../lib/keyboard.ts';
import { RECENT_DAYS, useClips, type ClipItem } from '../lib/clips.ts';
import { describeHubError } from '../lib/errors.ts';
import { useRetained, type Resource } from '../lib/resource.ts';
import { FUTURE_MS, clampEnd, edgeForDay, presentEnd, spanEnding } from '../lib/window.ts';
import { togglePlayback, toggleFullscreen } from '../components/Transport.tsx';
import { addDays, archiveWindow, dayBounds, dayOfEdge, formatUtc, nowMs, parseClock, playlistUrl, useTimeZone, ymdOf, type Window } from '../lib/time.ts';
import { t } from '../i18n/index.ts';

/** What the J and L keys move, whatever step the menu holds. */
const QUICK_SECONDS = 10;
const DEFAULT_STEP_SECONDS = 60;

export function useNow(intervalMs: number): number {
  const [now, setNow] = useState(nowMs);
  useEffect(() => {
    const t = setInterval(() => setNow(nowMs()), intervalMs);
    return () => clearInterval(t);
  }, [intervalMs]);
  return now;
}

/** Moves a player to a time in seconds; kept out of the component so the state it holds stays untouched. */
function seekTo(player: HTMLVideoElement, seconds: number): void {
  player.currentTime = seconds;
}

/** State, data and actions of the camera page. The views only render what this returns. */
export function useCameraPage(id: string, startAt: number | null) {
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
  /** The live picture is moving now (the player reports it). Reset with each camera. */
  const [livePlaying, setLivePlaying] = useState(false);
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const [stepSeconds, setStepSeconds] = useState(DEFAULT_STEP_SECONDS);
  const [speed, setSpeed] = useState(1);

  // The hub says the camera is offline and no live frame is arriving: the picture says so, the live-only controls stop.
  const offlineShown = camera !== null && !camera.state.node_reachable && !archive && !clip && !livePlaying;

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
  const goToday = () => setPinnedEnd(null);

  return {
    id,
    camera,
    cameraError,
    now,
    today,
    timeZone,
    recording,
    setRecording,
    end,
    following,
    bounds,
    intervals,
    coverageError,
    archive,
    clip,
    opening,
    positionMs,
    playError,
    setPlayError,
    livePlaying,
    setLivePlaying,
    offlineShown,
    video,
    setVideo,
    stepSeconds,
    setStepSeconds,
    speed,
    setSpeed,
    markers,
    recentClips,
    shownDay,
    src,
    setEnd,
    panBy,
    goToday,
    play,
    goLive,
    doJump,
    goTo,
    showPosition,
  };
}

export type CameraPageModel = ReturnType<typeof useCameraPage>;
