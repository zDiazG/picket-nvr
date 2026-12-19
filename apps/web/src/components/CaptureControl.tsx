import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { MiniSelect } from './MiniSelect.tsx';
import { t, useT } from '../i18n/index.ts';
import { getCapture, newSessionId, startCapture, stopCapture, HubError } from '../api/client.ts';
import type { CaptureSession } from '../api/types.ts';
import { noteOwnCapture } from '../lib/notify/engine.ts';
import {
  LENGTH_CHOICES, captureError, customSeconds, lengthFor, recordLayout, remainingText, startFor, useCaptureDefault,
  type CustomUnit, type LengthChoice, type LengthStart,
} from '../lib/capture.ts';

const REFRESH_MS = 10_000;
/** How long the note stays when nobody touches it. Clicking it keeps it until a click elsewhere. */
const NOTE_MS = 12_000;
/** The menu leaves (or the sides swap) in this long. */
const SWAP_MS = 220;
const NOTE_WIDTH = 288;
/** About the height of a one-line note, so a note near the bottom edge opens above the control. */
const NOTE_HEIGHT = 64;

/** Recording motion off: the swap belongs to the record control. Before the switches are resolved (no root attribute), the media query decides. */
const calm = () => {
  const set = document.documentElement.dataset.motionRecording;
  return set ? set === 'off' : window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;
};
const pause = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

interface Note {
  text: string;
  /** A failure is an alert: it stays until the user dismisses it or starts or stops a recording. */
  kind: 'info' | 'error';
  /** Where the note sits beside the control; null when the control is not on screen, so it takes the standard corner. */
  at: { x: number; y: number; above: boolean } | null;
  pinned: boolean;
}

/**
 * Starts, shows and stops the manual recording of one camera (ADR-0033), as a compact row for
 * the transport bar. The server holds the session and its deadline; this view only asks and
 * shows what the hub answers. The length menu and the Record button sit side by side in the
 * order set by `recordLayout()`; starting or stopping moves them with a short animation.
 */
