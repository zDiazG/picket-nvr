import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';
import { formatDuration, parseDuration } from '../lib/time.ts';
import { useT, type MessageKey } from '../i18n/index.ts';
import { MiniSelect } from './MiniSelect.tsx';

export const STEP_PRESETS = [10, 60, 600, 3600] as const;
export const SPEEDS = [0.5, 1, 1.5, 2, 4] as const;

/** Paused state and the element itself, kept in step with the video's own events. */
export function useVideoPaused(video: HTMLVideoElement | null): boolean {
  const [paused, setPaused] = useState(true);
  useEffect(() => {
    if (!video) return;
    const read = () => setPaused(video.paused || video.ended);
    read();
    const events = ['play', 'playing', 'pause', 'ended', 'emptied'] as const;
    events.forEach((e) => video.addEventListener(e, read));
    return () => events.forEach((e) => video.removeEventListener(e, read));
  }, [video]);
  return paused;
}

function setRate(video: HTMLVideoElement, rate: number): void {
  video.playbackRate = rate;
}

export function togglePlayback(video: HTMLVideoElement | null): void {
  if (!video) return;
  if (video.paused) void video.play().catch(() => undefined);
  else video.pause();
}

export function toggleFullscreen(video: HTMLVideoElement | null): void {
  const box = video?.closest<HTMLElement>('[data-player]') ?? video;
  if (!box) return;
  if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
  else void box.requestFullscreen?.().catch(() => undefined);
}

interface Props {
  video: HTMLVideoElement | null;
  /** Watching the live stream rather than a recording: no stepping forward, no speed. */
  live: boolean;
  stepSeconds: number;
  onStepSeconds: (s: number) => void;
  /** Move the playback position by the step, backwards (-1) or forwards (1). */
  onStep: (direction: -1 | 1) => void;
  /** Jump to a typed local time. Returns the words to show when it cannot. */
  onGoTo: (text: string) => string | null;
  speed: number;
  onSpeed: (s: number) => void;
  onLive: () => void;
  /** The live or recording badge, first in the row. */
  badge?: ReactNode;
  /** Controls that sit with the transport, between the typed time and Go live (the recording control). */
  extra?: ReactNode;
}

const Glyph = ({ d }: { d: string }) => (
  <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="currentColor" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round">
    <path d={d} />
  </svg>
);
const BACK = 'M19 5v14L9 12z M6 5v14';
const FORWARD = 'M5 5v14l10-7z M18 5v14';
const PLAY = 'M7 4v16l13-8z';
const PAUSE = 'M7 4h3.500v16H7z M13.500 4H17v16h-3.500z';

/** Keyboard help rows: the key names and what they do, as catalog keys. */
const KEYS: [MessageKey, MessageKey][] = [
  ['transport.key.spaceK', 'transport.key.playPause'],
  ['transport.key.arrows', 'transport.key.step'],
  ['transport.key.jl', 'transport.key.tenSeconds'],
  ['transport.key.g', 'transport.key.goLive'],
  ['transport.key.f', 'transport.key.fullscreen'],
];

/**
 * Transport bar of the camera page, like a basic media player: play or pause, step back
 * and forward by a chosen amount, playback speed, a typed time and a way back to live.
 */
