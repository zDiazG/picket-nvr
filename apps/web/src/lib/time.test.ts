import { describe, expect, it } from 'vitest';
import type { Interval } from '../api/types.ts';
import { FUTURE_MS, edgeForDay, presentEnd } from './window.ts';
import {
  DAY,
  HOUR,
  MINUTE,
  addDays,
  archiveWindow,
  buildBar,
  dayBounds,
  dayOfEdge,
  fractionAt,
  formatUtc,
  formatDuration,
  parseClock,
  parseDuration,
  fitTickLabels,
  type TimelineTick,
  timelineTicks,
  hourTicks,
  jump,
  parseUtc,
  playlistUrl,
  recordedShare,
  timeAtFraction,
  tzOffsetMs,
  ymdOf,
  zonedTimeToUtc,
} from './time.ts';

const iv = (start: string, end: string, state: Interval['state'] = 'recorded'): Interval => ({
  start_utc: start,
  end_utc: end,
  state,
});

describe('time zones and day boundaries', () => {
  it('a UTC day is 24 hours from midnight to midnight', () => {
    const b = dayBounds('2026-11-14', 'UTC');
    expect(formatUtc(b.startMs)).toBe('2026-11-14T00:00:00Z');
    expect(b.endMs - b.startMs).toBe(DAY);
  });

  it('a zone west of UTC starts its day later in UTC', () => {
    const b = dayBounds('2026-11-14', 'America/Sao_Paulo');
    expect(formatUtc(b.startMs)).toBe('2026-11-14T03:00:00Z');
    expect(formatUtc(b.endMs)).toBe('2026-11-15T03:00:00Z');
  });

  it('handles a half-hour offset', () => {
    const b = dayBounds('2026-11-14', 'Asia/Kolkata');
    expect(formatUtc(b.startMs)).toBe('2026-11-13T18:30:00Z');
    expect(tzOffsetMs(b.startMs, 'Asia/Kolkata')).toBe(5.5 * HOUR);
  });

  it('a spring-forward day is 23 hours long', () => {
    const b = dayBounds('2026-03-29', 'Europe/Berlin');
    expect(formatUtc(b.startMs)).toBe('2026-03-28T23:00:00Z');
    expect(formatUtc(b.endMs)).toBe('2026-03-29T22:00:00Z');
    expect((b.endMs - b.startMs) / HOUR).toBe(23);
  });

  it('a fall-back day is 25 hours long', () => {
    const b = dayBounds('2026-10-25', 'Europe/Berlin');
    expect((b.endMs - b.startMs) / HOUR).toBe(25);
    expect(formatUtc(b.startMs)).toBe('2026-10-24T22:00:00Z');
  });

  it('consecutive days share a boundary and never overlap', () => {
    for (const tz of ['UTC', 'Europe/Berlin', 'America/New_York', 'Pacific/Auckland']) {
      for (const day of ['2026-03-07', '2026-03-08', '2026-10-31', '2026-11-01', '2026-11-02']) {
        expect(dayBounds(day, tz).endMs).toBe(dayBounds(addDays(day, 1), tz).startMs);
      }
    }
  });

  it('maps an instant to the local day of the zone', () => {
    const ms = parseUtc('2026-11-14T02:30:00Z');
    expect(ymdOf(ms, 'UTC')).toBe('2026-11-14');
    expect(ymdOf(ms, 'America/Sao_Paulo')).toBe('2026-11-13');
    expect(ymdOf(ms, 'Asia/Tokyo')).toBe('2026-11-14');
  });

  it('round-trips local wall clock time', () => {
    const ms = zonedTimeToUtc(2026, 6, 1, 13, 45, 'America/New_York');
    expect(formatUtc(ms)).toBe('2026-06-01T17:45:00Z');
  });

  it('adds days across month and year ends', () => {
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
    expect(addDays('2026-03-01', -1)).toBe('2026-02-28');
    expect(addDays('2028-02-28', 1)).toBe('2028-02-29');
  });

  it('rejects a malformed day', () => {
    expect(() => dayBounds('14/11/2026', 'UTC')).toThrow(RangeError);
  });
});

