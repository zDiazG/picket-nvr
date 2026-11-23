/**
 * The span of the timeline bar. The bar shows whole days: its left edge is midnight, two days
 * before the day under its right edge, so yesterday and the day before are always there in full,
 * and today is there up to now. Its right edge follows the present by a few hours, so the empty
 * part at the end reads as the future rather than as a gap. Panning moves the right edge.
 */
import { addDays, dayBounds, ymdOf } from './time.ts';

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;

/** Hours of the future shown after the present. */
export const FUTURE_MS = 4 * HOUR_MS;
/** Whole days shown before the day under the right edge. */
export const DAYS_BACK = 2;
/** How far back a pan may go. */
export const MAX_BACK_MS = 60 * DAY_MS;
export { DAY_MS };

export interface Span {
  startMs: number;
  endMs: number;
}

/** The bar for a right edge: midnight two days before its day, up to the edge. */
export function spanEnding(endMs: number, timeZone: string): Span {
  const startMs = dayBounds(addDays(ymdOf(endMs, timeZone), -DAYS_BACK), timeZone).startMs;
  return { startMs, endMs };
}

/** The right edge that follows the present: a few hours ahead of now. */
export function presentEnd(nowMs: number): number {
  return nowMs + FUTURE_MS;
}

/** The right edge that shows a whole day: the day's end plus a few hours, never past the present edge. */
export function edgeForDay(ymd: string, nowMs: number, timeZone: string): number {
  return Math.min(dayBounds(ymd, timeZone).endMs + FUTURE_MS, presentEnd(nowMs));
}

/** A right edge kept between how far back a pan may go and the present edge. */
export function clampEnd(endMs: number, nowMs: number): number {
  return Math.max(nowMs - MAX_BACK_MS, Math.min(endMs, presentEnd(nowMs)));
}
