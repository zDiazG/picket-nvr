import { describe, expect, it } from 'vitest';
import type { Interval } from '../api/types.ts';
import { hourStart, hoursOf, itemFromHour } from './continuous.ts';
import { clipDetail, clipHeading } from './clips.ts';

const at = (s: string) => Date.parse(s);
const iv = (start: string, end: string, ids: string[] = ['00000000-0000-4000-8000-0000000000aa']): Interval =>
  ({ start_utc: start, end_utc: end, state: 'recorded', media_ids: ids }) as Interval;
const RANGE = { fromMs: at('2026-11-26T00:00:00Z'), toMs: at('2026-11-27T00:00:00Z') };

describe('24/7 hours', () => {
  it('finds the start of the hour in zones with whole and half-hour offsets', () => {
    expect(hourStart(at('2026-11-26T08:43:22.458Z'), 'America/Sao_Paulo')).toBe(at('2026-11-26T08:00:00Z'));
    // India is UTC+05:30, so its hours start at half past in UTC.
    expect(hourStart(at('2026-11-26T08:43:00Z'), 'Asia/Kolkata')).toBe(at('2026-11-26T08:30:00Z'));
  });

  it('cuts intervals into hours, counts covered time and holes, and leaves empty hours out', () => {
    const hours = hoursOf(
      [
        iv('2026-11-26T08:10:00Z', '2026-11-26T08:20:00Z', ['00000000-0000-4000-8000-000000000001']),
        iv('2026-11-26T08:30:00Z', '2026-11-26T09:15:00Z', ['00000000-0000-4000-8000-000000000002']),
        { start_utc: '2026-11-26T09:15:00Z', end_utc: '2026-11-26T11:00:00Z', state: 'gap' } as Interval,
      ],
      'UTC',
      RANGE,
    );
    expect(hours.map((h) => new Date(h.startMs).toISOString())).toEqual(['2026-11-26T09:00:00.000Z', '2026-11-26T08:00:00.000Z']);
    const eight = hours[1]!;
    expect(eight.coveredMs).toBe(40 * 60_000);
    expect(eight.gaps).toBe(1);
    expect(eight.firstMediaId).toBe('00000000-0000-4000-8000-000000000001');
    expect(hours[0]!.coveredMs).toBe(15 * 60_000);
    expect(hours[0]!.gaps).toBe(0);
  });

  it('keeps to the range asked for', () => {
    const hours = hoursOf([iv('2026-11-25T23:30:00Z', '2026-11-26T00:30:00Z')], 'UTC', RANGE);
    expect(hours).toHaveLength(1);
    expect(hours[0]!.coveredMs).toBe(30 * 60_000);
  });

  it('names the hour as SD and 24/7, and plays it as one playlist', () => {
    const [h] = hoursOf([iv('2026-11-26T08:00:00Z', '2026-11-26T08:47:00Z')], 'UTC', RANGE);
    const item = itemFromHour('cam01', h!);
    expect(clipHeading(item, 'cam01', 'UTC')).toBe('cam01 · 26/11/2026 08:00–09:00 · SD · 24/7');
    expect(clipDetail(item)).toBe('47 min · 24/7 recording');
    expect(item.playsAs).toBe('hls');
    expect(item.playUrl).toBe('/api/v1/cameras/cam01/playlist?from=2026-11-26T08%3A00%3A00Z&to=2026-11-26T09%3A00%3A00Z');
    expect(item.thumbUrl).toBe('/api/v1/media/00000000-0000-4000-8000-0000000000aa');
  });
});
