import { HubError, getCapture, getHealthOverview, listCameras, listUsers } from '../../api/client.ts';
import type { Camera } from '../../api/types.ts';
import { diff, emptyMemory, type Notice, type Snapshot } from './rules.ts';

/** Seconds between polls while a page is open. Browsers stretch this to about a minute in a background tab. */
export const POLL_MS = 30_000;
/** Manual sessions are read per camera; past this many cameras the category reads the first ones only. */
export const MAX_CAPTURE_CAMERAS = 16;

export interface Watch {
  captures: boolean;
  admin: boolean;
}

const ACTIVE = new Set(['starting', 'recording', 'stopping']);

/** Requests this browser started, so their sessions are not announced back to the same user. */
const ownRequests = new Set<string>();

export function noteOwnCapture(requestId: string): void {
  ownRequests.add(requestId);
}

async function captureOf(cameraId: string, signal: AbortSignal) {
  try {
    const s = await getCapture(cameraId, signal);
    return ACTIVE.has(s.state) ? { sessionId: s.session_id, requestId: s.request_id } : null;
  } catch (e) {
    if (e instanceof HubError && e.status === 404) return null;
    throw e;
  }
}

/** Reads what the rules need. Only the parts a category on the device watches are fetched. */
export async function fetchSnapshot(watch: Watch, signal: AbortSignal): Promise<Snapshot> {
  const cameras: Camera[] = await listCameras(signal);
  const snap: Snapshot = { cameras: {} };
  for (const c of cameras) {
    snap.cameras[c.id] = { name: c.name, capture: c.state.capture, recording: c.state.recording, nodeReachable: c.state.node_reachable };
  }
  const jobs: Promise<void>[] = [];
  if (watch.captures) {
    const live = cameras.filter((c) => c.actions.includes('view_live')).slice(0, MAX_CAPTURE_CAMERAS);
    snap.captures = {};
    jobs.push(
      ...live.map(async (c) => {
        try {
          snap.captures![c.id] = await captureOf(c.id, signal);
        } catch {
          // Unknown this round: the camera is left out and compared again next time.
        }
      }),
    );
  }
  if (watch.admin) {
    jobs.push(
      getHealthOverview(signal).then((o) => {
        snap.nodes = {};
        for (const n of o.nodes) {
          snap.nodes[n.node_id] = {
            state: n.stale && n.state === 'reachable' ? 'unknown' : n.state,
            openAlerts: n.open_alerts,
            low: n.reserve ? n.reserve.free_bytes < n.reserve.reserve_bytes : false,
          };
        }
      }),
      listUsers('pending', signal).then((list) => {
        snap.pending = Object.fromEntries(list.map((u) => [u.id, u.display_name ?? u.user_name]));
      }),
    );
  }
  await Promise.all(jobs);
  return snap;
}

export interface EngineOptions {
  watch: () => Watch;
  deliver: (notices: Notice[]) => void;
  fetch?: (watch: Watch, signal: AbortSignal) => Promise<Snapshot>;
  intervalMs?: number;
}

/**
 * Polls and compares until stopped. One browser runs one engine: the tab holding the Web Lock
 * polls and the others wait, so a user with five tabs gets one notification. Without the Locks
 * API every tab polls, and the notification tag still collapses the copies.
 */
export function startEngine(opts: EngineOptions): () => void {
  const fetch = opts.fetch ?? fetchSnapshot;
  const interval = opts.intervalMs ?? POLL_MS;
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let ctl: AbortController | null = null;
  let release: (() => void) | null = null;
  let prev: Snapshot | null = null;
  let prevWatch = '';
  const mem = emptyMemory();

  async function poll(): Promise<void> {
    if (stopped) return;
    const watch = opts.watch();
    // A new category set changes what is fetched; start again from a baseline.
    const watchKey = JSON.stringify(watch);
    if (watchKey !== prevWatch) {
      prev = null;
      prevWatch = watchKey;
    }
    ctl = new AbortController();
    try {
      const cur = await fetch(watch, ctl.signal);
      if (stopped) return;
      const notices = diff(prev, cur, mem, { ownRequests });
      prev = cur;
      if (notices.length) opts.deliver(notices);
    } catch {
      // The hub did not answer: keep the last snapshot and try again. The page shows hub errors itself.
    } finally {
      ctl = null;
    }
    if (!stopped) timer = setTimeout(() => void poll(), interval);
  }

  function onVisible(): void {
    // Back in front after a throttled stretch: compare now rather than at the next tick.
    if (document.visibilityState !== 'visible' || stopped || ctl) return;
    if (timer) clearTimeout(timer);
    void poll();
  }

  function begin(): void {
    if (stopped) return;
    document.addEventListener('visibilitychange', onVisible);
    void poll();
  }

  const locks = typeof navigator !== 'undefined' ? navigator.locks : undefined;
  if (locks?.request) {
    void locks
      .request('picket-notify', () => {
        // Stopped while waiting for the lock: hand it straight to the next tab.
        if (stopped) return Promise.resolve();
        return new Promise<void>((resolve) => {
          release = resolve;
          begin();
        });
      })
      .catch(() => begin());
  } else {
    begin();
  }

  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    ctl?.abort();
    document.removeEventListener('visibilitychange', onVisible);
    release?.();
  };
}
