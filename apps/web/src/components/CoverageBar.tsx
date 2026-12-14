import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { Interval } from '../api/types.ts';
import { clipDetail, clusterMarkers, type ClipItem, type MarkerGroup } from '../lib/clips.ts';
import { HOUR, MINUTE, buildBar, type BarSegment, fitTickLabels, fractionAt, formatClock, timeAtFraction, timelineTicks } from '../lib/time.ts';
import { ClipIcon } from './ClipIcon.tsx';
import { useT, tp } from '../i18n/index.ts';

interface Props {
  intervals: readonly Interval[];
  fromMs: number;
  toMs: number;
  /** Instants at or after this are in the future and cannot be played. */
  nowMs: number;
  timeZone: string;
  /** Current playback position, shown as a marker. */
  positionMs: number | null;
  onPick: (ms: number) => void;
  /** Clips and events to draw as markers above the bar. Nothing is drawn for an empty list. */
  items?: readonly ClipItem[];
  /** Moves the bar's span by this many milliseconds: a drag on the bar, or the keys past its edges. */
  onPan?: (deltaMs: number) => void;
}

const COLOR = { recorded: 'bg-rec', uncertain: 'bg-unc', gap: 'bg-gap' } as const;
/** A quarter thinner than the 36 px bar it replaces. */
const BAR_HEIGHT = 27;
const FALLBACK_WIDTH = 720;
/** Pixels a press may move before it counts as a drag rather than a click. */
const DRAG_PX = 5;

/** Width of an element in CSS pixels, kept current while it resizes. */
function useWidth(ref: React.RefObject<HTMLElement | null>): number {
  const [w, setW] = useState(FALLBACK_WIDTH);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setW(el.clientWidth || FALLBACK_WIDTH);
    read();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
  return w;
}

const TICK_CLASS = { day: 'h-3 w-px bg-fg', hour: 'h-2 w-px bg-muted', minor: 'h-1 w-px bg-line' } as const;

function describeGroup(g: MarkerGroup, timeZone: string): string {
  const first = g.items[0];
  if (!first) return '';
  const at = formatClock(g.ms, timeZone);
  if (g.items.length === 1) return `${clipDetail(first)}, ${at}`;
  return tp('coverage.groupCount', g.items.length, { at });
}

/** The first moment and the last end of a group, as the clock reads them, for its hover label. */
function spanText(g: MarkerGroup, timeZone: string): string {
  const starts = g.items.map((i) => i.startMs);
  const ends = g.items.map((i) => i.endMs ?? i.startMs);
  const from = formatClock(Math.min(...starts), timeZone, false);
  const to = formatClock(Math.max(...ends), timeZone, false);
  return from === to ? from : `${from}–${to}`;
}

const SPEAKER_MARK = 'M4 9h4l5-4v14l-5-4H4z M16.5 9.5l5 5 M21.5 9.5l-5 5';
/** Bars narrower than this show the lane alone; the speaker marks need the room. */
const MARK_MIN_WIDTH = 640;
const MARK_GAP_PX = 28;

/**
 * Recorded time whose audio is missing: a thin muted lane directly under the bar, where the bar has
 * such spans. A small crossed speaker hangs below the lane where each stretch starts, when the bar is
 * wide enough to fit it. The row keeps its height either way, so the bar does not move when a lane
 * appears.
 */
function NoAudioLane({ segments, width }: { segments: readonly BarSegment[]; width: number }) {
  const runs = segments.filter((s) => s.silent);
  const starts = segments.filter((s, i) => s.silent && !segments[i - 1]?.silent);
  const marks: BarSegment[] = [];
  if (width >= MARK_MIN_WIDTH) {
    let last = -Infinity;
    for (const s of starts) {
      const px = (s.leftPct / 100) * width;
      if (px - last >= MARK_GAP_PX) { marks.push(s); last = px; }
    }
  }
  return (
    <div className="relative mb-1 mt-1 h-[14px]" aria-hidden="true" data-testid="no-audio-lane">
      {runs.map((s) => (
        <i key={s.startMs} className="absolute left-0 top-0 block h-[3px] bg-muted" style={{ left: `${s.leftPct}%`, width: `${s.widthPct}%` }} />
      ))}
      {marks.map((s) => (
        <svg
          key={`mark-${s.startMs}`}
          viewBox="0 0 24 24"
          width="10"
          height="10"
          className="absolute top-[4px] text-muted"
          style={{ left: `${s.leftPct}%` }}
          fill="none"
          stroke="currentColor"
          strokeWidth="2.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d={SPEAKER_MARK} />
        </svg>
      ))}
    </div>
  );
}

