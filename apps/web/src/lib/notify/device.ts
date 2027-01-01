/**
 * The per-browser half of notifications: whether this device shows them for this user, and
 * what the browser permits. The permission belongs to the browser, so it is read live and never
 * cached; the on/off choice lives in localStorage under the user's id.
 */

export type Permission = 'unsupported' | 'insecure' | 'default' | 'granted' | 'denied';

const KEY = (userId: string) => `picket.notify.${userId}`;
const listeners = new Set<() => void>();

function emit(): void {
  listeners.forEach((l) => l());
}

if (typeof window !== 'undefined') {
  // Another tab changed the switch.
  window.addEventListener('storage', (e) => {
    if (e.key?.startsWith('picket.notify.')) emit();
  });
}

export function readEnabled(userId: string | null): boolean {
  if (!userId) return false;
  try {
    const raw = localStorage.getItem(KEY(userId));
    return raw ? (JSON.parse(raw) as { enabled?: unknown }).enabled === true : false;
  } catch {
    // Blocked storage or a damaged value: off, the default.
    return false;
  }
}

export function writeEnabled(userId: string, enabled: boolean): void {
  try {
    localStorage.setItem(KEY(userId), JSON.stringify({ enabled, changed_utc: new Date().toISOString() }));
    memory.delete(userId);
  } catch {
    // Storage is blocked: the choice holds for this page only.
    memory.set(userId, enabled);
  }
  emit();
}

/** Fallback when localStorage is blocked, so the switch still works for the open page. */
const memory = new Map<string, boolean>();

export function enabledFor(userId: string | null): boolean {
  if (!userId) return false;
  return memory.has(userId) ? memory.get(userId) === true : readEnabled(userId);
}

export function readPermission(): Permission {
  if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported';
  if (!window.isSecureContext) return 'insecure';
  const p = Notification.permission;
  return p === 'granted' || p === 'denied' ? p : 'default';
}

let watching = false;

/** Notices a permission change made in the browser's site settings while the page is open. */
function watchPermission(): void {
  if (watching || typeof navigator === 'undefined') return;
  watching = true;
  navigator.permissions
    ?.query({ name: 'notifications' as PermissionName })
    .then((status) => {
      status.addEventListener('change', emit);
    })
    .catch(() => {
      // Not every browser can query this permission; the focus check below covers it.
    });
  window.addEventListener('focus', emit);
}

export function subscribe(listener: () => void): () => void {
  watchPermission();
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** What the bell shows. */
export type DeviceState = 'off' | 'on' | 'blocked' | 'unsupported';

export function deviceState(enabled: boolean, permission: Permission): DeviceState {
  if (permission === 'unsupported' || permission === 'insecure') return 'unsupported';
  if (!enabled) return 'off';
  return permission === 'granted' ? 'on' : 'blocked';
}

export type TurnOnResult = 'on' | 'denied' | 'dismissed' | 'unsupported';

/**
 * Turns notifications on for this device. Asks the browser only when it has no answer yet
 * (first time, or after the user reset the permission); a granted permission is reused
 * without a prompt. Must run from a click: browsers ignore a permission request otherwise.
 */
export async function turnOn(userId: string, request: () => Promise<NotificationPermission> = () => Notification.requestPermission()): Promise<TurnOnResult> {
  const permission = readPermission();
  if (permission === 'unsupported' || permission === 'insecure') return 'unsupported';
  if (permission === 'denied') return 'denied';
  if (permission === 'default') {
    const answer = await request();
    emit();
    if (answer === 'denied') return 'denied';
    if (answer !== 'granted') return 'dismissed';
  }
  writeEnabled(userId, true);
  return 'on';
}

export function turnOff(userId: string): void {
  writeEnabled(userId, false);
}

/** For tests. */
export function resetDeviceForTests(): void {
  memory.clear();
  emit();
}
