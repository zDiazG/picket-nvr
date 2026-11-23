import { describe, expect, it } from 'vitest';
import { formatBytes, formatDateTime } from './format.ts';

describe('formatBytes', () => {
  it('uses decimal units', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(999)).toBe('999 B');
    expect(formatBytes(1500)).toBe('1.5 KB');
    expect(formatBytes(250_000_000_000)).toBe('250 GB');
  });
});

describe('formatDateTime', () => {
  it('shows a dash for nothing and keeps text it cannot parse', () => {
    expect(formatDateTime(null)).toBe('-');
    expect(formatDateTime('soon')).toBe('soon');
    expect(formatDateTime('2026-11-14T18:00:00Z')).not.toBe('-');
  });
});
