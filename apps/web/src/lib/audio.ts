import { useSyncExternalStore } from 'react';

/**
 * Sound preference of the signed-in viewer. One audible player at a time: the camera
 * whose player has sound is named here, and every other player stays muted. Volume is
 * kept while sound is off, so the next "on" starts at the same level.
 *
 * It lives in localStorage so that a reload and other tabs keep it. Sign-in and
 * sign-out clear it (see auth.tsx), which ends it with the login session.
 */
export interface AudioPreference {
  camera: string | null;
  volume: number;
}

const KEY = 'watchpost.audio';
const DEFAULT: AudioPreference = { camera: null, volume: 1 };
const MAX_CAMERA_ID = 200;

const listeners = new Set<() => void>();

function clamp(v: number): number {
  return Math.min(1, Math.max(0, v));
}

function readStorage(): AudioPreference {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return DEFAULT;
    const parsed = JSON.parse(raw) as Partial<Record<keyof AudioPreference, unknown>> | null;
    const camera =
      typeof parsed?.camera === 'string' && parsed.camera.length > 0 && parsed.camera.length <= MAX_CAMERA_ID
        ? parsed.camera
        : null;
    const volume = typeof parsed?.volume === 'number' && Number.isFinite(parsed.volume) ? clamp(parsed.volume) : DEFAULT.volume;
    return { camera, volume };
  } catch {
    // Storage blocked or corrupt: the default applies for this page only.
    return DEFAULT;
  }
}

// Cached so that useSyncExternalStore sees the same object until something changes.
let current: AudioPreference = readStorage();

function publish(next: AudioPreference): void {
  current = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAudioPreference(): AudioPreference {
  return current;
}

/** Turns sound on for one camera (its player becomes the audible one) or off for all (null). */
export function setAudioCamera(camera: string | null): void {
  if (camera === current.camera) return;
  const next = { ...current, camera };
  try {
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Not persisted; this page keeps the choice until it reloads.
  }
  publish(next);
}

export function setAudioVolume(volume: number): void {
  const v = clamp(volume);
  if (v === current.volume) return;
  const next = { ...current, volume: v };
  try {
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // See setAudioCamera.
  }
  publish(next);
}

/** Forgets the preference: sound off, volume back to full. Called when a login session ends or starts. */
export function clearAudioPreference(): void {
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    // Nothing persisted to remove.
  }
  publish(DEFAULT);
}

/** Re-reads storage. Other tabs' changes arrive through the storage event; tests use this directly. */
export function reloadAudioPreference(): void {
  publish(readStorage());
}

export function useAudioPreference(): AudioPreference {
  return useSyncExternalStore(subscribe, getAudioPreference, getAudioPreference);
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    if (event.key === KEY || event.key === null) reloadAudioPreference();
  });
}
