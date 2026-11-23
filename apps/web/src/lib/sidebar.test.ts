import { afterEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_SIDEBAR, effectiveMode, readSidebar, writeSidebar } from './sidebar.ts';

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('sidebar preference', () => {
  it('defaults to the full menu', () => {
    expect(readSidebar('u-default')).toEqual(DEFAULT_SIDEBAR);
  });

  it('keeps one choice per user', () => {
    writeSidebar('u-a', { mode: 'hidden', collapsedAs: 'hidden' });
    writeSidebar('u-b', { mode: 'rail', collapsedAs: 'rail' });
    expect(readSidebar('u-a').mode).toBe('hidden');
    expect(readSidebar('u-b').mode).toBe('rail');
    expect(readSidebar('u-c').mode).toBe('expanded');
  });

  it('returns the same object until the stored value changes', () => {
    writeSidebar('u-same', { mode: 'rail', collapsedAs: 'rail' });
    expect(readSidebar('u-same')).toBe(readSidebar('u-same'));
  });

  it('ignores a damaged entry', () => {
    localStorage.setItem('watchpost.sidebar.u-bad', '{"mode":"sideways"');
    expect(readSidebar('u-bad')).toEqual(DEFAULT_SIDEBAR);
    localStorage.setItem('watchpost.sidebar.u-bad2', '{"mode":"sideways"}');
    expect(readSidebar('u-bad2').mode).toBe('expanded');
  });

  it('keeps the choice for this page when storage refuses writes', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    writeSidebar('u-blocked', { mode: 'hidden', collapsedAs: 'hidden' });
    expect(readSidebar('u-blocked').mode).toBe('hidden');
  });

  it('shows a rail choice as the full menu below 1024 px, where the menu already is a rail', () => {
    expect(effectiveMode('rail', false)).toBe('expanded');
    expect(effectiveMode('rail', true)).toBe('rail');
    expect(effectiveMode('hidden', false)).toBe('hidden');
  });
});
