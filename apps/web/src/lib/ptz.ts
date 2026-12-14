import type { PtzCommand } from '../api/types.ts';
import { newSessionId } from '../api/client.ts';
import { FLOAT, type Box } from './float.ts';

export interface PtzVector {
  pan: number;
  tilt: number;
  zoom: number;
}

/**
 * One press moves the camera this long, and the camera stops itself when the time is up. The
 * Some camera firmware accepts 0.2 to 1 s and ignores longer moves, so a press is one short move
 * and there is no hold, renewal or stop on release.
 */
export const MOVE_MS = 800;
/** Speed of one press: the value a vendor's own utility uses. */
export const PRESS_SPEED = 0.25;
/** One more try for a stop that failed, after this pause. */
const STOP_RETRY_MS = 300;

export type PtzCommandDraft = Omit<PtzCommand, 'lease_id' | 'sequence'>;
export type PtzSender = (command: PtzCommandDraft, keepalive: boolean) => Promise<unknown>;

export interface PtzPulse {
  /** One move of MOVE_MS in the given direction. */
  press: (v: PtzVector) => void;
  /** A stop, whatever the camera is doing. The Stop button sends it. */
  halt: () => void;
}

/** Sends one move per press, and a stop when asked. A failed stop is retried once; a failed move is reported. */
export function createPtzPulse(send: PtzSender, onError: (e: unknown) => void): PtzPulse {
  const sendStop = (retry: boolean) => {
    send({ command_id: newSessionId(), action: 'stop' }, true).catch((e: unknown) => {
      if (retry) setTimeout(() => sendStop(false), STOP_RETRY_MS);
      else onError(e);
    });
  };
  return {
    press(v) {
      send({ command_id: newSessionId(), action: 'move', pan: v.pan, tilt: v.tilt, zoom: v.zoom, duration_ms: MOVE_MS }, false).catch(onError);
    },
    halt() {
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
