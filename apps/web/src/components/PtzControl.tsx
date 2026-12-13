import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react';
import { acquirePtzControl, createPtzPreset, deletePtzPreset, HubError, listPtzPresets, newSessionId, postPtz } from '../api/client.ts';
import type { Camera, PtzCommand, PtzPreset } from '../api/types.ts';
import { HIDE_AFTER_USE_MS, HIDE_UNUSED_MS, PRESS_SPEED, createPtzPulse, readPtzView, writePtzView, type PtzPulse, type PtzVector, type PtzView } from '../lib/ptz.ts';
import { useResource } from '../lib/resource.ts';
import { describeHubError } from '../lib/errors.ts';
import { t, useT, type MessageKey } from '../i18n/index.ts';
import { FloatingBox } from './FloatingBox.tsx';
import { Unavailable } from './ResourceView.tsx';

/**
 * The speed slider is off: the yoosee cameras move at one fixed speed per press. Turn it on
 * for a camera model that needs a chosen speed; the speed state below already exists for it.
 */
const SPEED_CONTROL = false;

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

type Dir = 'up' | 'down' | 'left' | 'right' | 'in' | 'out';

const vector = (d: Dir, speed: number): PtzVector => ({
  pan: d === 'left' ? -speed : d === 'right' ? speed : 0,
  tilt: d === 'up' ? speed : d === 'down' ? -speed : 0,
  zoom: d === 'in' ? speed : d === 'out' ? -speed : 0,
});

const KEY_DIR: Record<string, Dir> = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', PageUp: 'in', PageDown: 'out' };
const LABEL: Record<Dir, MessageKey> = { up: 'ptz.tiltUp', down: 'ptz.tiltDown', left: 'ptz.panLeft', right: 'ptz.panRight', in: 'ptz.zoomIn', out: 'ptz.zoomOut' };
const ARROW: Record<Dir, string> = {
  up: 'M6 15l6-6 6 6',
  down: 'M6 9l6 6 6-6',
  left: 'M15 6l-6 6 6 6',
  right: 'M9 6l6 6-6 6',
  in: 'M12 5v14 M5 12h14',
  out: 'M5 12h14',
};

function typing(t: EventTarget | null): boolean {
  return t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.getAttribute('role') === 'slider');
}

/**
 * Pan, tilt and zoom for one camera. A press moves the camera for a short fixed time and the
 * camera stops by itself. By default the pad floats over the page and hides when left alone
 * (sooner when it was not used), leaving a tab on the nearest window edge; it can be kept open
 * or docked under the timeline. These choices stay on this device. Keys: Shift with the arrow
 * keys pans and tilts, Shift with Page Up and Page Down zooms; a key press also shows the pad.
 */