export function CoverageBar({ intervals, fromMs, toMs, nowMs, timeZone, positionMs, onPick, items = [], onPan }: Props) {
  const tr = useT();
  const barRef = useRef<HTMLDivElement>(null);
  const width = useWidth(barRef);
  /** A press on the bar: where it started and where the last move was, to tell a click from a drag. */
  const press = useRef<{ x: number; moved: boolean } | null>(null);
  const segments = useMemo(() => buildBar(intervals, fromMs, toMs), [intervals, fromMs, toMs]);
  const ticks = useMemo(() => timelineTicks(fromMs, toMs, timeZone, width), [fromMs, toMs, timeZone, width]);
  const labelled = useMemo(() => fitTickLabels(ticks, width), [ticks, width]);
  const groups = useMemo(() => clusterMarkers(items, fromMs, toMs, width), [items, fromMs, toMs, width]);
  const [hover, setHover] = useState<number | null>(null);
  /** Where the keyboard cursor is, once the bar has focus. */
  const [cursor, setCursor] = useState<number | null>(null);

  // The last playable second: the bar's future part cannot be played.
  const latest = Math.min(toMs, nowMs) - 1000;
  const futureFrom = nowMs < toMs ? fractionAt(nowMs, fromMs, toMs) * 100 : 100;
  const shown = hover ?? cursor;
  const inside = (ms: number) => ms >= fromMs && ms <= toMs;

  function fractionOf(e: PointerEvent<HTMLElement>): number {
    const r = e.currentTarget.getBoundingClientRect();
    return r.width > 0 ? (e.clientX - r.left) / r.width : 0;
  }

  const clamp = (ms: number) => Math.min(Math.max(ms, fromMs), Math.max(fromMs, latest));

  function onKey(e: KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const at = cursor ?? (positionMs !== null && inside(positionMs) ? positionMs : latest);
    const fine = e.shiftKey ? 10 * MINUTE : MINUTE;
    let next: number;
    switch (e.key) {
      case 'ArrowLeft': next = at - fine; break;
      case 'ArrowRight': next = at + fine; break;
      case 'PageDown': next = at - HOUR; break;
      case 'PageUp': next = at + HOUR; break;
      case 'Home': next = fromMs; break;
      case 'End': next = latest; break;
      case 'Enter':
      case ' ':
        e.preventDefault();
        if (shown !== null && shown <= latest) onPick(shown);
        return;
      default:
        return;
    }
    e.preventDefault();
    // Past an edge the keys pan the span instead of stopping at it.
    if (onPan && next < fromMs) {
      onPan(next - fromMs);
      setCursor(Math.floor(next / 1000) * 1000);
      return;
    }
    if (onPan && next > toMs && next <= nowMs) {
      onPan(next - toMs);
      setCursor(Math.floor(next / 1000) * 1000);
      return;
    }
    setCursor(Math.floor(clamp(next) / 1000) * 1000);
  }

  const valueMs = clamp(shown ?? positionMs ?? latest);
  const readoutLeft = shown !== null ? fractionAt(shown, fromMs, toMs) * 100 : null;

  return (
    <div className="select-none">
      {groups.length > 0 && (
        <div className="relative mb-1 h-10" role="group" aria-label={tr('coverage.markersAria')} data-testid="markers">
          {groups.map((g, i) => {
            const first = g.items[0];
            if (!first) return null;
            const next = groups[i + 1];
            const roomPx = next ? ((next.leftPct - g.leftPct) / 100) * width : Infinity;
            const text = describeGroup(g, timeZone);
            return (
              <button
                key={first.id}
                type="button"
                aria-label={tr('coverage.markerAria', { text })}
                onClick={() => onPick(g.ms)}
                className={`group absolute top-0 flex -translate-x-1/2 flex-col items-center rounded-md ${
                  first.footageAvailable ? '' : 'opacity-50'
                }`}
                style={{ left: `${g.leftPct}%` }}
                data-testid="marker"
              >
                <span
                  className={`grid h-6 w-6 place-items-center rounded border bg-panel2 text-fg group-hover:border-accent group-focus-visible:border-accent ${
                    first.kind === 'manual' ? 'border-accent' : 'border-line'
                  }`}
                >
                  <ClipIcon kind={first.kind} label={first.label} size={14} />
                </span>
                {g.items.length > 1 && (
                  <span
                    className="absolute -right-1.5 -top-1.5 grid h-3.5 min-w-3.5 place-items-center rounded-full bg-accent px-0.5 text-[9px] font-semibold leading-none text-accent-fg"
                    data-testid="marker-count"
                  >
                    {g.items.length}
                  </span>
                )}
                {roomPx >= 44 && (
                  <span className="mt-0.5 text-[10px] leading-none tabular-nums text-muted" aria-hidden="true">
                    {formatClock(g.ms, timeZone, false)}
                  </span>
                )}
                <span
                  role="tooltip"
                  className="pointer-events-none absolute bottom-full left-1/2 z-30 mb-1 hidden -translate-x-1/2 whitespace-nowrap rounded border border-line bg-panel px-2 py-1 text-xs text-fg shadow-lg group-hover:block group-focus-visible:block"
                >
                  {spanText(g, timeZone)} · {text.replace(/, [\d:]+$/, '')}
                </span>
              </button>
            );
          })}
        </div>
      )}
      <div
        ref={barRef}
        role="slider"
        tabIndex={0}
        aria-label={tr('coverage.sliderAria')}
        aria-valuemin={Math.floor(fromMs / 1000)}
        aria-valuemax={Math.floor(Math.max(fromMs, latest) / 1000)}
        aria-valuenow={Math.floor(valueMs / 1000)}
        aria-valuetext={formatClock(valueMs, timeZone)}
        className="relative cursor-pointer touch-pan-y overflow-hidden rounded border border-line bg-panel2"
        style={{ height: BAR_HEIGHT }}
        onPointerDown={(e) => {
          if (e.button === 0) press.current = { x: e.clientX, moved: false };
        }}
        onPointerMove={(e) => {
          const p = press.current;
          if (p) {
            // A drag moves the span with the pointer; a plain move only shows the time under it.
            const dx = e.clientX - p.x;
            if (!p.moved && Math.abs(dx) < DRAG_PX) return;
            p.moved = true;
            p.x = e.clientX;
            setHover(null);
            if (onPan && width > 0) onPan(-dx * ((toMs - fromMs) / width));
            return;
          }
          setHover(timeAtFraction(fractionOf(e), fromMs, toMs));
        }}
        onPointerLeave={() => setHover(null)}
        onPointerCancel={() => {
          press.current = null;
        }}
        onPointerUp={(e) => {
          const p = press.current;
          press.current = null;
          if (p?.moved) return;   // the end of a drag is not a pick
          const ms = timeAtFraction(fractionOf(e), fromMs, toMs);
          if (ms < nowMs) onPick(ms);
        }}
        onKeyDown={onKey}
        onFocus={() => setCursor((c) => c ?? Math.floor(clamp(positionMs !== null && inside(positionMs) ? positionMs : latest) / 1000) * 1000)}
        onBlur={() => setCursor(null)}
        // A mouse click must not take focus, or the page shortcuts would stop working after it.
        onMouseDown={(e) => e.preventDefault()}
        data-testid="coverage-bar"
      >
        {segments.map((s) => (
          <div
            key={s.startMs}
            data-state={s.state}
            data-silent={s.silent ? 'true' : undefined}
            className={`absolute inset-y-0 ${COLOR[s.state]}`}
            style={{ left: `${s.leftPct}%`, width: `${s.widthPct}%` }}
          />
        ))}
        {futureFrom < 100 && (
          <div
            className="absolute inset-y-0 bg-panel2"
            style={{ left: `${futureFrom}%`, right: 0, backgroundImage: 'repeating-linear-gradient(135deg, transparent 0 4px, var(--line) 4px 5px)' }}
            data-testid="future"
          />
        )}
        {positionMs !== null && positionMs >= fromMs && positionMs <= toMs && (
          <div
            className="absolute inset-y-0 w-0.5 bg-fg"
            style={{ left: `${fractionAt(positionMs, fromMs, toMs) * 100}%` }}
            data-testid="position"
          />
        )}
        {shown !== null && (
          <div
            className="pointer-events-none absolute inset-y-0 w-px bg-accent"
            style={{ left: `${fractionAt(shown, fromMs, toMs) * 100}%` }}
            data-testid="cursor"
          />
        )}
      </div>
      <NoAudioLane segments={segments} width={width} />
      <div className="relative h-3" aria-hidden="true" data-testid="ticks">
        {ticks.map((t) => (
          <i key={`${t.kind}-${t.ms}`} data-kind={t.kind} className={`absolute top-0 block ${TICK_CLASS[t.kind]}`} style={{ left: `${t.leftPct}%` }} />
        ))}
      </div>
      <div className="relative h-4 text-[11px] text-muted" aria-hidden="true">
        {labelled.map((t) =>
          t.label ? (
            <span
              key={`${t.kind}-${t.ms}`}
              className={`absolute whitespace-nowrap ${t.leftPct === 0 ? '' : t.leftPct === 100 ? '-translate-x-full' : '-translate-x-1/2'} ${t.kind === 'day' ? 'font-semibold text-fg' : ''}`}
              style={{ left: `${t.leftPct}%` }}
            >
              {t.label}
            </span>
          ) : null,
        )}
        {shown !== null && readoutLeft !== null && (
          <span
            className="absolute -top-0.5 z-10 -translate-x-1/2 rounded border border-line bg-panel px-1.5 py-0.5 font-medium tabular-nums text-fg shadow"
            style={{ left: `${Math.min(94, Math.max(6, readoutLeft))}%` }}
            data-testid="readout"
          >
            {formatClock(shown, timeZone)}
          </span>
        )}
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
        <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm bg-rec" /> {tr('coverage.recorded')}</span>
        <span className="inline-flex items-center gap-1"><i className="block h-[3px] w-3 bg-muted" /> {tr('coverage.noAudio')}</span>
        <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm bg-unc" /> {tr('coverage.uncertain')}</span>
        <span className="inline-flex items-center gap-1"><i className="h-2 w-3 rounded-sm bg-gap" /> {tr('coverage.gap')}</span>
      </div>
    </div>
  );
}
