import { useState } from 'react';
import { Card } from '../components/ResourceView.tsx';
import { customSeconds, partSeconds, type CustomUnit } from '../lib/capture.ts';
import { COMMON_TIME_ZONES, browserTimeZone, formatClock, isTimeZone, nowMs } from '../lib/time.ts';
import { useMotion } from '../motion.tsx';
import { useT } from '../i18n/index.ts';
import { describeAuthError } from './AuthForm.tsx';

const OTHER = 'other';

interface Draft {
  /** A zone from the menu, or OTHER for the typed one. */
  pick: string;
  typed: string;
  length: string;
  unit: CustomUnit;
  /** Part length in whole minutes. */
  part: string;
}

function draftOf(zone: string, durationSeconds: number, partSeconds: number): Draft {
  const listed = COMMON_TIME_ZONES.includes(zone);
  const minutes = durationSeconds % 60 === 0;
  return {
    pick: listed ? zone : OTHER,
    typed: listed ? '' : zone,
    length: String(minutes ? durationSeconds / 60 : durationSeconds),
    unit: minutes ? 'minutes' : 'seconds',
    part: String(Math.round(partSeconds / 60)),
  };
}

/**
 * The instance time zone and capture defaults. An admin edits and saves them; anyone else who
 * reaches the page sees the zone in use.
 */
export function InstanceTimeSettings() {
  const tr = useT();
  const { isAdmin, instanceTimeZone, captureDefaults, saveInstanceTime } = useMotion();
  const zone = instanceTimeZone ?? 'UTC';
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  if (!isAdmin) {
    return (
      <Card title={tr('instanceTime.title')}>
        <p>{tr('instanceTime.viewer', { zone: instanceTimeZone ?? tr('instanceTime.browserZone', { zone: browserTimeZone() }) })}</p>
      </Card>
    );
  }

  const view = draft ?? draftOf(zone, captureDefaults.default_duration_seconds, captureDefaults.default_part_seconds);
  const edit = (change: Partial<Draft>) => {
    setDraft({ ...view, ...change });
    setSaved(false);
  };
  const chosenZone = view.pick === OTHER ? view.typed.trim() : view.pick;
  const zoneValid = isTimeZone(chosenZone);
  const length = customSeconds(view.length, view.unit);
  const part = partSeconds(view.part);
  const valid = zoneValid && length !== null && part !== null;

  async function save() {
    if (!valid || length === null || part === null) return;
    setBusy(true);
    setError(null);
    try {
      await saveInstanceTime(chosenZone, { default_part_seconds: part, default_duration_seconds: length });
      setDraft(null);
      setSaved(true);
    } catch (err) {
      setError(describeAuthError(err));
    }
    setBusy(false);
  }

  return (
    <Card title={tr('instanceTime.title')}>
      <form
        className="stack-3"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <fieldset className="stack-2" disabled={busy}>
          <legend className="font-medium">{tr('instanceTime.zoneLegend')}</legend>
          {/* The legend names the field; the menu is labelled by the same words, so the group shows them once. */}
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label={tr('instanceTime.zoneLegend')}
              className="hit rounded-control border border-line bg-panel px-2 py-1"
              value={view.pick}
              onChange={(e) => edit({ pick: e.target.value })}
            >
              {COMMON_TIME_ZONES.map((z) => (
                <option key={z} value={z}>{z}</option>
              ))}
              <option value={OTHER}>{tr('instanceTime.otherZone')}</option>
            </select>
            {view.pick === OTHER && (
              <input
                aria-label={tr('instanceTime.ianaName')}
                className="hit rounded-control border border-line bg-panel px-2 py-1"
                value={view.typed}
                placeholder="Europe/Madrid"
                aria-invalid={!zoneValid}
                onChange={(e) => edit({ typed: e.target.value })}
              />
            )}
          </div>
          <p className="text-xs text-muted">
            {zoneValid
              ? tr('instanceTime.nowIn', { time: formatClock(nowMs(), chosenZone, false), zone: chosenZone })
              : tr('instanceTime.unknownZone')}
          </p>
        </fieldset>
        <fieldset className="stack-2" disabled={busy}>
          <legend className="font-medium">{tr('instanceTime.defaultsLegend')}</legend>
          {/* Both lengths read the same way: a number, then its unit in a box of the same shape. The unit of
              the part length is fixed to minutes, so its box shows the unit without offering a choice. */}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="w-40 text-muted">{tr('instanceTime.recordingLength')}</span>
            <div className="flex items-center gap-2">
              <input
                className="hit w-24 rounded-control border border-line bg-panel px-2 py-1"
                inputMode="numeric"
                aria-label={tr('instanceTime.recordingLength')}
                value={view.length}
                aria-invalid={length === null}
                onChange={(e) => edit({ length: e.target.value })}
              />
              <select aria-label={tr('instanceTime.lengthUnit')} className="hit rounded-control border border-line bg-panel px-2 py-1" value={view.unit} onChange={(e) => edit({ unit: e.target.value as CustomUnit })}>
                <option value="seconds">{tr('capture.unit.seconds')}</option>
                <option value="minutes">{tr('capture.unit.minutes')}</option>
              </select>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="w-40 text-muted">{tr('instanceTime.partLength')}</span>
            <div className="flex items-center gap-2">
              <input
                className="hit w-24 rounded-control border border-line bg-panel px-2 py-1"
                inputMode="numeric"
                aria-label={tr('instanceTime.partLengthAria')}
                value={view.part}
                aria-invalid={part === null}
                onChange={(e) => edit({ part: e.target.value })}
              />
              <span className="rounded-control border border-line bg-panel px-2 py-1 text-muted">{tr('capture.unit.minutes')}</span>
            </div>
          </div>
          <p className="text-xs text-muted">
            {tr('instanceTime.defaultsHint')}
          </p>
        </fieldset>
        <div className="flex items-center gap-3">
          <button type="submit" className="btn btn-primary" disabled={busy || !valid || draft === null}>
            {tr('instanceTime.save')}
          </button>
          {saved && <span className="text-muted" role="status">{tr('instanceTime.saved')}</span>}
        </div>
        {error && <p role="alert" className="text-danger">{error}</p>}
      </form>
    </Card>
  );
}