describe('offsets that are not whole hours', () => {
  it('Nepal (+05:45): the day starts at 18:15 UTC and ticks sit on local hours', () => {
    const b = dayBounds('2026-11-14', 'Asia/Kathmandu');
    expect(formatUtc(b.startMs)).toBe('2026-11-13T18:15:00Z');
    expect(b.endMs - b.startMs).toBe(DAY);
    const ticks = hourTicks(b.startMs, b.endMs, 'Asia/Kathmandu', 6);
    expect(ticks.map((t) => t.label)).toEqual(['00', '06', '12', '18']);
    expect(formatUtc(ticks[1]?.ms ?? 0)).toBe('2026-11-14T00:15:00Z');
    expect(ymdOf(parseUtc('2026-11-13T18:14:59Z'), 'Asia/Kathmandu')).toBe('2026-11-13');
    expect(ymdOf(parseUtc('2026-11-13T18:15:00Z'), 'Asia/Kathmandu')).toBe('2026-11-14');
  });

  it('Chatham Islands (+13:45 in summer) keeps its day boundaries', () => {
    const b = dayBounds('2026-12-01', 'Pacific/Chatham');
    expect(formatUtc(b.startMs)).toBe('2026-11-30T10:15:00Z');
    expect(b.endMs - b.startMs).toBe(DAY);
  });

  it('Adelaide (+10:30 in summer) crosses its DST change on a 25 hour day', () => {
    const b = dayBounds('2026-04-05', 'Australia/Adelaide');
    expect((b.endMs - b.startMs) / HOUR).toBe(25);
    expect(formatUtc(b.startMs)).toBe('2026-04-04T13:30:00Z');
  });

  it('Lord Howe shifts by only 30 minutes: the day is 24.5 hours', () => {
    const b = dayBounds('2026-04-05', 'Australia/Lord_Howe');
    expect((b.endMs - b.startMs) / HOUR).toBe(24.5);
    const bar = buildBar([], b.startMs, b.endMs);
    expect(bar[0]?.endMs).toBe(b.endMs);
  });

  it('adjacent days still tile exactly at fractional offsets', () => {
    for (const tz of ['Asia/Kathmandu', 'Asia/Kolkata', 'Australia/Adelaide', 'Australia/Lord_Howe', 'Pacific/Chatham']) {
      for (const day of ['2026-04-04', '2026-04-05', '2026-04-06', '2026-10-03', '2026-10-04', '2026-10-05']) {
        expect(dayBounds(day, tz).endMs).toBe(dayBounds(addDays(day, 1), tz).startMs);
      }
    }
  });
});

describe('RFC 3339', () => {
  it('formats whole seconds ending in Z', () => {
    expect(formatUtc(Date.UTC(2026, 10, 14, 1, 2, 3, 999))).toBe('2026-11-14T01:02:03Z');
  });
  it('parses what the hub sends', () => {
    expect(parseUtc('2026-11-14T00:00:00Z')).toBe(Date.UTC(2026, 10, 14));
    expect(() => parseUtc('yesterday')).toThrow(RangeError);
  });
});

