import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react';
import { acquirePtzControl, createPtzPreset, deletePtzPreset, HubError, listPtzPresets, newSessionId, postPtz } from '../api/client.ts';
import type { Camera, PtzCommand, PtzPreset } from '../api/types.ts';
import { canFloatOver, type Frame } from '../lib/float.ts';
import { HIDE_AFTER_USE_MS, HIDE_UNUSED_MS, PRESS_SPEED, createPtzPulse, readPtzView, writePtzView, type PtzPulse, type PtzVector, type PtzView } from '../lib/ptz.ts';
import { useResource } from '../lib/resource.ts';
import { describeHubError } from '../lib/errors.ts';
import { t, type MessageKey } from '../i18n/index.ts';

/** The hub drops a control lease 30 s after its last command; take a new one a little before that. */
const LEASE_FRESH_MS = 25_000;
const RETAKE = new Set(['ptz_control_expired', 'ptz_control_superseded']);

/** Below 768 px the pad is always docked: a floating pad would cover the clips and the timeline. */
const PHONE = '(max-width: 767px)';

/** True on a phone-width screen. Without matchMedia (tests) the screen is not a phone. */
function usePhone(): boolean {
  return useSyncExternalStore(
    (l) => {
      const m = window.matchMedia?.(PHONE);
      m?.addEventListener('change', l);
      return () => m?.removeEventListener('change', l);
    },
    () => window.matchMedia?.(PHONE).matches ?? false,
    () => false,
  );
}

/** The picture of the camera page, or null where there is none (a tile, a list). */
function pictureFrame(): Frame | null {
  const r = document.querySelector('[data-video-frame]')?.getBoundingClientRect();
  return r && r.width > 0 ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null;
}

/**
 * False when the picture is too short to hold a floating pad beside its controls. The pad then opens
 * docked, and floats again when the window is tall enough. Follows the window and the picture's size.
 */
function usePictureFits(): boolean {
  const [fits, setFits] = useState(() => canFloatOver(pictureFrame()));
  useEffect(() => {
    const update = () => setFits(canFloatOver(pictureFrame()));
    window.addEventListener('resize', update);
    const picture = document.querySelector('[data-video-frame]');
    const watch = picture && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(update) : null;
    if (picture) watch?.observe(picture);
    return () => {
      window.removeEventListener('resize', update);
      watch?.disconnect();
    };
  }, []);
  return fits;
}

/** The pad shows only for a camera that reports PTZ and a user who holds the ptz action. */
export function canMove(camera: Camera): boolean {
  return camera.capabilities.ptz && camera.actions.includes('ptz');
}

export function describePtzError(err: unknown): string {
  if (!(err instanceof HubError)) return t('ptz.err.unreachable');
  switch (err.status) {
    case 403:
      return t('ptz.err.forbidden');
    case 404:
      return t('ptz.err.notFound');
    case 409:
      if (err.code === 'ptz_control_held') {
        return t('ptz.err.held', { seconds: err.retryAfter ?? 15 });
      }
      return t('ptz.err.busy', { detail: describeHubError(err) });
    case 503:
      return t('ptz.err.nodeUnreachable');
    default:
      return describeHubError(err);
  }
}

export type Dir = 'up' | 'down' | 'left' | 'right' | 'in' | 'out';

const vector = (d: Dir, speed: number): PtzVector => ({
  pan: d === 'left' ? -speed : d === 'right' ? speed : 0,
  tilt: d === 'up' ? speed : d === 'down' ? -speed : 0,
  zoom: d === 'in' ? speed : d === 'out' ? -speed : 0,
});

const KEY_DIR: Record<string, Dir> = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', PageUp: 'in', PageDown: 'out' };
export const LABEL: Record<Dir, MessageKey> = { up: 'ptz.tiltUp', down: 'ptz.tiltDown', left: 'ptz.panLeft', right: 'ptz.panRight', in: 'ptz.zoomIn', out: 'ptz.zoomOut' };

function typing(t: EventTarget | null): boolean {
  return t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.getAttribute('role') === 'slider');
}

