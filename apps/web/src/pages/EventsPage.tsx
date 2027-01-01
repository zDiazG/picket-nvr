import { useCallback, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { deleteEvent, eventThumbnailUrl, listCameras, listEvents, reviewEvent } from '../api/client.ts';
import type { HubEvent, Severity } from '../api/types.ts';
import { formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { useT, type MessageKey } from '../i18n/index.ts';
import { DETECT_CLASS, labelFor } from '../i18n/labels.ts';
import { useSubmit } from './AuthForm.tsx';
import { NewEvent } from './NewEvent.tsx';

const SEVERITIES: Severity[] = ['alert', 'detection', 'motion'];

const SEVERITY_LABEL: Record<Severity, MessageKey> = {
  alert: 'severity.alert',
  detection: 'severity.detection',
  motion: 'severity.motion',
};

/** Reviewed and delete, for a user who holds the review grant on the event's camera. */
function EventActions({ event, camera, onChanged }: { event: HubEvent; camera: string; onChanged: () => void }) {
  const t = useT();
  const { busy, error, run } = useSubmit();
  const [asking, setAsking] = useState(false);
  const act = (call: () => Promise<unknown>) =>
    void run(async () => { await call(); }).then((done) => { if (done) onChanged(); });
  return (
    <>
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => act(() => reviewEvent(event.id, !event.reviewed))}>
          {event.reviewed ? t('events.markUnreviewed') : t('events.markReviewed')}
        </button>
        {event.source === 'manual' && !asking && (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setAsking(true)}
            aria-label={t('events.deleteAria', { at: formatDateTime(event.start_utc), camera })}>
            {t('common.delete')}
          </button>
        )}
        {asking && (
          <>
            <button type="button" className="btn btn-sm !border-danger !text-danger" disabled={busy} onClick={() => act(() => deleteEvent(event.id))}>
              {t('events.deleteConfirm')}
            </button>
            <button type="button" className="btn btn-sm" disabled={busy} autoFocus onClick={() => setAsking(false)}>{t('common.cancel')}</button>
          </>
        )}
      </div>
      {error && <p role="alert" className="text-danger">{error}</p>}
    </>
  );
}

export function EventsPage() {
  const t = useT();
  // ?camera=&at= come from the camera page's Mark event button and fill the form.
  const [params] = useSearchParams();
  const at = Date.parse(params.get('at') ?? '');
  const draft = params.get('camera') && !Number.isNaN(at) ? { cameraId: params.get('camera') ?? '', atMs: at } : null;
  const [unreviewed, setUnreviewed] = useState(false);
  const [cameraId, setCameraId] = useState('');
  const [severity, setSeverity] = useState<'' | Severity>('');
  const load = useCallback(
    (signal: AbortSignal) =>
      listEvents({ camera_id: cameraId || undefined, severity: severity || undefined, reviewed: unreviewed ? false : undefined, limit: 100 }, signal),
    [cameraId, severity, unreviewed],
  );
  const events = useResource(load);
  const cameras = useResource(listCameras);
  const list = cameras.status === 'ready' ? cameras.data : [];
  const names = new Map(list.map((c) => [c.id, c.name]));
  const reviewable = list.filter((c) => c.actions.includes('review'));
  const mayReview = new Set(reviewable.map((c) => c.id));

  return (
    <>
      <PageHeader>{t('nav.events')}</PageHeader>
      {reviewable.length > 0 && events.status !== 'unavailable' && (
        <NewEvent key={params.toString()} cameras={reviewable} draft={draft} onCreated={events.reload} />
      )}
      <div className="mb-3 flex flex-wrap gap-2">
        <label className="flex items-center gap-2 text-muted">
          {t('camera.login.camera')}
          <select className="field !w-auto" value={cameraId} onChange={(e) => setCameraId(e.target.value)}>
            <option value="">{t('events.allCameras')}</option>
            {[...names].map(([id, name]) => (
              <option key={id} value={id}>{name}</option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-muted">
          {t('events.severity')}
          <select className="field !w-auto" value={severity} onChange={(e) => setSeverity(e.target.value as '' | Severity)}>
            <option value="">{t('recentClips.kind.all')}</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>{t(SEVERITY_LABEL[s])}</option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-muted">
          <input type="checkbox" checked={unreviewed} onChange={(e) => setUnreviewed(e.target.checked)} />
          {t('events.unreviewed')}
        </label>
      </div>
      <ResourceView resource={events} title={t('events.resourceTitle')} what={t('events.what')}>
        {(page) =>
          page.events.length === 0 ? (
            <p className="text-muted">{t('events.none')}</p>
          ) : (
            <>
              <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--card-min)),1fr))]" aria-label={t('nav.events')}>
                {page.events.map((e) => (
                  <li key={e.id} className={`overflow-hidden rounded-card border border-line bg-panel ${e.reviewed ? 'opacity-60' : ''}`}>
                    {e.has_thumbnail && (
                      <img src={eventThumbnailUrl(e.id)} alt="" loading="lazy" className="aspect-video w-full bg-panel2 object-cover" />
                    )}
                    <div className="stack-half px-3 py-2">
                      <p className="font-medium">
                        <span className={e.severity === 'alert' ? 'text-unc' : 'text-muted'}>{t(SEVERITY_LABEL[e.severity])}</span> · {labelFor(t, DETECT_CLASS, e.label)}
                      </p>
                      <p className="text-muted">
                        {names.get(e.camera_id) ?? e.camera_id} · {formatDateTime(e.start_utc)}
                      </p>
                      {e.description && <p className="break-words">{e.description}</p>}
                      {e.footage.state === 'expired' && <p className="text-xs text-muted">{t('events.footageExpired')}</p>}
                      {(e.footage.state === 'available' || e.footage.state === 'unknown') && (
                        <Link to={`/camera/${encodeURIComponent(e.camera_id)}?at=${encodeURIComponent(e.start_utc)}`} className="text-xs text-accent hover:underline">
                          {t('events.openRecordings')}
                        </Link>
                      )}
                      {mayReview.has(e.camera_id) && (
                        <EventActions event={e} camera={names.get(e.camera_id) ?? e.camera_id} onChanged={events.reload} />
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              {page.next_cursor && <p className="mt-3 text-muted">{t('events.showingNewest', { count: page.events.length })}</p>}
            </>
          )
        }
      </ResourceView>
    </>
  );
}
