import { useSyncExternalStore } from 'react';
import type { Interval } from '../api/types.ts';
import { audioComplete } from './archiveRun.ts';
import { API_BASE } from '../api/client.ts';
import { locale } from '../i18n/index.ts';

/** The clock, in one place so callers outside render can read it. */
export const nowMs = (): number => Date.now();

export const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
export const DAY = 24 * HOUR;
/** The playlist route answers at most 24 hours per query. */
export const MAX_PLAYLIST_SPAN = DAY;

// --- time zones -----------------------------------------------------------

const dtfCache = new Map<string, Intl.DateTimeFormat>();

function formatter(timeZone: string): Intl.DateTimeFormat {
  let f = dtfCache.get(timeZone);
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
    dtfCache.set(timeZone, f);
  }
  return f;
}

export interface ZonedParts {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
}

export function zonedParts(ms: number, timeZone: string): ZonedParts {
  const out: Record<string, number> = {};
  for (const p of formatter(timeZone).formatToParts(new Date(ms))) {
    if (p.type !== 'literal') out[p.type] = Number(p.value);
  }
  return {
    year: out.year ?? 0,
    month: out.month ?? 0,
    day: out.day ?? 0,
    hour: out.hour ?? 0,
    minute: out.minute ?? 0,
    second: out.second ?? 0,
  };
}

/** Offset of the zone from UTC at an instant, in milliseconds (east is positive). */
export function tzOffsetMs(ms: number, timeZone: string): number {
  const p = zonedParts(ms, timeZone);
  const asUtc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
  return asUtc - Math.floor(ms / 1000) * 1000;
}

/** The instant at which the wall clock of the zone shows the given local time. */
export function zonedTimeToUtc(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute: number,
  timeZone: string,
): number {
  const guess = Date.UTC(year, month - 1, day, hour, minute);
  const first = guess - tzOffsetMs(guess, timeZone);
  return guess - tzOffsetMs(first, timeZone);
}

/** An instant as the value of a datetime-local input, in the given zone. */
export function toLocalInput(ms: number, timeZone: string, seconds = false): string {
  const p = zonedParts(ms, timeZone);
  const two = (n: number) => String(n).padStart(2, '0');
  const minute = `${p.year}-${two(p.month)}-${two(p.day)}T${two(p.hour)}:${two(p.minute)}`;
  return seconds ? `${minute}:${two(new Date(ms).getUTCSeconds())}` : minute;
}

/** The UTC timestamp of a datetime-local value, with or without seconds, in the given zone. */
export function fromLocalInput(value: string, timeZone: string): string {
  const [y = 0, mo = 0, d = 0, h = 0, mi = 0, s = 0] = value.split(/\D/).map(Number);
  return new Date(zonedTimeToUtc(y, mo, d, h, mi, timeZone) + s * 1000).toISOString();
}

export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

/** True when the browser knows the IANA zone name ("UTC", "America/Sao_Paulo"). */
export function isTimeZone(name: string): boolean {
  if (!name || name !== name.trim()) return false;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: name });
    return true;
  } catch {
    return false;
  }
}

/** Zones offered in the settings menu; any other IANA name can be typed. */
export const COMMON_TIME_ZONES: readonly string[] = [
  'UTC',
  'America/Sao_Paulo',
  'America/Argentina/Buenos_Aires',
  'America/Bogota',
  'America/Mexico_City',
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Los_Angeles',
  'Europe/London',
  'Europe/Lisbon',
  'Europe/Paris',
  'Europe/Berlin',
  'Africa/Johannesburg',
  'Asia/Dubai',
  'Asia/Kolkata',
  'Asia/Shanghai',
  'Asia/Tokyo',
  'Australia/Sydney',
];

// The instance zone the hub serves (Appearance.time_zone). Null until it is loaded, or when the
// browser does not know it; the browser's own zone applies then.
let instanceZone: string | null = null;
const zoneListeners = new Set<() => void>();