/** Pad state, the control lease, presets and key handling for one camera. The view renders it. */
export function usePtz(camera: Camera) {
  const [view, setView] = useState<PtzView>(readPtzView);
  // Both hooks run on every render: a phone does not skip the picture check, so the hook order stays fixed.
  const phone = usePhone();
  const fitsPicture = usePictureFits();
  const canFloat = !phone && fitsPicture;
  const [speed, setSpeed] = useState(PRESS_SPEED);
  const [unavailable, setUnavailable] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [open, setOpen] = useState(true);
  const [held, setHeld] = useState(false);
  const [uses, setUses] = useState(0);   // each use restarts the hide timer
  const [presetName, setPresetName] = useState('');
  const [presetBusy, setPresetBusy] = useState(false);
  const controlRef = useRef<{ lease: Promise<{ lease_id: string; sequence: number }> | null; sequence: number; at: number }>({ lease: null, sequence: 0, at: 0 });
  const pulseRef = useRef<PtzPulse | null>(null);

  const send = useCallback(async (cmd: Omit<PtzCommand, 'lease_id' | 'sequence'>, keepalive: boolean) => {
    const state = controlRef.current;
    const attempt = async (): Promise<unknown> => {
      if (state.lease && Date.now() - state.at > LEASE_FRESH_MS) state.lease = null;
      const current = (state.lease ??= acquirePtzControl(camera.id).then((control) => {
        state.sequence = control.sequence;
        return control;
      }));
      state.at = Date.now();
      let control: { lease_id: string; sequence: number };
      try {
        control = await current;
      } catch (err) {
        if (state.lease === current) state.lease = null;
        throw err;
      }
      try {
        return await postPtz(camera.id, { ...cmd, lease_id: control.lease_id, sequence: ++state.sequence }, keepalive);
      } catch (err) {
        if (err instanceof HubError && RETAKE.has(err.code ?? '') && state.lease === current) {
          state.lease = null;
          state.sequence = 0;
        }
        throw err;
      }
    };
    try {
      return await attempt();
    } catch (err) {
      // The lease lapsed or another browser took over: take control again and send this press once more.
      if (err instanceof HubError && RETAKE.has(err.code ?? '')) return attempt();
      throw err;
    }
  }, [camera.id]);
  const onError = useCallback((e: unknown) => {
    if (e instanceof HubError && e.status === 501) setUnavailable(true);
    else {
      setError(describePtzError(e));
      setOpen(true);
    }
  }, []);
  useEffect(() => {
    const pulse = createPtzPulse(send, onError);
    pulseRef.current = pulse;
    return () => {
      pulseRef.current = null;
    };
  }, [send, onError]);

  const press = useCallback(
    (d: Dir) => {
      setError(null);
      setNote(null);
      setUses((n) => n + 1);
      pulseRef.current?.press(vector(d, speed));
    },
    [speed],
  );
  const halt = useCallback(() => {
    setError(null);
    setNote(null);
    setUses((n) => n + 1);
    pulseRef.current?.halt();
  }, []);

  // Shift + arrows and Shift + Page keys, from anywhere on the page except text fields. One key press is one move.
  useEffect(() => {
    if (unavailable) return;
    const down = (e: globalThis.KeyboardEvent) => {
      const d = KEY_DIR[e.key];
      if (!d || ((d === 'in' || d === 'out') && !camera.capabilities.zoom) || !e.shiftKey || e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.defaultPrevented || typing(e.target)) return;
      e.preventDefault();
      setOpen(true);
      press(d);
    };
    window.addEventListener('keydown', down);
    return () => window.removeEventListener('keydown', down);
  }, [press, unavailable, camera.capabilities.zoom]);

  const loadPresets = useCallback((signal: AbortSignal) => (camera.capabilities.presets ? listPtzPresets(camera.id, signal) : Promise.resolve([] as PtzPreset[])), [camera.id, camera.capabilities.presets]);
  const presets = useResource(loadPresets);

  // A floating pad that is not pinned hides when left alone: sooner when it was not used.
  const floating = view.floating && canFloat;
  useEffect(() => {
    if (!floating || view.pinned || !open || held) return;
    const t = window.setTimeout(() => setOpen(false), uses === 0 ? HIDE_UNUSED_MS : HIDE_AFTER_USE_MS);
    return () => window.clearTimeout(t);
  }, [floating, view.pinned, open, held, uses]);

  async function recall(p: PtzPreset) {
    setError(null);
    setNote(null);
    setUses((n) => n + 1);
    try {
      await send({ command_id: newSessionId(), action: 'recall_preset', preset_id: p.id }, false);
      setNote(t('ptz.movingTo', { name: p.name || p.id }));
    } catch (e) {
      if (e instanceof HubError && e.status === 501) setUnavailable(true);
      else setError(describePtzError(e));
    }
  }

  // Saving and removing need the same grant as moving: the pad's own check, repeated for the preset controls.
  const canManage = camera.actions.includes('ptz');

  async function savePreset(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const name = presetName.trim();
    if (!name || presetBusy) return;
    setError(null);
    setNote(null);
    setPresetBusy(true);
    try {
      const saved = await createPtzPreset(camera.id, { name });
      setPresetName('');
      setNote(t('ptz.savedPreset', { name: saved.name }));
      presets.reload();
    } catch (err) {
      if (err instanceof HubError && err.status === 501) setUnavailable(true);
      else setError(describePtzError(err));
    } finally {
      setPresetBusy(false);
    }
  }

  async function removePreset(p: PtzPreset) {
    setError(null);
    setNote(null);
    setPresetBusy(true);
    try {
      await deletePtzPreset(camera.id, p.id);
      setNote(t('ptz.deletedPreset', { name: p.name || p.id }));
      presets.reload();
    } catch (err) {
      if (err instanceof HubError && err.status === 501) setUnavailable(true);
      else setError(describePtzError(err));
    } finally {
      setPresetBusy(false);
    }
  }

  function changeView(next: PtzView) {
    setView(next);
    writePtzView(next);
  }

  return {
    camera,
    view,
    changeView,
    canFloat,
    floating,
    speed,
    setSpeed,
    unavailable,
    error,
    note,
    open,
    setOpen,
    held,
    setHeld,
    setUses,
    presetName,
    setPresetName,
    presetBusy,
    presets,
    canManage,
    press,
    halt,
    recall,
    savePreset,
    removePreset,
  };
}

export type PtzModel = ReturnType<typeof usePtz>;
