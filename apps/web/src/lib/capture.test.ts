import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../api/client.ts';
import type { CaptureSession } from '../api/types.ts';
import { DEFAULT_CHOICE, DEFAULT_SECONDS, LENGTH_CHOICES, RECORD_LAYOUT, captureError, customSeconds, lengthFor, recordLayout, remainingText } from './capture.ts';

const session = (deadline: string) =>
  ({ session_id: 's', camera_id: 'cam01', request_id: 'r', state: 'recording', started_at: '2026-11-20T12:00:00.000Z',
    deadline, part_seconds: 900, requested_profile: 'main', actual_profile: 'main', fallback_reason: null,
    stop_reason: null, parts: [] }) as unknown as CaptureSession;

describe('custom length', () => {
  it('accepts whole numbers from 5 seconds to 8 hours in either unit', () => {
    expect(customSeconds('5', 'seconds')).toBe(5);
    expect(customSeconds('28800', 'seconds')).toBe(28800);
    expect(customSeconds('8', 'minutes')).toBe(480);
    expect(customSeconds('480', 'minutes')).toBe(28800);
  });

  it('refuses values outside the bounds and anything that is not a whole number', () => {
    expect(customSeconds('4', 'seconds')).toBeNull();
    expect(customSeconds('481', 'minutes')).toBeNull();
    expect(customSeconds('1.5', 'minutes')).toBeNull();
    expect(customSeconds('-5', 'seconds')).toBeNull();
    expect(customSeconds('', 'minutes')).toBeNull();
  });
});

describe('menu choices', () => {
  it('starts on 30 minutes and lists the lengths in ascending order, 90 minutes as 1h 30min', () => {
    expect(LENGTH_CHOICES.map((c) => c.label)).toEqual(['5min', '15min', '30min', '1h', '1h 30min', '3h', 'Custom']);
    const fixed = LENGTH_CHOICES.flatMap((c) => (c.seconds === null ? [] : [c.seconds]));
    expect(fixed).toEqual([...fixed].sort((a, b) => a - b));
    expect(lengthFor('90m', '', 'minutes')).toBe(5400);
    expect(DEFAULT_CHOICE).toBe('30m');
    expect(DEFAULT_SECONDS).toBe(1800);
    expect(lengthFor(DEFAULT_CHOICE, '', 'minutes')).toBe(1800);
    expect(lengthFor('5m', '', 'minutes')).toBe(300);
    expect(lengthFor('1h', '', 'minutes')).toBe(3600);
  });

  it('sends nothing for an invalid custom entry', () => {
    expect(lengthFor('custom', '0', 'minutes')).toBeNull();
    expect(lengthFor('custom', '45', 'minutes')).toBe(2700);
  });
});

describe('time left', () => {
  it('counts down to the server deadline in the largest useful unit', () => {
    const deadline = '2026-11-20T13:30:00.000Z';
    const at = Date.parse('2026-11-20T12:00:00.000Z');
    expect(remainingText(session(deadline), at)).toBe('-1:30:00');
    expect(remainingText(session(deadline), Date.parse('2026-11-20T13:20:30.000Z'))).toBe('-9:30');
    expect(remainingText(session(deadline), Date.parse('2026-11-20T13:29:58.000Z'))).toBe('-0:02');
    expect(remainingText(session(deadline), Date.parse('2026-11-20T14:00:00.000Z'))).toBe('-0:00');
  });
});

describe('messages', () => {
  it('names the refusal the hub answered and never shows a raw code', () => {
    const refused = new HubError(503, { code: 'capture_source_unavailable', message: 'x' });
    expect(captureError(refused)).toMatch(/Nothing was started/);
    expect(captureError(new HubError(403, { code: 'capture_grant_required', message: 'x' }))).toMatch(/may not record/);
    expect(captureError(new HubError(500, { code: 'something_else', message: 'x' }))).toBe('The recording request failed.');
    expect(captureError(new Error('network'))).toBe('The recording request failed.');
  });
});

describe('record layout', () => {
  afterEach(() => localStorage.clear());

  it('is the project default unless this browser chose the other one', () => {
    expect(recordLayout()).toBe(RECORD_LAYOUT);
    localStorage.setItem('watchpost.record.layout', 'select-first');
    expect(recordLayout()).toBe('select-first');
    localStorage.setItem('watchpost.record.layout', 'nonsense');
    expect(recordLayout()).toBe(RECORD_LAYOUT);
  });
});