export function PtzControl({ camera }: { camera: Camera }) {
  const tr = useT();
  const [view, setView] = useState<PtzView>(readPtzView);
  const canFloat = !usePhone();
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

  if (unavailable) return <Unavailable title={tr('ptz.title')} what={tr('ptz.unavailableWhat')} />;

  // A press starts on pointer down, which is a click's worth sooner than the click; Enter and Space still click.
  const pad = (d: Dir) => (
    <button
      type="button"
      className="btn hit aspect-square !min-h-0 w-full !p-0"
      aria-label={tr(LABEL[d])}
      title={tr('ptz.padTitle', { label: tr(LABEL[d]), key: d === 'in' ? 'Page Up' : d === 'out' ? 'Page Down' : tr('ptz.arrowKey') })}
      onPointerDown={(e) => e.button === 0 && press(d)}
      onClick={(e) => e.detail === 0 && press(d)}
    >
      <svg viewBox="0 0 24 24" width="40%" height="40%" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d={ARROW[d]} />
      </svg>
    </button>
  );

  const tool = 'btn hit !min-h-6 !px-1.5 text-xs';
  const header = (
    <div className="flex items-center gap-1">
      <h2 className="mr-auto text-xs font-semibold uppercase tracking-wide text-muted">PTZ</h2>
      {floating && (
        <button
          type="button"
          className={`${tool} ${view.pinned ? '!text-accent' : ''}`}
          aria-pressed={view.pinned}
          aria-label={tr('ptz.keepOpen')}
          title={view.pinned ? tr('ptz.keptOpen') : tr('ptz.keepOpen')}
          onClick={() => changeView({ ...view, pinned: !view.pinned })}
        >
          <svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true" fill={view.pinned ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 4h6l-1 6 3 3H7l3-3z M12 16v5" />
          </svg>
        </button>
      )}
      {canFloat && (
        <button
          type="button"
          className={tool}
          aria-pressed={!floating}
          title={floating ? tr('ptz.dockTitle') : tr('ptz.floatTitle')}
          onClick={() => {
            changeView({ ...view, floating: !floating });
            setOpen(true);
          }}
        >
          {floating ? tr('ptz.dock') : tr('ptz.float')}
        </button>
      )}
      {floating && (
        <button type="button" className={tool} aria-label={tr('ptz.hide')} title={tr('ptz.hide')} onClick={() => { setOpen(false); setHeld(false); }}>
          <svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <path d="M6 12h12" />
          </svg>
        </button>
      )}
    </div>
  );

  const body = (
    <>
      <div className={floating ? 'space-y-2' : 'flex flex-wrap items-start justify-center gap-4'}>
        <div className={`space-y-1 ${floating ? '' : 'w-36'}`}>
          <div className="grid grid-cols-3 gap-1" role="group" aria-label={tr('ptz.padGroup')}>
            <span />
            {pad('up')}
            <span />
            {pad('left')}
            <button type="button" className="btn hit aspect-square !min-h-0 w-full !p-0" aria-label={tr('ptz.stop')} title={tr('ptz.stop')} onClick={halt}>
              <span aria-hidden="true" className="h-[22%] w-[22%] rounded-sm bg-current" />
            </button>
            {pad('right')}
            <span />
            {pad('down')}
            <span />
          </div>
          {camera.capabilities.zoom && (
            <div className="grid grid-cols-2 gap-1" role="group" aria-label={tr('ptz.zoom')}>
              {pad('out')}
              {pad('in')}
            </div>
          )}
        </div>

        {SPEED_CONTROL && (
          <div className="min-w-32 space-y-1">
            <label className="block text-xs text-muted" htmlFor={`ptz-speed-${camera.id}`}>{tr('ptz.speed', { percent: Math.round(speed * 100) })}</label>
            <input
              id={`ptz-speed-${camera.id}`}
              type="range"
              min={0.1}
              max={1}
              step={0.1}
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
              className="w-full"
            />
          </div>
        )}

        {camera.capabilities.presets && (
          <div className={`space-y-1 ${floating ? '' : 'min-w-0 max-w-sm flex-1'}`}>
            {presets.status === 'loading' && <p className="text-xs text-muted">{tr('ptz.presetsLoading')}</p>}
            {presets.status === 'unavailable' && <p className="text-xs text-muted" role="status">{tr('ptz.presetsUnavailable')}</p>}
            {presets.status === 'forbidden' && <p className="text-xs text-muted">{tr('ptz.presetsForbidden')}</p>}
            {presets.status === 'error' && <p role="alert" className="text-xs text-danger">{presets.message}</p>}
            {presets.status === 'ready' &&
              (presets.data.length === 0 ? (
                <p className="text-xs text-muted">{tr('ptz.noPresets')}</p>
              ) : (
                <ul className="flex max-h-32 flex-wrap gap-1 overflow-y-auto" aria-label={tr('ptz.presetsAria')}>
                  {presets.data.map((p) => (
                    <li key={p.id} className="flex items-center gap-0.5">
                      <button type="button" className="btn hit !min-h-7 !px-2 text-xs" onClick={() => void recall(p)}>{p.name || p.id}</button>
                      {canManage && (
                        <button
                          type="button"
                          className="btn hit !min-h-7 !px-1.5 text-xs"
                          aria-label={tr('ptz.deletePresetNamed', { name: p.name || p.id })}
                          title={tr('ptz.deletePreset')}
                          disabled={presetBusy}
                          onClick={() => void removePreset(p)}
                        >
                          {tr('common.delete')}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              ))}
            {canManage && (
              <form className="flex flex-wrap items-center gap-1" aria-label={tr('ptz.savePosition')} onSubmit={(e) => void savePreset(e)}>
                <label className="sr-only" htmlFor={`ptz-preset-name-${camera.id}`}>{tr('ptz.presetName')}</label>
                <input
                  id={`ptz-preset-name-${camera.id}`}
                  className="field !min-h-7 min-w-0 flex-1 !py-0.5 text-xs"
                  value={presetName}
                  maxLength={100}
                  placeholder={tr('ptz.presetName')}
                  autoComplete="off"
                  onChange={(e) => setPresetName(e.target.value)}
                />
                <button type="submit" className="btn hit !min-h-7 !px-2 text-xs" disabled={presetBusy || presetName.trim() === ''}>
                  {tr('ptz.savePosition')}
                </button>
              </form>
            )}
          </div>
        )}
      </div>

      <div aria-live="polite" className={floating ? '' : 'text-center'}>
        {note && <p className="text-xs text-muted">{note}</p>}
        {error && <p role="alert" className="text-xs text-danger">{error}</p>}
      </div>
    </>
  );

  if (floating) {
    return (
      <FloatingBox
        label={tr('ptz.title')}
        tab="PTZ"
        box={view.box}
        onCommit={(box) => changeView({ ...view, box })}
        header={header}
        open={open}
        onOpen={() => { setHeld(false); setUses(0); setOpen(true); }}
        onHold={setHeld}
      >
        {body}
      </FloatingBox>
    );
  }
  return (
    <section className="space-y-2 rounded-lg border border-line bg-panel p-2" aria-label={tr('ptz.title')}>
      {header}
      {body}
    </section>
  );
}