export function setInstanceTimeZone(zone: string | null | undefined): void {
  const next = zone && isTimeZone(zone) ? zone : null;
  if (next === instanceZone) return;
  instanceZone = next;
  for (const l of zoneListeners) l();
}

/** The zone times are shown in: the instance zone when loaded, otherwise the browser's. */
export function displayTimeZone(): string {
  return instanceZone ?? browserTimeZone();
}

function subscribeZone(l: () => void): () => void {
  zoneListeners.add(l);
  return () => zoneListeners.delete(l);
}

/** displayTimeZone() for a component, which renders again when the instance zone arrives or changes. */
export function useTimeZone(): string {
  return useSyncExternalStore(subscribeZone, displayTimeZone, displayTimeZone);
}

// --- calendar days --------------------------------------------------------

const YMD = /^(\d{4})-(\d{2})-(\d{2})$/;

export function parseYmd(ymd: string): { year: number; month: number; day: number } {
  const m = YMD.exec(ymd);
  if (!m) throw new RangeError(`not a YYYY-MM-DD date: ${ymd}`);
  return { year: Number(m[1]), month: Number(m[2]), day: Number(m[3]) };
}

export function ymdOf(ms: number, timeZone: string): string {
  const p = zonedParts(ms, timeZone);
  return `${String(p.year).padStart(4, '0')}-${String(p.month).padStart(2, '0')}-${String(p.day).padStart(2, '0')}`;
}

