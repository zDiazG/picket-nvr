import { useEffect, useState, type FormEvent } from 'react';
import { createExport, deleteExport, exportDownloadUrl, listCameras, listExports } from '../api/client.ts';
import type { Camera, ExportJob } from '../api/types.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { MINUTE, nowMs, useTimeZone, zonedParts, zonedTimeToUtc } from '../lib/time.ts';
import { ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { useT } from '../i18n/index.ts';
import { EXPORT_FAILURE, EXPORT_STATE, labelFor } from '../i18n/labels.ts';
import { useSubmit } from './AuthForm.tsx';

/** How often the list is read again while a job waits or runs. */
export const POLL_MS = 2000;

const active = (j: ExportJob) => j.state === 'queued' || j.state === 'running';

/** An instant as the value of a datetime-local input, in the given zone. */
function toLocalInput(ms: number, timeZone: string): string {
  const p = zonedParts(ms, timeZone);
  const two = (n: number) => String(n).padStart(2, '0');
  return `${p.year}-${two(p.month)}-${two(p.day)}T${two(p.hour)}:${two(p.minute)}`;
}

/** The UTC timestamp of a datetime-local value in the given zone. */
function fromLocalInput(value: string, timeZone: string): string {
  const [y = 0, mo = 0, d = 0, h = 0, mi = 0] = value.split(/\D/).map(Number);
  return new Date(zonedTimeToUtc(y, mo, d, h, mi, timeZone)).toISOString();
}

function NewExport({ cameras, onCreated }: { cameras: Camera[]; onCreated: () => void }) {
  const t = useT();
  const zone = useTimeZone();
  const { busy, error, run } = useSubmit();
  const [chosen, setChosen] = useState('');
  // The last closed recording can be a few minutes old, so the first suggestion ends before now.
  const [suggested] = useState(() => ({ from: nowMs() - 20 * MINUTE, to: nowMs() - 10 * MINUTE }));
  const [typed, setTyped] = useState<{ from?: string; to?: string }>({});
  const camera = chosen || (cameras[0]?.id ?? '');
  const from = typed.from ?? toLocalInput(suggested.from, zone);
  const to = typed.to ?? toLocalInput(suggested.to, zone);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const done = await run(async () => {
      await createExport(camera, fromLocalInput(from, zone), fromLocalInput(to, zone));
    });
    if (done) onCreated();
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="stack-3 rounded-card border border-line bg-panel p-3" aria-labelledby="new-export">
      <h2 id="new-export" className="font-semibold">{t('exports.new')}</h2>
      <div className="flex flex-wrap items-end gap-3">
        <label className="stack-1">
          <span className="block text-muted">{t('camera.login.camera')}</span>
          <select className="field" value={camera} onChange={(e) => setChosen(e.target.value)}>
            {cameras.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('exports.from')}</span>
          <input type="datetime-local" className="field" required value={from} onChange={(e) => setTyped((v) => ({ ...v, from: e.target.value }))} />
        </label>
        <label className="stack-1">
          <span className="block text-muted">{t('exports.to')}</span>
          <input type="datetime-local" className="field" required value={to} onChange={(e) => setTyped((v) => ({ ...v, to: e.target.value }))} />
        </label>
        <button type="submit" className="btn" disabled={busy}>{t('exports.start')}</button>
      </div>
      {error && <p role="alert" className="text-danger">{error}</p>}
      <p className="text-xs text-muted">{t('exports.hint', { zone })}</p>
    </form>
  );
}

export function ExportsPage() {
  const t = useT();
  const exports = useResource(listExports);
  const cameras = useResource(listCameras);
  const removal = useSubmit();
  const list = cameras.status === 'ready' ? cameras.data : [];
  const names = new Map(list.map((c) => [c.id, c.name]));
  const allowed = list.filter((c) => c.actions.includes('export'));

  const { reload } = exports;
  const waiting = exports.status === 'ready' && exports.data.jobs.some(active);
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, reload]);

  const remove = (id: string) => void removal.run(() => deleteExport(id)).then(reload);

  return (
    <>
      <PageHeader>{t('nav.exports')}</PageHeader>
      <ResourceView resource={exports} title={t('exports.resourceTitle')} what={t('exports.what')}>
        {({ jobs, quota }) => (
          <div className="stack-3">
            {allowed.length > 0 && <NewExport cameras={allowed} onCreated={reload} />}
            <p className="text-muted">
              {t('exports.quota', { used: formatBytes(quota.used_bytes), max: formatBytes(quota.max_bytes) })}
            </p>
            {removal.error && <p role="alert" className="text-danger">{removal.error}</p>}
            {jobs.length === 0 ? (
              <p className="text-muted">{t('exports.none')}</p>
            ) : (
              <div className="overflow-x-auto rounded-card border border-line bg-panel">
                <table className="w-full text-left table-stack">
                  <caption className="sr-only">{t('exports.jobsCaption')}</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr>
                      <th className="p-2">{t('camera.login.camera')}</th>
                      <th className="p-2">{t('exports.col.range')}</th>
                      <th className="p-2">{t('exports.col.state')}</th>
                      <th className="p-2">{t('exports.col.size')}</th>
                      <th className="p-2"><span className="sr-only">{t('common.download')}</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.map((j) => {
                      const name = names.get(j.camera_id) ?? j.camera_id;
                      const range = t('exports.range', { from: formatDateTime(j.from_utc), to: formatDateTime(j.to_utc) });
                      return (
                        <tr key={j.id} className="border-t border-line">
                          <td data-label={t('camera.login.camera')} className="p-2">{name}</td>
                          <td data-label={t('exports.col.range')} className="p-2">{range}</td>
                          <td data-label={t('exports.col.state')} className="p-2">
                            {t(EXPORT_STATE[j.state])}
                            {j.failure_code ? ` (${labelFor(t, EXPORT_FAILURE, j.failure_code)})` : ''}
                          </td>
                          <td data-label={t('exports.col.size')} className="p-2">{j.byte_length ? formatBytes(j.byte_length) : '-'}</td>
                          <td className="p-2">
                            <div className="flex flex-wrap items-center gap-3">
                              {j.state === 'ready' && (
                                <a className="text-accent hover:underline" href={exportDownloadUrl(j.id)} download>{t('common.download')}</a>
                              )}
                              <button type="button" className="btn btn-sm" disabled={removal.busy} onClick={() => remove(j.id)}
                                aria-label={t('exports.deleteAria', { camera: name, range })}>
                                {active(j) ? t('common.cancel') : t('common.delete')}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </ResourceView>
    </>
  );
}
