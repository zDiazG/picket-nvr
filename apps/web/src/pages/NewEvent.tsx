import { useState, type FormEvent } from 'react';
import { createEvent } from '../api/client.ts';
import type { Camera, ManualSeverity } from '../api/types.ts';
import { fromLocalInput, nowMs, toLocalInput, useTimeZone } from '../lib/time.ts';
import { useT } from '../i18n/index.ts';
import { DETECT_CLASS, labelFor } from '../i18n/labels.ts';
import { useSubmit } from './AuthForm.tsx';

/** What a person can mark. Motion is left out: it is a severity of its own, set by a detector. */
const KINDS = ['person', 'car', 'truck', 'motorcycle', 'bicycle', 'dog', 'cat', 'package', 'object'] as const;

export interface EventDraft {
  cameraId: string;
  atMs: number;
}

/** Marks a moment or a range on a camera. `draft` comes from the camera page's Mark event button. */
export function NewEvent({ cameras, draft, onCreated }: { cameras: Camera[]; draft: EventDraft | null; onCreated: () => void }) {
  const t = useT();
  const zone = useTimeZone();
  const { busy, error, run } = useSubmit();
  const [chosen, setChosen] = useState(draft?.cameraId ?? '');
  const [suggested] = useState(() => draft?.atMs ?? nowMs());
  const [typedFrom, setTypedFrom] = useState<string | null>(null);
  const [to, setTo] = useState('');
  const [kind, setKind] = useState<string>('person');
  const [severity, setSeverity] = useState<ManualSeverity>('detection');
  const [note, setNote] = useState('');
  const camera = cameras.some((c) => c.id === chosen) ? chosen : (cameras[0]?.id ?? '');
  const from = typedFrom ?? toLocalInput(suggested, zone, true);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const done = await run(async () => {
      await createEvent(camera, {
        label: kind,
        severity,
        start_utc: fromLocalInput(from, zone),
        ...(to ? { end_utc: fromLocalInput(to, zone) } : {}),
        ...(note.trim() ? { description: note.trim() } : {}),
      });
    });
    if (!done) return;
    setNote('');
    setTo('');
    onCreated();
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="stack-3 mb-3 rounded-card border border-line bg-panel p-3" aria-labelledby="new-event">
      <h2 id="new-event" className="font-semibold">{t('events.new')}</h2>
      <div className="flex flex-wrap items-end gap-3">
        <label className="stack-1">
          <span className="block text-muted">{t('camera.login.camera')}</span>
          <select className="field" value={camera} onChange={(e) => setChosen(e.target.value)}>
            {cameras.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('exports.from')}</span>
          <input type="datetime-local" step="1" className="field" required value={from} onChange={(e) => setTypedFrom(e.target.value)} />
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('events.endOptional')}</span>
          <input type="datetime-local" step="1" className="field" value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('events.kind')}</span>
          <select className="field" value={kind} onChange={(e) => setKind(e.target.value)}>
            {KINDS.map((k) => <option key={k} value={k}>{labelFor(t, DETECT_CLASS, k)}</option>)}
          </select>
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('events.severity')}</span>
          <select className="field" value={severity} onChange={(e) => setSeverity(e.target.value as ManualSeverity)}>
            <option value="detection">{t('severity.detection')}</option>
            <option value="alert">{t('severity.alert')}</option>
          </select>
        </label>
        <label className="stack-1 min-w-[12rem] flex-1">
          <span className="block text-muted">{t('events.note')}</span>
          <input type="text" className="field" maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={busy}>{t('events.create')}</button>
      </div>
      {error && <p role="alert" className="text-danger">{error}</p>}
      <p className="text-xs text-muted">{t('events.hint', { zone })}</p>
    </form>
  );
}