describe('coverage bar', () => {
  const from = parseUtc('2026-11-14T00:00:00Z');
  const to = from + DAY;

  it('shows time the hub did not report as a gap', () => {
    const bar = buildBar([iv('2026-11-14T00:00:00Z', '2026-11-14T06:00:00Z'), iv('2026-11-14T08:00:00Z', '2026-11-15T00:00:00Z')], from, to);
    expect(bar.map((s) => s.state)).toEqual(['recorded', 'gap', 'recorded']);
    expect(bar[1]).toMatchObject({ startMs: from + 6 * HOUR, endMs: from + 8 * HOUR });
    expect(bar[1]?.leftPct).toBeCloseTo(25);
    expect(bar[1]?.widthPct).toBeCloseTo(100 / 12);
  });

  it('covers the whole range without holes or overlap', () => {
    const bar = buildBar([iv('2026-11-14T03:00:00Z', '2026-11-14T04:00:00Z', 'uncertain')], from, to);
    expect(bar[0]?.startMs).toBe(from);
    expect(bar[bar.length - 1]?.endMs).toBe(to);
    for (let i = 1; i < bar.length; i++) expect(bar[i]?.startMs).toBe(bar[i - 1]?.endMs);
    expect(bar.reduce((a, s) => a + s.widthPct, 0)).toBeCloseTo(100);
  });

  it('an empty answer is one gap', () => {
    expect(buildBar([], from, to)).toMatchObject([{ state: 'gap', startMs: from, endMs: to }]);
  });

  it('clips intervals that cross the day boundaries', () => {
    const bar = buildBar([iv('2026-11-13T22:00:00Z', '2026-11-14T01:00:00Z'), iv('2026-11-14T23:00:00Z', '2026-11-15T02:00:00Z')], from, to);
    expect(bar[0]).toMatchObject({ state: 'recorded', startMs: from, endMs: from + HOUR });
    expect(bar[bar.length - 1]).toMatchObject({ state: 'recorded', startMs: from + 23 * HOUR, endMs: to });
  });

  it('merges neighbours with the same state', () => {
    const bar = buildBar([iv('2026-11-14T00:00:00Z', '2026-11-14T01:00:00Z'), iv('2026-11-14T01:00:00Z', '2026-11-15T00:00:00Z')], from, to);
    expect(bar).toHaveLength(1);
  });

  it('recorded wins over uncertain wins over gap where they overlap', () => {
    const bar = buildBar(
      [
        iv('2026-11-14T00:00:00Z', '2026-11-14T02:00:00Z', 'gap'),
        iv('2026-11-14T01:00:00Z', '2026-11-14T03:00:00Z', 'uncertain'),
        iv('2026-11-14T02:00:00Z', '2026-11-14T04:00:00Z', 'recorded'),
      ],
      from,
      from + 4 * HOUR,
    );
    expect(bar.map((s) => [s.state, s.endMs - s.startMs])).toEqual([
      ['gap', HOUR],
      ['uncertain', HOUR],
      ['recorded', 2 * HOUR],
    ]);
  });

  it('uses the real length of a 23 hour day for percentages', () => {
    const b = dayBounds('2026-03-29', 'Europe/Berlin');
    const bar = buildBar([iv(formatUtc(b.startMs), formatUtc(b.startMs + 11.5 * HOUR))], b.startMs, b.endMs);
    expect(bar[0]?.widthPct).toBeCloseTo(50);
  });

  it('survives intervals with zero or negative length', () => {
    const bar = buildBar([iv('2026-11-14T05:00:00Z', '2026-11-14T05:00:00Z'), iv('2026-11-14T06:00:00Z', '2026-11-14T05:00:00Z')], from, to);
    expect(bar).toHaveLength(1);
    expect(bar[0]?.state).toBe('gap');
  });

  it('returns nothing for an empty range', () => {
    expect(buildBar([], from, from)).toEqual([]);
  });

  it('reports the recorded share', () => {
    const bar = buildBar([iv('2026-11-14T00:00:00Z', '2026-11-14T12:00:00Z')], from, to);
    expect(recordedShare(bar)).toBeCloseTo(0.5);
  });
});

describe('picking a time on the bar', () => {
  const from = parseUtc('2026-11-14T00:00:00Z');
  const to = from + DAY;

  it('maps fractions to whole seconds and back', () => {
    expect(timeAtFraction(0, from, to)).toBe(from);
    expect(formatUtc(timeAtFraction(0.5, from, to))).toBe('2026-11-14T12:00:00Z');
    expect(timeAtFraction(0.123456, from, to) % 1000).toBe(0);
    expect(fractionAt(from + 6 * HOUR, from, to)).toBeCloseTo(0.25);
  });

  it('clamps pointers outside the bar', () => {
    expect(timeAtFraction(-0.2, from, to)).toBe(from);
    expect(timeAtFraction(1.4, from, to)).toBe(to);
    expect(fractionAt(from - HOUR, from, to)).toBe(0);
  });

  it('puts ticks on local hours, also for a half-hour zone', () => {
    const b = dayBounds('2026-11-14', 'Asia/Kolkata');
    const ticks = hourTicks(b.startMs, b.endMs, 'Asia/Kolkata', 6);
    expect(ticks.map((t) => t.label)).toEqual(['00', '06', '12', '18']);
    expect(ticks[0]?.leftPct).toBe(0);
    expect(ticks[1]?.leftPct).toBeCloseTo(25);
  });
});