export function addDays(ymd: string, n: number): string {
  const { year, month, day } = parseYmd(ymd);
  const d = new Date(Date.UTC(year, month - 1, day + n));
  return `${String(d.getUTCFullYear()).padStart(4, '0')}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
}

/**
 * The day a bar edge shows. An edge sits `paddingMs` past the end of its day (the bar shows a few
 * hours of the future), so the day is the one that holds the moment just before that padding.
 */
export function dayOfEdge(endMs: number, paddingMs: number, timeZone: string): string {
  return ymdOf(endMs - paddingMs - 1, timeZone);
}

export interface DayBounds {
  startMs: number;
  /** Start of the next local day; the range is half-open. 23 to 25 hours after start across DST. */
  endMs: number;
}

export function dayBounds(ymd: string, timeZone: string): DayBounds {
  const a = parseYmd(ymd);
  const b = parseYmd(addDays(ymd, 1));
  return {
    startMs: zonedTimeToUtc(a.year, a.month, a.day, 0, 0, timeZone),
    endMs: zonedTimeToUtc(b.year, b.month, b.day, 0, 0, timeZone),
  };
}

// --- RFC 3339 -------------------------------------------------------------

/** Contract format: UTC, ending in Z, whole seconds. */
export function formatUtc(ms: number): string {
  return new Date(Math.floor(ms / 1000) * 1000).toISOString().replace('.000Z', 'Z');
}

export function parseUtc(s: string): number {
  const ms = Date.parse(s);
  if (Number.isNaN(ms)) throw new RangeError(`not a timestamp: ${s}`);
  return ms;
}

// --- coverage bar ---------------------------------------------------------

export type BarState = Interval['state'];

export interface BarSegment {
  state: BarState;
  /** Recorded time whose audio is missing for the whole span. Only set on `recorded` segments. */
  silent?: boolean;
  startMs: number;
  endMs: number;
  /** Position within the bar, 0 to 100. */
  leftPct: number;
  widthPct: number;
}

const PRIORITY: Record<BarState, number> = { gap: 0, uncertain: 1, recorded: 2 };

/**
 * Turns the intervals the hub reports into a gapless run of segments across
 * [fromMs, toMs). Time the hub did not mention is a gap, so a missing interval is
 * visible rather than silently skipped. Overlaps resolve to recorded, then
 * uncertain, then gap. Neighbours with the same state are merged.
 */
export function buildBar(intervals: readonly Interval[], fromMs: number, toMs: number): BarSegment[] {
  if (!(toMs > fromMs)) return [];
  const span = toMs - fromMs;

  // `segment` entries carry the audio flag of one coverage segment; the interval entry only sets the state.
  const clipped: { s: number; e: number; state: BarState; segment: boolean; silent: boolean }[] = [];
  const cuts = new Set<number>([fromMs, toMs]);
  const add = (s0: number, e0: number, state: BarState, segment: boolean, silent: boolean) => {
    const s = Math.max(s0, fromMs);
    const e = Math.min(e0, toMs);
    if (e <= s) return;
    clipped.push({ s, e, state, segment, silent });
    cuts.add(s);
    cuts.add(e);
  };
  for (const iv of intervals) {
    add(parseUtc(iv.start_utc), parseUtc(iv.end_utc), iv.state, false, false);
    for (const seg of iv.segments ?? []) {
      const s0 = parseUtc(seg.start_utc);
      add(s0, s0 + seg.duration_ms, iv.state, true, !audioComplete(seg));
    }
  }
  const points = [...cuts].sort((a, b) => a - b);

  const raw: { state: BarState; silent: boolean; startMs: number; endMs: number }[] = [];
  for (let i = 0; i + 1 < points.length; i++) {
    const a = points[i] as number;
    const b = points[i + 1] as number;
    let state: BarState = 'gap';
    for (const c of clipped) {
      if (c.s <= a && c.e >= b && PRIORITY[c.state] > PRIORITY[state]) state = c.state;
    }
    // Recorded time is silent only when every recorded interval covering it lacks audio; any
    // covering interval with audio makes the span audible.
    const covering = clipped.filter((c) => c.segment && c.state === 'recorded' && c.s <= a && c.e >= b);
    const silent = state === 'recorded' && covering.length > 0 && covering.every((c) => c.silent);
    const last = raw[raw.length - 1];
    if (last && last.state === state && last.silent === silent) last.endMs = b;
    else raw.push({ state, silent, startMs: a, endMs: b });
  }

  return raw.map(({ silent, ...r }) => ({
    ...r,
    ...(silent ? { silent: true } : {}),
    leftPct: ((r.startMs - fromMs) / span) * 100,
    widthPct: ((r.endMs - r.startMs) / span) * 100,
  }));
}

/** Share of the range with verified media, 0 to 1. */
export function recordedShare(segments: readonly BarSegment[]): number {
  let rec = 0;
  let all = 0;
  for (const s of segments) {
    all += s.endMs - s.startMs;
    if (s.state === 'recorded') rec += s.endMs - s.startMs;
  }
  return all === 0 ? 0 : rec / all;
}

export function fractionAt(ms: number, fromMs: number, toMs: number): number {
  return Math.min(1, Math.max(0, (ms - fromMs) / (toMs - fromMs)));
}

/** Instant under a pointer at fraction f of the bar, rounded down to the second. */
export function timeAtFraction(f: number, fromMs: number, toMs: number): number {
  const clamped = Math.min(1, Math.max(0, f));
  return Math.floor((fromMs + clamped * (toMs - fromMs)) / 1000) * 1000;
}

export interface Tick {
  ms: number;
  leftPct: number;
  label: string;
}

/** Ticks on whole local hours (every `stepHours`), labelled with the local hour. */
export function hourTicks(fromMs: number, toMs: number, timeZone: string, stepHours = 3): Tick[] {
  const out: Tick[] = [];
  const span = toMs - fromMs;
  // Offsets are multiples of 15 minutes (Nepal is +05:45), so local hours fall on a 15 minute grid in UTC.
  const step = 15 * MINUTE;
  const first = Math.ceil(fromMs / step) * step;
  for (let t = first; t < toMs; t += step) {
    const p = zonedParts(t, timeZone);
    if (p.minute !== 0 || p.hour % stepHours !== 0) continue;
    out.push({ ms: t, leftPct: ((t - fromMs) / span) * 100, label: String(p.hour).padStart(2, '0') });
  }
  return out;
}

// --- archive playback -----------------------------------------------------

export interface Window {
  fromMs: number;
  toMs: number;
}

/**
 * The range asked from the playlist route when the user picks a start: up to the
 * end of the chosen day, never past now, never more than 24 hours.
 */
export function archiveWindow(startMs: number, dayEndMs: number, nowMs: number): Window | null {
  const fromMs = Math.floor(startMs / 1000) * 1000;
  const toMs = Math.floor(Math.min(dayEndMs, nowMs, fromMs + MAX_PLAYLIST_SPAN) / 1000) * 1000;
  return toMs > fromMs ? { fromMs, toMs } : null;
}

/** Same-origin URL of the HLS playlist of a camera over [fromMs, toMs). */
export function playlistUrl(cameraId: string, fromMs: number, toMs: number): string {
  const q = new URLSearchParams({ from: formatUtc(fromMs), to: formatUtc(toMs) });
  return `${API_BASE}/cameras/${encodeURIComponent(cameraId)}/playlist?${q.toString()}`;
}

/** Moves a playback position by a number of seconds; it never goes past one second before now. */
export function jump(currentMs: number, deltaSeconds: number, nowMs: number): number {
  return Math.min(currentMs + deltaSeconds * 1000, nowMs - 1000);
}

export function formatClock(ms: number, timeZone: string, seconds = true): string {
  const p = zonedParts(ms, timeZone);
  const hm = `${String(p.hour).padStart(2, '0')}:${String(p.minute).padStart(2, '0')}`;
  return seconds ? `${hm}:${String(p.second).padStart(2, '0')}` : hm;
}

// --- timeline scale -------------------------------------------------------

export interface TimelineTick {
  ms: number;
  leftPct: number;
  /** `day` is a local midnight; `hour` a whole local hour; `minor` a division inside the hour. */
  kind: 'day' | 'hour' | 'minor';
  /** Text under the tick, or null when the scale is too dense to carry one. */
  label: string | null;
}

/** Narrowest gap between two labels, and between two minor ticks, in CSS pixels. */
const LABEL_GAP_PX = 34;
const MINOR_GAP_PX = 12;
/** Hour labels stay this far from an edge, where the date labels sit. */
const EDGE_CLEAR_PX = 48;
const LABEL_EVERY_HOURS = [1, 2, 3, 4, 6, 12] as const;
const MINOR_MINUTES = [5, 10, 15, 30] as const;

export function formatDay(ms: number, timeZone: string): string {
  return new Intl.DateTimeFormat(locale(), { timeZone, day: 'numeric', month: 'short' }).format(new Date(ms));
}

/**
 * The scale under the timeline for [fromMs, toMs) drawn `widthPx` wide: a tick on every
 * local hour, a label on as many of them as fit, finer ticks inside the hour when each
 * division is wide enough, and the day boundaries with their date. The edges of the range
 * always count as day boundaries, so the viewer sees which day the bar shows.
 */
export function timelineTicks(fromMs: number, toMs: number, timeZone: string, widthPx: number): TimelineTick[] {
  const span = toMs - fromMs;
  if (!(span > 0)) return [];
  const pxPerHour = (widthPx / span) * HOUR;
  const labelEvery = LABEL_EVERY_HOURS.find((n) => pxPerHour * n >= LABEL_GAP_PX) ?? 12;
  const minor = MINOR_MINUTES.find((m) => (pxPerHour * m) / 60 >= MINOR_GAP_PX) ?? null;
  const pct = (ms: number) => ((ms - fromMs) / span) * 100;

  const out: TimelineTick[] = [];
  // Offsets are multiples of 15 minutes, so every local multiple of 5 minutes is on a 5 minute UTC grid.
  const step = 5 * MINUTE;
  for (let t = Math.ceil(fromMs / step) * step; t < toMs; t += step) {
    const p = zonedParts(t, timeZone);
    if (p.minute === 0) {
      if (p.hour === 0) out.push({ ms: t, leftPct: pct(t), kind: 'day', label: formatDay(t, timeZone) });
      else {
        const x = (pct(t) / 100) * widthPx;
        const clear = x >= EDGE_CLEAR_PX && widthPx - x >= EDGE_CLEAR_PX;
        out.push({ ms: t, leftPct: pct(t), kind: 'hour', label: clear && p.hour % labelEvery === 0 ? String(p.hour).padStart(2, '0') : null });
      }
    } else if (minor !== null && p.minute % minor === 0) {
      out.push({ ms: t, leftPct: pct(t), kind: 'minor', label: null });
    }
  }
  if (out[0]?.ms !== fromMs) out.unshift({ ms: fromMs, leftPct: 0, kind: 'day', label: formatDay(fromMs, timeZone) });
  // The far edge starts the next day.
  out.push({ ms: toMs, leftPct: 100, kind: 'day', label: formatDay(toMs, timeZone) });
  return out;
}

/**
 * Keeps the tick labels that fit: a label is dropped when its estimated box would touch a label
 * already kept. Edge labels win, then day labels, then hour labels, so the date at either end of
 * the bar is never removed for an hour. The estimate is a character width times the text length.
 */
export function fitTickLabels(ticks: readonly TimelineTick[], widthPx: number, charPx = 7, gapPx = 6): TimelineTick[] {
  const boxOf = (t: TimelineTick, text: string): [number, number] => {
    const w = text.length * charPx;
    const x = (t.leftPct / 100) * widthPx;
    if (t.leftPct === 0) return [x, x + w];
    if (t.leftPct === 100) return [x - w, x];
    return [x - w / 2, x + w / 2];
  };
  const rank = (t: TimelineTick) => (t.leftPct === 100 ? 0 : t.leftPct === 0 ? 1 : t.kind === 'day' ? 2 : 3);
  const order = ticks.map((_, i) => i).filter((i) => ticks[i]?.label).sort((a, b) => rank(ticks[a]!) - rank(ticks[b]!) || a - b);
  const kept: [number, number][] = [];
  const out = ticks.map((t) => ({ ...t }));
  for (const i of order) {
    const t = out[i]!;
    const box = boxOf(t, t.label ?? '');
    const clash = kept.some(([a, b]) => box[0] < b + gapPx && a < box[1] + gapPx);
    if (clash) t.label = null;
    else kept.push(box);
  }
  return out;
}

/** The instant a typed local time ("14:05" or "14:05:30") means on the local day `ymd`, or null when it is not a time. */
export function parseClock(text: string, ymd: string, timeZone: string): number | null {
  const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text.trim());
  if (!m) return null;
  const [h, mi, s] = [Number(m[1]), Number(m[2]), Number(m[3] ?? 0)];
  if (h > 23 || mi > 59 || s > 59) return null;
  const { year, month, day } = parseYmd(ymd);
  return zonedTimeToUtc(year, month, day, h, mi, timeZone) + s * 1000;
}

// --- typed durations ------------------------------------------------------

/** Longest step the transport accepts: one day. */
export const MAX_STEP_SECONDS = 86_400;

/**
 * "90", "90s", "5m", "5 min", "2h" or "1.5h" as whole seconds, or null when it is not a
 * duration of at least one second and at most a day. A bare number counts as seconds.
 */
export function parseDuration(text: string): number | null {
  const m = /^(\d+(?:\.\d+)?)\s*(s|sec|secs|m|min|mins|h|hr|hrs)?$/i.exec(text.trim());
  if (!m) return null;
  const unit = (m[2] ?? 's').toLowerCase();
  const factor = unit.startsWith('h') ? 3600 : unit.startsWith('m') ? 60 : 1;
  const seconds = Math.round(Number(m[1]) * factor);
  return seconds >= 1 && seconds <= MAX_STEP_SECONDS ? seconds : null;
}

/** 10 -> "10 s", 90 -> "90 s", 600 -> "10 min", 5400 -> "90 min", 7200 -> "2 h". */
export function formatDuration(seconds: number): string {
  if (seconds % 3600 === 0) return `${seconds / 3600}h`;
  if (seconds % 60 === 0) return `${seconds / 60}min`;
  return `${seconds}s`;
}
