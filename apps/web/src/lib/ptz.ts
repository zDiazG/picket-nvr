import type { PtzCommand } from '../api/types.ts';
import { newSessionId } from '../api/client.ts';
import { FLOAT, type Box } from './float.ts';

export interface PtzVector {
  pan: number;
  tilt: number;
  zoom: number;
}

/**
 * One press moves the camera this long, and the camera stops itself when the time is up. Some
 * camera firmware ignores moves longer than about a second, so a press is one short move and there
 * is no hold, renewal or stop on release.
 */
export const MOVE_MS = 800;
/** Speed of one press: the value a vendor's own utility uses. */
export const PRESS_SPEED = 0.25;
/** One more try for a stop that failed, after this pause. */
const STOP_RETRY_MS = 300;
/** Presses that may wait behind the one being sent. More taps than this add nothing. */
export const MAX_WAITING = 2;
/** A press that waited longer than this is dropped: the camera must not move long after the tap. */
export const PRESS_EXPIRES_MS = 4_000;

export type PtzCommandDraft = Omit<PtzCommand, 'lease_id' | 'sequence'>;
export type PtzSender = (command: PtzCommandDraft, keepalive: boolean) => Promise<unknown>;

export interface PtzPulse {
  /** One move of MOVE_MS in the given direction. Presses go out one at a time, in order. */
  press: (v: PtzVector) => void;
  /** A stop, whatever the camera is doing. The Stop button sends it. Waiting presses are dropped. */
  halt: () => void;
}

const sameWay = (a: PtzVector, b: PtzVector) => a.pan === b.pan && a.tilt === b.tilt && a.zoom === b.zoom;

/**
 * Sends one move per press, and a stop when asked. A press waits for the answer to the one before it,
 * because the hub refuses a move once a newer command arrived: sent together, quick taps would cancel
 * each other. A press in another direction replaces the waiting ones. A failed move is reported and
 * drops them; a failed stop is retried once.
 */
export function createPtzPulse(send: PtzSender, onError: (e: unknown) => void): PtzPulse {
  let waiting: { v: PtzVector; at: number }[] = [];
  let sending = false;
  let halts = 0;
  const next = () => {
    if (sending) return;
    waiting = waiting.filter((p) => Date.now() - p.at <= PRESS_EXPIRES_MS);
    const p = waiting.shift();
    if (!p) return;
    sending = true;
    const before = halts;
    send({ command_id: newSessionId(), action: 'move', pan: p.v.pan, tilt: p.v.tilt, zoom: p.v.zoom, duration_ms: MOVE_MS }, false)
      .catch((e: unknown) => {
        if (halts !== before) return; // a Stop overtook this move, which is what the user asked for
        waiting = [];
        onError(e);
      })
      .finally(() => {
        sending = false;
        next();
      });
  };
  const sendStop = (retry: boolean) => {
    send({ command_id: newSessionId(), action: 'stop' }, true).catch((e: unknown) => {
      if (retry) setTimeout(() => sendStop(false), STOP_RETRY_MS);
      else onError(e);
    });
  };
  return {
    press(v) {
      waiting = waiting.filter((p) => sameWay(p.v, v));
      if (waiting.length < MAX_WAITING) waiting.push({ v, at: Date.now() });
      next();
    },
    halt() {
      halts += 1;
      waiting = [];
      sendStop(true);
    },
  };
}

/** How the pad is shown for this viewer: floating where it was left (the default), or docked under the timeline. */
export interface PtzView {
  floating: boolean;
  /** Where the floating pad was left; null until it is first moved. */
  box: Box | null;
  /** The floating pad stays open instead of hiding when it is not used. */
  pinned: boolean;
}

/** A floating pad that is not pinned hides after this long untouched: shorter when it was never used. */
export const HIDE_UNUSED_MS = 12_000;
export const HIDE_AFTER_USE_MS = 25_000;

const DEFAULT_VIEW: PtzView = { floating: true, box: null, pinned: false };

const VIEW_KEY = 'picket.ptz.view';
const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

export function readPtzView(): PtzView {
  try {
    const raw = window.localStorage.getItem(VIEW_KEY);
    const parsed = raw ? (JSON.parse(raw) as { floating?: unknown; pinned?: unknown; box?: { x?: unknown; y?: unknown; w?: unknown } | null }) : null;
    if (!parsed || typeof parsed !== 'object') return { ...DEFAULT_VIEW };
    const b = parsed.box;
    const box = b && num(b.x) && num(b.y) && num(b.w) ? { x: b.x, y: b.y, w: Math.min(FLOAT.maxW, Math.max(FLOAT.minW, b.w)) } : null;
    return { floating: parsed.floating !== false, box, pinned: parsed.pinned === true };
  } catch {
    return { ...DEFAULT_VIEW };
  }
}

export function writePtzView(view: PtzView): void {
  try {
    window.localStorage.setItem(VIEW_KEY, JSON.stringify(view));
  } catch {
    // Not kept; the pad keeps this page's choice until it reloads.
  }
}