describe('playlist URL and window', () => {
  const from = parseUtc('2026-11-14T10:00:00Z');

  it('builds the same-origin URL with UTC range parameters', () => {
    expect(playlistUrl('cam01', from, from + HOUR)).toBe(
      '/api/v1/cameras/cam01/playlist?from=2026-11-14T10%3A00%3A00Z&to=2026-11-14T11%3A00%3A00Z',
    );
  });

  it('escapes the camera id', () => {
    expect(playlistUrl('a/b', from, from + HOUR)).toContain('/cameras/a%2Fb/playlist');
  });

  it('plays up to the end of the day', () => {
    const day = dayBounds('2026-11-14', 'UTC');
    const now = parseUtc('2026-11-20T00:00:00Z');
    expect(archiveWindow(from, day.endMs, now)).toEqual({ fromMs: from, toMs: day.endMs });
  });

  it('never goes past now', () => {
    const now = from + 30 * MINUTE;
    expect(archiveWindow(from, from + DAY, now)).toEqual({ fromMs: from, toMs: now });
  });

  it('never asks for more than 24 hours, even on a 25 hour day', () => {
    const b = dayBounds('2026-10-25', 'Europe/Berlin');
    const w = archiveWindow(b.startMs, b.endMs, b.endMs + HOUR);
    expect(w && w.toMs - w.fromMs).toBe(DAY);
  });

  it('has no window when the start is not before now', () => {
    expect(archiveWindow(from, from + DAY, from)).toBeNull();
    expect(archiveWindow(from + 5, from + DAY, from + 900)).toBeNull();
  });

  it('truncates to whole seconds', () => {
    const w = archiveWindow(from + 400, from + HOUR, from + 2 * HOUR);
    expect(w?.fromMs).toBe(from);
  });
});

describe('jumping', () => {
  const now = parseUtc('2026-11-14T12:00:00Z');
  it('moves by seconds in either direction', () => {
    expect(jump(now - HOUR, 600, now)).toBe(now - HOUR + 10 * MINUTE);
    expect(jump(now - HOUR, -3600, now)).toBe(now - 2 * HOUR);
  });
  it('stays before now', () => {
    expect(jump(now - 30_000, 3600, now)).toBe(now - 1000);
  });
});

describe('timelineTicks', () => {
  const day = { from: Date.UTC(2026, 10, 14), to: Date.UTC(2026, 10, 15) };
  const ticks = (w: number, tz = 'UTC') => timelineTicks(day.from, day.to, tz, w);
  const of = (kind: string, w: number, tz?: string) => ticks(w, tz).filter((t) => t.kind === kind);

  it('draws a tick on every whole hour and labels them all when there is room', () => {
    // 24 hours at 1200 px is 50 px an hour.
    const hours = of('hour', 1200);
    expect(hours).toHaveLength(23);
    expect(hours.every((t) => t.label !== null)).toBe(true);
    expect(hours[0]).toMatchObject({ label: '01', leftPct: (1 / 24) * 100 });
  });

  it('labels fewer hours as the bar narrows, never closer than the label gap', () => {
    const labelled = (w: number) => of('hour', w).filter((t) => t.label !== null);
    expect(labelled(1200).length).toBeGreaterThan(labelled(600).length);
    expect(labelled(600).length).toBeGreaterThan(labelled(300).length);
    for (const w of [300, 600, 900]) {
      const xs = labelled(w).map((t) => (t.leftPct / 100) * w);
      for (let i = 1; i < xs.length; i++) expect((xs[i] as number) - (xs[i - 1] as number)).toBeGreaterThanOrEqual(34);
    }
  });

  it('adds lighter ticks inside the hour only when each division is wide enough', () => {
    expect(of('minor', 1200).length).toBeGreaterThan(0);
    expect(of('minor', 240)).toHaveLength(0);
    // 1200 px: 50 px an hour, so 10 minute divisions are 8.3 px, under the 12 px minimum; 15 minute ones are 12.5 px.
    const m = of('minor', 1200);
    expect(m.every((t) => new Date(t.ms).getUTCMinutes() % 15 === 0)).toBe(true);
    expect(m.some((t) => new Date(t.ms).getUTCMinutes() === 0)).toBe(false);
  });

  it('keeps hour labels clear of the date labels at the edges', () => {
    for (const w of [360, 720, 1200]) {
      for (const t of of('hour', w).filter((x) => x.label !== null)) {
        const x = (t.leftPct / 100) * w;
        expect(x).toBeGreaterThanOrEqual(48);
        expect(w - x).toBeGreaterThanOrEqual(48);
      }
    }
  });

  it('marks both edges as day boundaries with the date', () => {
    const days = of('day', 800);
    expect(days.map((t) => [t.leftPct, t.label])).toEqual([[0, '14 Nov'], [100, '15 Nov']]);
  });

  it('puts local hours where the zone says, including a half hour offset', () => {
    const from = Date.UTC(2026, 10, 14, 18, 30); // local midnight in Kolkata
    const to = from + DAY;
    const t = timelineTicks(from, to, 'Asia/Kolkata', 1200);
    const hour = t.find((x) => x.kind === 'hour');
    expect(new Date(hour?.ms ?? 0).toISOString()).toBe('2026-11-14T19:30:00.000Z');
    expect(hour?.label).toBe('01');
  });

  it('follows a 23 hour day', () => {
    const { startMs, endMs } = dayBounds('2026-03-08', 'America/New_York'); // spring forward
    const t = timelineTicks(startMs, endMs, 'America/New_York', 1200);
    expect(endMs - startMs).toBe(23 * HOUR);
    expect(t.filter((x) => x.kind === 'hour')).toHaveLength(22);
  });
});

