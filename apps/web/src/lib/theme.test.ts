import { describe, expect, it } from 'vitest';
import { LEGACY_KEY, clearLegacyTheme, readLegacyTheme } from './theme.ts';

function storage(value: string | null): Storage {
  const data = new Map<string, string>();
  if (value !== null) data.set(LEGACY_KEY, value);
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  } as unknown as Storage;
}

describe('legacy theme migration', () => {
  it('maps the old dark choice to graphite and light to light', () => {
    expect(readLegacyTheme(storage('dark'))).toBe('graphite');
    expect(readLegacyTheme(storage('light'))).toBe('light');
  });

  it('ignores unknown values and an empty key', () => {
    expect(readLegacyTheme(storage('sepia'))).toBeNull();
    expect(readLegacyTheme(storage(null))).toBeNull();
  });

  it('reads without removing, and clearing removes the key', () => {
    const s = storage('dark');
    expect(readLegacyTheme(s)).toBe('graphite');
    expect(s.getItem(LEGACY_KEY)).toBe('dark');
    clearLegacyTheme(s);
    expect(s.getItem(LEGACY_KEY)).toBeNull();
  });
});
