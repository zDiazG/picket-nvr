import { createLiveSession, deleteLiveSession, newSessionId } from '../api/client.ts';
import type { LiveSession } from '../api/types.ts';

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

/** Take an idle session for exclusive playback, or create a new one for this viewer. */
export async function acquireLiveSession(cameraId: string, signal?: AbortSignal): Promise<LiveSessionLease> {
  const epoch = cacheEpoch;
  let cached = idleSessions.get(cameraId);
  if (cached && cached.expiresAt <= Date.now()) {
    clearTimeout(cached.timer);
    idleSessions.delete(cameraId);
    endSession(cached.session);
    cached = undefined;
  }
  const entries = pendingSessions.get(cameraId) ?? [];
  let pending: PendingSession;
  if (cached) {
    clearTimeout(cached.timer);
    idleSessions.delete(cameraId);
    pending = {
      epoch,
      promise: Promise.resolve(cached.session),
      claimed: true,
      abandoned: false,
      orphanHandled: false,
    };
    entries.push(pending);
    pendingSessions.set(cameraId, entries);
  } else {
    const available = entries.find((entry) => entry.epoch === epoch && entry.abandoned && !entry.claimed);
    if (available) {
      pending = available;
      pending.claimed = true;
      pending.abandoned = false;
    } else {
      pending = {
        epoch,
        promise: createLiveSession(cameraId, newSessionId()),
        claimed: true,
        abandoned: false,
        orphanHandled: false,
      };
      entries.push(pending);
      pendingSessions.set(cameraId, entries);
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
        if (pending.epoch === cacheEpoch) cacheIdleSession(cameraId, session);
        else endSession(session);
      }
      const error = new Error('Live session acquisition was aborted.');
      error.name = 'AbortError';
      throw error;
    }
  } catch (error) {
    const handedOff = error instanceof Error && error.name === 'AbortError' && pending.claimed;
    if (!handedOff) removePending(cameraId, pending);
    throw error;
  } finally {
    signal?.removeEventListener('abort', onAbort);
  }
  removePending(cameraId, pending);

  let released = false;
  return {
    session,
    release(reusable = true) {
      if (released) return;
      released = true;
      if (!reusable || epoch !== cacheEpoch || idleSessions.has(cameraId)) {
        endSession(session);
        return;
      }
      cacheIdleSession(cameraId, session);
    },
  };
}

function removePending(cameraId: string, pending: PendingSession): void {
  const current = pendingSessions.get(cameraId)?.filter((entry) => entry !== pending) ?? [];
  if (current.length > 0) pendingSessions.set(cameraId, current);
  else pendingSessions.delete(cameraId);
}

function cacheIdleSession(cameraId: string, session: LiveSession): void {
  if (idleSessions.has(cameraId)) {
    endSession(session);
    return;
  }
  const entry: CachedSession = { session, expiresAt: Date.now() + LIVE_SESSION_GRACE_MS, timer: setTimeout(() => {
    if (idleSessions.get(cameraId) !== entry) return;
    idleSessions.delete(cameraId);
    endSession(session);
  }, LIVE_SESSION_GRACE_MS) };
  idleSessions.set(cameraId, entry);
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