describe('parseClock', () => {
  it('reads hours, minutes and optional seconds on the given local day', () => {
    expect(parseClock('14:05', '2026-11-14', 'UTC')).toBe(Date.UTC(2026, 10, 14, 14, 5));
    expect(parseClock(' 9:30:15 ', '2026-11-14', 'UTC')).toBe(Date.UTC(2026, 10, 14, 9, 30, 15));
    expect(parseClock('09:00', '2026-11-14', 'Asia/Tokyo')).toBe(Date.UTC(2026, 10, 14, 0, 0));
  });
  it('refuses what is not a time', () => {
    for (const bad of ['', '25:00', '12:60', '12', '12:5', 'noon', '12:00:61']) expect(parseClock(bad, '2026-11-14', 'UTC')).toBeNull();
  });
});

describe('parseDuration and formatDuration', () => {
  it('reads seconds, minutes and hours with or without a unit', () => {
    expect(parseDuration('45')).toBe(45);
    expect(parseDuration('45s')).toBe(45);
    expect(parseDuration('5m')).toBe(300);
    expect(parseDuration('5 min')).toBe(300);
    expect(parseDuration('1.5h')).toBe(5400);
    expect(parseDuration(' 2 H ')).toBe(7200);
  });
  it('refuses nothing, zero, more than a day and other units', () => {
    for (const bad of ['', '0', '0.2s', '25h', '90000', '-5', '5 days', 'ten']) expect(parseDuration(bad)).toBeNull();
    expect(parseDuration('24h')).toBe(86_400);
  });
  it('writes a step the way the menu names it', () => {
    expect([10, 90, 600, 5400, 3600, 7200].map(formatDuration)).toEqual(['10s', '90s', '10min', '90min', '1h', '2h']);
  });
});

describe('fitTickLabels', () => {
  const tick = (leftPct: number, kind: TimelineTick['kind'], label: string | null) => ({ ms: leftPct, leftPct, kind, label });
  const labelsOf = (ticks: ReturnType<typeof fitTickLabels>) => ticks.map((t) => t.label);

  it('keeps every label when there is room', () => {
    const ticks = [tick(0, 'day', '13 Dec'), tick(50, 'hour', '12'), tick(100, 'day', '14 Dec')];
    expect(labelsOf(fitTickLabels(ticks, 360))).toEqual(['13 Dec', '12', '14 Dec']);
  });

  it('drops the interior day label that would collide with the end label at 360 px', () => {
    // A midnight 96% along a 360 px bar, next to the far-edge label.
    const ticks = [tick(0, 'day', '13 Dec'), tick(96, 'day', '14 Dec'), tick(100, 'day', 'Dec')];
    const out = labelsOf(fitTickLabels(ticks, 360));
    expect(out[0]).toBe('13 Dec');
    expect(out[2]).toBe('Dec');
    expect(out[1]).toBeNull();
  });

  it('never drops an edge label for an hour label', () => {
    const ticks = [tick(0, 'day', '13 Dec'), tick(2, 'hour', '02'), tick(100, 'day', '14 Dec')];
    expect(labelsOf(fitTickLabels(ticks, 360))).toEqual(['13 Dec', null, '14 Dec']);
  });

  it('leaves ticks without labels and does not mutate its input', () => {
    const ticks = [tick(0, 'day', '13 Dec'), tick(30, 'minor', null), tick(100, 'day', '14 Dec')];
    const before = JSON.stringify(ticks);
    const out = fitTickLabels(ticks, 360);
    expect(out[1]?.label).toBeNull();
    expect(JSON.stringify(ticks)).toBe(before);
  });
});

