import { API_BASE, getCoverage, mediaUrl } from '../api/client.ts';
import type { Interval } from '../api/types.ts';
import type { ClipItem, ClipRange } from './clips.ts';
import { formatUtc, parseUtc, zonedParts } from './time.ts';

/**
 * The 24/7 recording of a camera as one item per hour of the instance time zone. Raw segments
 * are 5 to 10 minutes long and their edges move on every restart, so they are not shown one by
 * one; an hour plays as one HLS playlist across the segment joins.
 */

const HOUR = 3_600_000;

/** Start of the hour that holds `ms`, in the given time zone (zones with half-hour offsets included). */
export function hourStart(ms: number, timeZone: string): number {
  const p = zonedParts(ms, timeZone);
  return ms - ((p.minute * 60 + p.second) * 1000 + (((ms % 1000) + 1000) % 1000));
}

export interface ContinuousHour {
  startMs: number;
  endMs: number;
  /** Recorded milliseconds inside the hour. */
  coveredMs: number;
  /** Holes between recorded parts inside the hour. */
  gaps: number;
  /** First media of the hour, for the still picture. */
  firstMediaId: string | null;
}

/** Cuts the recorded intervals into hours. Hours with nothing recorded are left out. Newest first. */
export function hoursOf(intervals: Interval[], timeZone: string, range: ClipRange): ContinuousHour[] {
  const byHour = new Map<number, { covered: number; parts: number; first: string | null; firstAt: number }>();
  for (const iv of intervals) {
    if (iv.state !== 'recorded') continue;
    const from = Math.max(parseUtc(iv.start_utc), range.fromMs);
    const to = Math.min(parseUtc(iv.end_utc), range.toMs);
    let at = from;
    while (at < to) {
      const h = hourStart(at, timeZone);
      const end = Math.min(to, h + HOUR);
      const slot = byHour.get(h) ?? { covered: 0, parts: 0, first: null, firstAt: Infinity };
      slot.covered += end - at;
      slot.parts += 1;
      if (at < slot.firstAt) {
        slot.firstAt = at;
        slot.first = iv.media_ids?.[0] ?? slot.first;
      }
      byHour.set(h, slot);
      at = end;
    }
  }
  return [...byHour.entries()]
    .map(([h, s]) => ({ startMs: h, endMs: h + HOUR, coveredMs: s.covered, gaps: Math.max(0, s.parts - 1), firstMediaId: s.first }))
    .sort((a, b) => b.startMs - a.startMs);
}

export function hourPlaylistUrl(cameraId: string, startMs: number, endMs: number): string {
  const q = new URLSearchParams({ from: formatUtc(startMs), to: formatUtc(endMs) });
  return `${API_BASE}/cameras/${encodeURIComponent(cameraId)}/playlist?${q.toString()}`;
}

export function itemFromHour(cameraId: string, h: ContinuousHour): ClipItem {
  return {
    id: `continuous:${cameraId}:${h.startMs}`,
    kind: 'continuous',
    cameraId,
    label: '24/7',
    startMs: h.startMs,
    endMs: h.endMs,
    footageAvailable: true,
    downloadUrl: null,
    fileState: null,
    playUrl: hourPlaylistUrl(cameraId, h.startMs, h.endMs),
    playsAs: 'hls',
    thumbUrl: h.firstMediaId ? mediaUrl(h.firstMediaId) : undefined,
    quality: 'SD',
    recordedBy: { kind: 'system', name: null },
    coveredMs: h.coveredMs,
    gaps: h.gaps,
  };
}

/** The 24/7 hours of one camera over a range, newest first. One coverage request per camera. */
export async function loadContinuousHours(cameraId: string, range: ClipRange, timeZone: string, signal: AbortSignal): Promise<ClipItem[]> {
  const intervals = await getCoverage(cameraId, formatUtc(range.fromMs), formatUtc(range.toMs), signal);
  return hoursOf(intervals, timeZone, range).map((h) => itemFromHour(cameraId, h));
}
