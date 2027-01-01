import { describe, expect, it } from 'vitest';
import { FUTURE_MS, clampEnd, edgeForDay, presentEnd, spanEnding } from './window.ts';

const TZ = 'America/Sao_Paulo';
// 22 Nov 2026 03:00 in Sao Paulo (UTC-3): the moment the timeline was being read.
const NOW = Date.parse('2026-11-22T06:00:00Z');

describe('the timeline span', () => {
  it('starts at midnight two days before the day under its right edge, the way the timeline is meant to read', () => {
    const span = spanEnding(presentEnd(NOW), TZ);
    expect(new Date(span.startMs).toISOString()).toBe('2026-11-20T03:00:00.000Z');   // 20 Nov 00:00 local
    expect(span.endMs).toBe(presentEnd(NOW));
  });

  it('keeps the present a few hours ahead, the part after it being the future', () => {
    expect(presentEnd(NOW) - NOW).toBe(FUTURE_MS);
  });

  it('shows a whole day in full when asked for it, with the next day only as far as the present', () => {
    const yesterday = edgeForDay('2026-11-21', NOW, TZ);
    expect(new Date(yesterday).toISOString()).toBe('2026-11-22T07:00:00.000Z');   // 21 Nov 24:00 + 4 h
    expect(edgeForDay('2026-11-22', NOW, TZ)).toBe(presentEnd(NOW));
  });

  it('never pans past the present or further back than the limit', () => {
    expect(clampEnd(NOW + 10 * 86_400_000, NOW)).toBe(presentEnd(NOW));
    expect(clampEnd(NOW - 365 * 86_400_000, NOW)).toBe(NOW - 60 * 86_400_000);
    expect(clampEnd(NOW - 86_400_000, NOW)).toBe(NOW - 86_400_000);
  });

  it('moves on to the next pair of days when the future edge crosses midnight', () => {
    const late = Date.parse('2026-11-22T23:30:00Z');   // 20:30 local, the 22nd: the edge is 00:30 on the 23rd
    const span = spanEnding(presentEnd(late), TZ);
    expect(new Date(span.startMs).toISOString()).toBe('2026-11-21T03:00:00.000Z');   // 21 Nov 00:00 local
  });
});