export function CaptureControl({ cameraId, onActive, startDisabled = false }: { cameraId: string; onActive?: (recording: boolean) => void; /** Starting needs a live camera; stopping a recording never does. */ startDisabled?: boolean }) {
  const tr = useT();
  const [session, setSession] = useState<CaptureSession | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const [note, setNote] = useState<Note | null>(null);
  // The menu follows the instance default length until the user picks something.
  const initial = startFor(useCaptureDefault());
  const [picked, setPicked] = useState<LengthStart | null>(null);
  const { choice, custom, unit } = picked ?? initial;
  const pick = (change: Partial<LengthStart>) => setPicked({ choice, custom, unit, ...change });
  const [now, setNow] = useState(() => Date.now());
  const [layout] = useState(recordLayout);
  const alive = useRef(true);
  const group = useRef<HTMLDivElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const nodes = useRef<{ button: HTMLElement | null; slot: HTMLElement | null }>({ button: null, slot: null });
  const before = useRef<{ button: number; slot: number } | null>(null);

  /**
   * Where a note goes beside the control: under it, or above it when there is no room below. Null when the
   * control is not drawn (the first answer can arrive before it is, or it sits in a hidden box), so the note
   * takes the standard corner.
   */
  const placeNote = useCallback((): Note['at'] => {
    const box = group.current?.getBoundingClientRect();
    if (!box || (box.width === 0 && box.height === 0)) return null;
    const x = Math.max(8, Math.min(box.left, window.innerWidth - NOTE_WIDTH - 8));
    const above = box.bottom + 6 + NOTE_HEIGHT > window.innerHeight;
    return { x, y: above ? box.top - 6 : box.bottom + 6, above };
  }, []);

  /** Shows a note beside the control; no text removes it. */
  const say = useCallback((text: string | null, kind: Note['kind'] = 'info') => {
    if (!text) return setNote(null);
    setNote({ text, kind, at: placeNote(), pinned: false });
  }, [placeNote]);

  const refresh = useCallback(async () => {
    try {
      const current = await getCapture(cameraId);
      if (alive.current) setSession(current.state === 'completed' ? null : current);
    } catch (error) {
      if (!alive.current) return;
      if (error instanceof HubError && error.status === 404) setSession(null);
      else say(captureError(error));
    } finally {
      if (alive.current) setLoaded(true);
    }
  }, [cameraId, say]);

  // Asked once when the control opens, and again when the tab comes back to the front.
  useEffect(() => {
    alive.current = true;
    const first = window.setTimeout(() => void refresh(), 0);
    const back = () => document.visibilityState === 'visible' && void refresh();
    document.addEventListener('visibilitychange', back);
    return () => {
      alive.current = false;
      window.clearTimeout(first);
      document.removeEventListener('visibilitychange', back);
    };
  }, [refresh]);

  // A note goes after a while (information only), on a click elsewhere, on Escape, and when the page moves
  // under it. An alert stays and follows the control when the page moves, so a failure is not lost to a resize.
  const shown = note !== null;
  const pinned = note?.pinned === true;
  const alert = note?.kind === 'error';
  useEffect(() => {
    if (!shown) return;
    const close = () => setNote(null);
    const follow = () => setNote((n) => (n ? { ...n, at: placeNote() ?? n.at } : n));
    const outside = (e: PointerEvent) => !popup.current?.contains(e.target as Node) && close();
    const key = (e: KeyboardEvent) => e.key === 'Escape' && close();
    const moved = alert ? follow : close;
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', key);
    window.addEventListener('resize', moved);
    window.addEventListener('scroll', moved, true);
    const timer = pinned || alert ? undefined : window.setTimeout(close, NOTE_MS);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      document.removeEventListener('keydown', key);
      window.removeEventListener('resize', moved);
      window.removeEventListener('scroll', moved, true);
      window.clearTimeout(timer);
    };
  }, [shown, pinned, alert, placeNote]);

  const recording = session !== null;
  useEffect(() => onActive?.(recording), [recording, onActive]);

  // While a capture runs: its state every few seconds and the clock every second. Idle, nothing polls.
  useEffect(() => {
    if (!recording) return;
    const poll = window.setInterval(() => void refresh(), REFRESH_MS);
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    return () => {
      window.clearInterval(poll);
      window.clearInterval(tick);
    };
  }, [recording, refresh]);

  // Moving the two blocks to their new places: each starts where it was and slides to where it is.
  const remember = () => {
    before.current = {
      button: nodes.current.button?.getBoundingClientRect().left ?? 0,
      slot: nodes.current.slot?.getBoundingClientRect().left ?? 0,
    };
  };
  useLayoutEffect(() => {
    const from = before.current;
    before.current = null;
    if (!from || calm()) return;
    for (const id of ['button', 'slot'] as const) {
      const el = nodes.current[id];
      if (!el) continue;
      const dx = from[id] - el.getBoundingClientRect().left;
      if (Math.abs(dx) < 2) continue;
      el.style.transition = 'none';
      el.style.transform = `translateX(${dx}px)`;
      void el.offsetWidth;   // commit the start position before the move
      el.style.transition = `transform ${SWAP_MS + 120}ms cubic-bezier(0.2, 0.8, 0.2, 1)`;
      el.style.transform = '';
    }
  }, [recording]);

  const seconds = lengthFor(choice, custom, unit);
  const customInvalid = choice === 'custom' && customSeconds(custom, unit) === null;
  const sideBySide = layout === 'button-first';   // the menu gives way in place; otherwise the two swap sides
  const leave = () => {
    if (!sideBySide || calm()) return Promise.resolve();
    setLeaving(true);
    return pause(SWAP_MS);
  };

  async function start() {
    if (seconds === null) return;
    setBusy(true);
    say(null);
    try {
      const requestId = newSessionId();
      noteOwnCapture(requestId);
      const [created] = await Promise.all([startCapture(cameraId, requestId, seconds), leave()]);
      remember();
      setSession(created);
    } catch (error) {
      say(captureError(error), 'error');
    } finally {
      setLeaving(false);
      setBusy(false);
    }
  }

  async function stop() {
    setBusy(true);
    say(null);
    try {
      await Promise.all([stopCapture(cameraId), leave()]);
      remember();
      setSession(null);
      say(t('capture.stopped'));
    } catch (error) {
      say(captureError(error), 'error');
    } finally {
      setLeaving(false);
      setBusy(false);
    }
  }

  if (!loaded) return null;

  const buttonFirst = sideBySide || recording;
  const out = leaving ? 'slot-out' : '';
  const button = recording ? (
    <button
      key="button"
      ref={(el) => { nodes.current.button = el; }}
      type="button"
      className={`rec-button hit relative z-10 ${buttonFirst ? 'order-1' : 'order-2'}`}
      onClick={stop}
      disabled={busy}
      aria-label={tr('capture.stopAria')}
      title={tr('capture.stopAria')}
    >
      <span className="rec-sheen" aria-hidden="true" />
      <span className="relative">{tr('capture.recording')}</span>
    </button>
  ) : (
    <button
      key="button"
      ref={(el) => { nodes.current.button = el; }}
      type="button"
      className={`record-button hit relative z-10 ${buttonFirst ? 'order-1' : 'order-2'}`}
      onClick={start}
      disabled={busy || seconds === null || startDisabled}
      aria-label={tr('capture.record')}
    >
      <span aria-hidden="true" className="h-2 w-2 rounded-full bg-current" />
      {tr('capture.record')}
    </button>
  );

  const slot = (
    <div
      key="slot"
      ref={(el) => { nodes.current.slot = el; }}
      className={`relative z-0 flex items-center gap-1 ${buttonFirst ? 'order-2' : 'order-1'}`}
    >
      {recording ? (
        <span
          key="timer"
          className={`slot-in min-w-[3.25rem] text-sm tabular-nums text-muted ${out}`}
          data-testid="capture-remaining"
          title={tr('capture.timeLeft')}
        >
          {remainingText(session, now)}
        </span>
      ) : (
        <span key="menu" className={`${out} flex items-center gap-1`}>
          <MiniSelect aria-label={tr('capture.length')} value={choice} onChange={(e) => pick({ choice: e.target.value as LengthChoice })}>
            {LENGTH_CHOICES.map((c) => (
              <option key={c.id} value={c.id}>{c.id === 'custom' ? tr('capture.custom') : c.label}</option>
            ))}
          </MiniSelect>
          {choice === 'custom' && (
            <>
              <input
                aria-label={tr('capture.amount')}
                className="field hit !w-14 field-sm !px-1.5 text-sm"
                inputMode="numeric"
                value={custom}
                aria-invalid={customInvalid}
                onChange={(e) => pick({ custom: e.target.value })}
              />
              <MiniSelect aria-label={tr('capture.unit')} value={unit} onChange={(e) => pick({ unit: e.target.value as CustomUnit })}>
                <option value="seconds">{tr('capture.unit.seconds')}</option>
                <option value="minutes">{tr('capture.unit.minutes')}</option>
              </MiniSelect>
              {customInvalid && <span className="text-sm text-danger">{tr('capture.rangeHint')}</span>}
            </>
          )}
        </span>
      )}
    </div>
  );

  return (
    <div ref={group} className="relative flex items-center gap-2" role="group" aria-label={tr('capture.group')}>
      {button}
      {slot}
      {note && (
        <div
          ref={popup}
          role={note.kind === 'error' ? 'alert' : 'status'}
          aria-live={note.kind === 'error' ? 'assertive' : 'polite'}
          onClick={() => setNote((n) => (n ? { ...n, pinned: true } : n))}
          className={`reveal fixed z-50 cursor-default rounded-card border bg-panel px-3 py-2 text-sm shadow-overlay ${
            note.kind === 'error' ? 'border-danger text-danger' : 'border-line'
          } ${
            note.at ? '' : 'bottom-[calc(1rem+env(safe-area-inset-bottom))] right-4'
          }`}
          style={note.at ? { left: note.at.x, top: note.at.y, width: NOTE_WIDTH, transform: note.at.above ? 'translateY(-100%)' : undefined } : { width: NOTE_WIDTH }}
        >
          {note.text}
        </div>
      )}
    </div>
  );
}
