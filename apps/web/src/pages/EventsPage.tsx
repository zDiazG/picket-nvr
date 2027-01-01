import { useCallback, useState } from 'react';
import { Link } from 'react-router-dom';
import { eventThumbnailUrl, listCameras, listEvents } from '../api/client.ts';
import type { Severity } from '../api/types.ts';
import { formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { useT, type MessageKey } from '../i18n/index.ts';
import { DETECT_CLASS, labelFor } from '../i18n/labels.ts';

const SEVERITIES: Severity[] = ['alert', 'detection', 'motion'];

const SEVERITY_LABEL: Record<Severity, MessageKey> = {
  alert: 'severity.alert',
  detection: 'severity.detection',
  motion: 'severity.motion',
};

export function EventsPage() {
  const t = useT();
  const [cameraId, setCameraId] = useState('');
  const [severity, setSeverity] = useState<'' | Severity>('');
  const load = useCallback(
    (signal: AbortSignal) =>
      listEvents({ camera_id: cameraId || undefined, severity: severity || undefined, limit: 100 }, signal),
    [cameraId, severity],
  );
  const events = useResource(load);
  const cameras = useResource(listCameras);
  const names = new Map(cameras.status === 'ready' ? cameras.data.map((c) => [c.id, c.name]) : []);

  return (
    <>
      <PageHeader>{t('nav.events')}</PageHeader>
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
                    {e.has_thumbnail ? (
                      <img src={eventThumbnailUrl(e.id)} alt="" loading="lazy" className="aspect-video w-full bg-panel2 object-cover" />
                    ) : (
                      <div className="aspect-video w-full bg-panel2" aria-hidden="true" />
                    )}
                    <div className="stack-half px-3 py-2">
                      <p className="font-medium">
                        <span className={e.severity === 'alert' ? 'text-unc' : 'text-muted'}>{t(SEVERITY_LABEL[e.severity])}</span> · {labelFor(t, DETECT_CLASS, e.label)}
                      </p>
                      <p className="text-muted">
                        {names.get(e.camera_id) ?? e.camera_id} · {formatDateTime(e.start_utc)}
                      </p>
                      {e.footage.state === 'expired' && <p className="text-xs text-muted">{t('events.footageExpired')}</p>}
                      {(e.footage.state === 'available' || e.footage.state === 'unknown') && (
                        <Link to={`/camera/${encodeURIComponent(e.camera_id)}?at=${encodeURIComponent(e.start_utc)}`} className="text-xs text-accent hover:underline">
                          {t('events.openRecordings')}
                        </Link>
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
