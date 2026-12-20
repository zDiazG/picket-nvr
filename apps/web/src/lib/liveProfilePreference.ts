import { useCallback, useSyncExternalStore } from 'react';
import type { LiveProfilePreference } from '../api/types.ts';

export type LiveProfilePin = 'auto' | 'sd' | 'hd';
const key = (userId: string) => `picket.live-profile.${userId}`;
const memory = new Map<string, LiveProfilePin>();
const snapshots = new Map<string, { raw: string | null; value: LiveProfilePin }>();
const listeners = new Set<() => void>();

function readRaw(userId: string): string | null {
  const fallback = memory.get(userId);
  if (fallback) return fallback;
  try {
    return localStorage.getItem(key(userId));
  } catch {
    return null;
  }
}

export function readLiveProfilePreference(userId: string): LiveProfilePin {
  const raw = readRaw(userId);
  const cached = snapshots.get(userId);
  if (cached?.raw === raw) return cached.value;
  const value = raw === 'sd' || raw === 'hd' ? raw : 'auto';
  snapshots.set(userId, { raw, value });
  return value;
}

export function writeLiveProfilePreference(userId: string, preference: LiveProfilePin): void {
  try {
    localStorage.setItem(key(userId), preference);
    memory.delete(userId);
  } catch {
    memory.set(userId, preference);
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener('storage', listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('storage', listener);
  };
}

export function useLiveProfilePreference(userId: string): [LiveProfilePin, (preference: LiveProfilePreference) => void] {
  const preference = useSyncExternalStore(
    subscribe,
    () => readLiveProfilePreference(userId),
    () => 'auto' as const,
  );
  const setPreference = useCallback((next: LiveProfilePreference) => writeLiveProfilePreference(userId, next), [userId]);
  return [preference, setPreference];
}
