import { afterEach, describe, expect, it } from 'vitest';
import { formatDateTime } from './format.ts';
import { browserTimeZone, displayTimeZone, formatClock, formatDay, isTimeZone, setInstanceTimeZone, ymdOf } from './time.ts';

// 2026-11-24 02:30:00 UTC: still the 23rd in Sao Paulo (UTC-3), already the 24th in Tokyo (UTC+9).
const MS = Date.UTC(2026, 10, 24, 2, 30, 0);

afterEach(() => setInstanceTimeZone(null));

describe('formatting with an explicit zone', () => {
  it('shows the wall clock and the day of that zone', () => {
    expect(formatClock(MS, 'UTC')).toBe('02:30:00');
    expect(formatClock(MS, 'America/Sao_Paulo')).toBe('23:30:00');
    expect(formatClock(MS, 'Asia/Tokyo', false)).toBe('11:30');
    expect(formatClock(MS, 'Asia/Kathmandu')).toBe('08:15:00');
    expect(ymdOf(MS, 'America/Sao_Paulo')).toBe('2026-11-23');
    expect(ymdOf(MS, 'Asia/Tokyo')).toBe('2026-11-24');
    expect(formatDay(MS, 'America/Sao_Paulo')).toBe('23 Nov');
  });

  it('formats a hub timestamp in the zone it is given', () => {
    const paulo = formatDateTime('2026-11-24T02:30:00Z', 'America/Sao_Paulo');
    const tokyo = formatDateTime('2026-11-24T02:30:00Z', 'Asia/Tokyo');
    expect(paulo).toMatch(/23/);
    expect(paulo).toMatch(/11:30|23:30/);
    expect(tokyo).toMatch(/11:30/);
    expect(paulo).not.toBe(tokyo);
  });
});

describe('zone names', () => {
  it('accepts IANA names the browser knows and refuses anything else', () => {
    expect(isTimeZone('UTC')).toBe(true);
    expect(isTimeZone('America/Argentina/Buenos_Aires')).toBe(true);
    expect(isTimeZone('Mars/Olympus_Mons')).toBe(false);
    expect(isTimeZone('')).toBe(false);
    expect(isTimeZone(' Europe/Paris')).toBe(false);
  });
});

describe('display zone', () => {
  it('is the browser zone until the instance zone is set, and again after it is cleared', () => {
    expect(displayTimeZone()).toBe(browserTimeZone());
    setInstanceTimeZone('Asia/Tokyo');
    expect(displayTimeZone()).toBe('Asia/Tokyo');
    expect(formatDateTime('2026-11-24T02:30:00Z')).toBe(formatDateTime('2026-11-24T02:30:00Z', 'Asia/Tokyo'));
    setInstanceTimeZone(null);
    expect(displayTimeZone()).toBe(browserTimeZone());
  });

  it('ignores a zone the browser does not know', () => {
    setInstanceTimeZone('Mars/Olympus_Mons');
    expect(displayTimeZone()).toBe(browserTimeZone());
  });
});
