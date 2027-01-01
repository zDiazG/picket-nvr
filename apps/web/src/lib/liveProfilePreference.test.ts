import { afterEach, describe, expect, it } from 'vitest';
import { readLiveProfilePreference, writeLiveProfilePreference } from './liveProfilePreference.ts';

afterEach(() => localStorage.clear());

describe('live profile preference', () => {
  it('defaults to Auto and stores a separate pin for each user', () => {
    expect(readLiveProfilePreference('user-a')).toBe('auto');
    writeLiveProfilePreference('user-a', 'hd');
    writeLiveProfilePreference('user-b', 'sd');
    expect(readLiveProfilePreference('user-a')).toBe('hd');
    expect(readLiveProfilePreference('user-b')).toBe('sd');
    expect(readLiveProfilePreference('user-c')).toBe('auto');
  });

  it('ignores unrecognized stored values', () => {
    localStorage.setItem('picket.live-profile.user-a', 'full');
    expect(readLiveProfilePreference('user-a')).toBe('auto');
  });
});