describe('the day a bar edge shows, at fixed instants', () => {
  // Sao Paulo keeps UTC-3 all year; New York has DST, so its spring and autumn days are 23 and 25 hours.
  const SP = 'America/Sao_Paulo';
  const NY = 'America/New_York';
  // 21:30 on 14 November in Sao Paulo: the bar's right edge is four hours later, past local midnight.
  const NOW = Date.parse('2026-11-15T00:30:00Z');

  it('shows today while following the present, also after local midnight of the edge', () => {
    expect(dayOfEdge(presentEnd(NOW), FUTURE_MS, SP)).toBe('2026-11-14');
  });

  it('types a clock time on the day the picker shows', () => {
    const day = dayOfEdge(presentEnd(NOW), FUTURE_MS, SP);
    // 20:30 on that day is before now, so it is a playable time, not a future one.
    expect(parseClock('20:30', day, SP)).toBe(Date.parse('2026-11-14T23:30:00Z'));
    expect(parseClock('20:30', day, SP)!).toBeLessThan(NOW);
  });

  it('shows the picked day when a past day is pinned', () => {
    const pinned = edgeForDay('2026-11-13', NOW, SP);
    expect(dayOfEdge(pinned, FUTURE_MS, SP)).toBe('2026-11-13');
    expect(parseClock('10:00', dayOfEdge(pinned, FUTURE_MS, SP), SP)).toBe(Date.parse('2026-11-13T13:00:00Z'));
  });

  it('keeps the picked day across DST changes, where the day is 23 or 25 hours long', () => {
    for (const day of ['2026-03-08', '2026-11-01', '2026-07-04']) {
      expect(dayOfEdge(edgeForDay(day, NOW, NY), FUTURE_MS, NY)).toBe(day);
    }
  });
});

describe('buildBar silent recording', () => {
  const from = Date.parse('2026-11-14T00:00:00Z');
  const to = Date.parse('2026-11-14T06:00:00Z');
  const H = 3_600_000;
  /** A recorded interval split into one segment per flag, each an hour long, from `start`. */
  const recSegs = (start: string, flags: (boolean | null | undefined)[]): Interval => {
    const t0 = Date.parse(start);
    const segments = flags.map((audio_complete, i) => ({
      media_id: `m${i}`,
      start_utc: new Date(t0 + i * H).toISOString(),
      duration_ms: H,
      ...(audio_complete === undefined ? {} : { audio_complete }),
    }));
    return { ...iv(start, new Date(t0 + flags.length * H).toISOString(), 'recorded'), segments } as Interval;
  };

  it('hatches only the segments whose audio is short', () => {
    const bar = buildBar([recSegs('2026-11-14T00:00:00Z', [true, false])], from, to);
    expect(bar.map((s) => [s.state, s.silent ?? false])).toEqual([
      ['recorded', false],
      ['recorded', true],
      ['gap', false],
    ]);
  });

  it('hatches a null segment (no audio track, played video-only) like short audio', () => {
    const bar = buildBar([recSegs('2026-11-14T00:00:00Z', [null])], from, to);
    expect(bar[0]).toMatchObject({ state: 'recorded', silent: true });
  });

  it('treats a missing flag as audible, so an older hub draws no hatch', () => {
    const bar = buildBar([recSegs('2026-11-14T00:00:00Z', [undefined, undefined])], from, to);
    expect(bar.every((s) => !s.silent)).toBe(true);
  });

  it('keeps time audible where an overlapping complete segment covers it', () => {
    const silentPart = recSegs('2026-11-14T00:00:00Z', [false]);
    const audiblePart = recSegs('2026-11-14T00:30:00Z', [true]);
    const bar = buildBar([silentPart, audiblePart], from, to);
    const silentAt = (ms: number) => bar.find((s) => s.startMs <= ms && ms < s.endMs)?.silent ?? false;
    expect(silentAt(Date.parse('2026-11-14T00:10:00Z'))).toBe(true);
    expect(silentAt(Date.parse('2026-11-14T00:45:00Z'))).toBe(false);
  });

  it('never hatches uncertain or gap time', () => {
    const bar = buildBar([{ ...iv('2026-11-14T00:00:00Z', '2026-11-14T06:00:00Z', 'uncertain'), segments: [{ media_id: 'm', start_utc: '2026-11-14T00:00:00Z', duration_ms: 6 * H, audio_complete: false }] } as Interval], from, to);
    expect(bar.every((s) => !s.silent)).toBe(true);
  });
});
