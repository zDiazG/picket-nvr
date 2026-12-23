import { createLiveSession, deleteLiveSession, newSessionId } from '../api/client.ts';
import type { LiveProfilePreference, LiveSession } from '../api/types.ts';

export const LIVE_SESSION_GRACE_MS = 10_000;

interface CachedSession {
  session: LiveSession;
  expiresAt: number;
  timer: ReturnType<typeof setTimeout>;
}

interface PendingSession {
  epoch: number;
  promise: Promise<LiveSession>;
  claimed: boolean;
  abandoned: boolean;
  orphanHandled: boolean;
}

export interface LiveSessionLease {
  session: LiveSession;
  release: (reusable?: boolean) => void;
}

const idleSessions = new Map<string, CachedSession>();
const pendingSessions = new Map<string, PendingSession[]>();
let cacheEpoch = 0;

function endSession(session: LiveSession): void {
  void deleteLiveSession(session.session_id).catch(() => undefined);
}

/** Take an idle camera/profile session for exclusive playback, or create a new one for this viewer. */
export async function acquireLiveSession(
  cameraId: string,
  signal?: AbortSignal,
  profilePreference: LiveProfilePreference = 'sd',
): Promise<LiveSessionLease> {
  const epoch = cacheEpoch;
  const key = `${cameraId}\u0000${profilePreference}`;
  let cached = idleSessions.get(key);
  if (cached && cached.expiresAt <= Date.now()) {
    clearTimeout(cached.timer);
    idleSessions.delete(key);
    endSession(cached.session);
    cached = undefined;
  }
  const entries = pendingSessions.get(key) ?? [];
  let pending: PendingSession;
  if (cached) {
    clearTimeout(cached.timer);
    idleSessions.delete(key);
    pending = {
      epoch,
      promise: Promise.resolve(cached.session),
      claimed: true,
      abandoned: false,
      orphanHandled: false,
    };
    entries.push(pending);
    pendingSessions.set(key, entries);
  } else {
    const available = entries.find((entry) => entry.epoch === epoch && entry.abandoned && !entry.claimed);
    if (available) {
      pending = available;
      pending.claimed = true;
      pending.abandoned = false;
    } else {
      pending = {
        epoch,
        promise: createLiveSession(cameraId, newSessionId(), undefined, profilePreference),
        claimed: true,
        abandoned: false,
        orphanHandled: false,
      };
      entries.push(pending);
      pendingSessions.set(key, entries);
    }
  }

  const onAbort = () => {
    pending.claimed = false;
    pending.abandoned = true;
  };
  signal?.addEventListener('abort', onAbort, { once: true });
  if (signal?.aborted) onAbort();
  let session: LiveSession;
  try {
    session = await pending.promise;
    if (signal?.aborted) {
      if (!pending.claimed && !pending.orphanHandled) {
        pending.orphanHandled = true;
        if (pending.epoch === cacheEpoch) cacheIdleSession(key, session);
        else endSession(session);
      }
      const error = new Error('Live session acquisition was aborted.');
      error.name = 'AbortError';
      throw error;
    }
  } catch (error) {
    const handedOff = error instanceof Error && error.name === 'AbortError' && pending.claimed;
    if (!handedOff) removePending(key, pending);
    throw error;
  } finally {
    signal?.removeEventListener('abort', onAbort);
  }
  removePending(key, pending);

  let released = false;
  return {
    session,
    release(reusable = true) {
      if (released) return;
      released = true;
      if (!reusable || epoch !== cacheEpoch || idleSessions.has(key)) {
        endSession(session);
        return;
      }
      cacheIdleSession(key, session);
    },
  };
}

function removePending(key: string, pending: PendingSession): void {
  const current = pendingSessions.get(key)?.filter((entry) => entry !== pending) ?? [];
  if (current.length > 0) pendingSessions.set(key, current);
  else pendingSessions.delete(key);
}

function cacheIdleSession(key: string, session: LiveSession): void {
  if (idleSessions.has(key)) {
    endSession(session);
    return;
  }
  const entry: CachedSession = { session, expiresAt: Date.now() + LIVE_SESSION_GRACE_MS, timer: setTimeout(() => {
    if (idleSessions.get(key) !== entry) return;
    idleSessions.delete(key);
    endSession(session);
  }, LIVE_SESSION_GRACE_MS) };
  idleSessions.set(key, entry);
}

/** End idle sessions on sign-out. Active leases see the epoch change when they release. */
export function clearLiveSessionCache(): void {
  cacheEpoch++;
  for (const entry of idleSessions.values()) {
    clearTimeout(entry.timer);
    endSession(entry.session);
  }
  idleSessions.clear();
}