export function Transport({ video, live, stepSeconds, onStepSeconds, onStep, onGoTo, speed, onSpeed, onLive, badge, extra }: Props) {
  const t = useT();
  const shortcutsRef = useRef<HTMLDetailsElement>(null);
  const paused = useVideoPaused(video);
  const preset = (STEP_PRESETS as readonly number[]).includes(stepSeconds);
  const [custom, setCustom] = useState(!preset);
  const [customText, setCustomText] = useState(formatDuration(stepSeconds));
  const [customBad, setCustomBad] = useState(false);
  const [time, setTime] = useState('');
  // Digits and colons only; the field grows with what is typed, so a short time takes little room.
  const [timeError, setTimeError] = useState<string | null>(null);
  const step = formatDuration(stepSeconds);

  // Recordings play at the chosen speed; the live picture always plays at 1x.
  useEffect(() => {
    if (!video) return;
    const apply = () => {
      setRate(video, live ? 1 : speed);
    };
    apply();
    video.addEventListener('loadedmetadata', apply);
    return () => video.removeEventListener('loadedmetadata', apply);
  }, [video, speed, live]);

  useEffect(() => {
    function closeOnOutsidePointer(event: PointerEvent) {
      const shortcuts = shortcutsRef.current;
      if (shortcuts?.open && !shortcuts.contains(event.target as Node)) shortcuts.open = false;
    }

    document.addEventListener('pointerdown', closeOnOutsidePointer);
    return () => document.removeEventListener('pointerdown', closeOnOutsidePointer);
  }, []);

  function chooseStep(value: string) {
    if (value === 'custom') {
      setCustom(true);
      setCustomText(formatDuration(stepSeconds));
      return;
    }
    setCustom(false);
    onStepSeconds(Number(value));
  }

  function commitCustom() {
    const s = parseDuration(customText);
    setCustomBad(s === null);
    if (s !== null) onStepSeconds(s);
  }

  function goTo(e: FormEvent) {
    e.preventDefault();
    const err = onGoTo(time);
    setTimeError(err);
    if (!err) setTime('');
  }

  const closeOnEscape = (e: KeyboardEvent<HTMLDetailsElement>) => {
    if (e.key === 'Escape') e.currentTarget.open = false;
  };

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-2 px-3 py-2" role="group" aria-label={t('transport.group')}>
      {badge}
      <div className="flex items-center gap-0.5">
        <button type="button" className="btn hit !min-h-7 !px-1.5" onClick={() => onStep(-1)} aria-label={t('transport.backAria', { step })} title={t('transport.backTitle', { step })}>
          <Glyph d={BACK} />
        </button>
        <button
          type="button"
          className="btn hit !min-h-7 !px-2"
          onClick={() => togglePlayback(video)}
          disabled={!video}
          aria-label={paused ? t('transport.play') : t('transport.pause')}
          title={paused ? t('transport.playTitle') : t('transport.pauseTitle')}
        >
          <Glyph d={paused ? PLAY : PAUSE} />
        </button>
        <button
          type="button"
          className="btn hit !min-h-7 !px-1.5"
          onClick={() => onStep(1)}
          disabled={live}
          aria-label={t('transport.forwardAria', { step })}
          title={live ? t('transport.alreadyLive') : t('transport.forwardTitle', { step })}
        >
          <Glyph d={FORWARD} />
        </button>
      </div>

      <label className="flex items-center gap-1 text-sm text-muted">
        {t('transport.step')}
        <MiniSelect value={custom ? 'custom' : String(stepSeconds)} onChange={(e) => chooseStep(e.target.value)}>
          {STEP_PRESETS.map((s) => (
            <option key={s} value={s}>{formatDuration(s)}</option>
          ))}
          <option value="custom">{t('transport.custom')}{custom && !preset ? ` (${step})` : '...'}</option>
        </MiniSelect>
      </label>
      {custom && (
        <input
          className="field hit !w-20 !min-h-7 !px-1.5 text-sm"
          value={customText}
          onChange={(e) => setCustomText(e.target.value)}
          onBlur={commitCustom}
          onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), commitCustom())}
          aria-label={t('transport.customStepAria')}
          aria-invalid={customBad}
          placeholder="5m"
          inputMode="text"
          autoComplete="off"
        />
      )}
      {customBad && <span role="alert" className="text-sm text-danger">{t('transport.stepInvalid')}</span>}

      <label className="flex items-center gap-1 text-sm text-muted">
        {t('transport.speed')}
        <MiniSelect
          value={live ? 1 : speed}
          disabled={live}
          onChange={(e) => onSpeed(Number(e.target.value))}
          title={live ? t('transport.liveSpeed') : undefined}
        >
          {SPEEDS.map((s) => (
            <option key={s} value={s}>{s}x</option>
          ))}
        </MiniSelect>
      </label>

      <form onSubmit={goTo} className="flex items-center gap-1">
        <input
          type="text"
          inputMode="numeric"
          autoComplete="off"
          aria-label={t('transport.goToAria')}
          placeholder="--:--"
          maxLength={8}
          style={{ width: `${Math.max(5, time.length) + 1}ch` }}
          value={time}
          onChange={(e) => {
            setTime(e.target.value.replace(/[^\d:]/g, ''));
            setTimeError(null);
          }}
          aria-invalid={timeError !== null}
          className="field hit !min-h-7 !px-1 text-center text-sm tabular-nums"
        />
        <button type="submit" className="btn hit !min-h-7 !px-2 text-sm" disabled={time === ''}>{t('transport.go')}</button>
      </form>
      {timeError && <span role="alert" className="text-sm text-danger">{timeError}</span>}

      <div className="flex flex-1 justify-center">{extra}</div>

      <div className="flex items-center gap-2">
        <button type="button" className="btn hit !min-h-7 text-sm" onClick={onLive} disabled={live} title={t('transport.goLiveTitle')}>{t('transport.goLive')}</button>
        <details ref={shortcutsRef} className="relative" onKeyDown={closeOnEscape}>
          <summary className="btn hit !min-h-7 cursor-pointer list-none !px-2 text-sm" aria-label={t('transport.shortcuts')} title={t('transport.shortcuts')}>?</summary>
          <div className="absolute bottom-full right-0 z-30 mb-1 w-72 max-w-[calc(100vw-2rem)] rounded-lg border border-line bg-panel p-3 text-xs shadow-lg">
            <p className="mb-1 font-semibold">{t('transport.keysTitle')}</p>
            <dl className="grid grid-cols-[7.5rem_1fr] gap-y-1">
              {KEYS.map(([k, d]) => (
                <div key={k} className="contents">
                  <dt className="font-medium">{t(k)}</dt>
                  <dd className="text-muted">{t(d)}</dd>
                </div>
              ))}
            </dl>
            <p className="mt-2 text-muted">{t('transport.timelineHelp')}</p>
          </div>
        </details>
      </div>
    </div>
  );
}
