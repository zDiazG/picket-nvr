import { useCallback, useState } from 'react';
import { Link } from 'react-router-dom';
import { eventThumbnailUrl, listCameras, listEvents } from '../api/client.ts';
import type { Severity } from '../api/types.ts';
import { formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';

const SEVERITIES: Severity[] = ['alert', 'detection', 'motion'];

export function EventsPage() {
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
      <PageTitle>Events</PageTitle>
      <div className="mb-3 flex flex-wrap gap-2">
        <label className="flex items-center gap-2 text-muted">
          Camera
          <select className="field !w-auto" value={cameraId} onChange={(e) => setCameraId(e.target.value)}>
            <option value="">All cameras</option>
            {[...names].map(([id, name]) => (
              <option key={id} value={id}>{name}</option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-muted">
          Severity
          <select className="field !w-auto" value={severity} onChange={(e) => setSeverity(e.target.value as '' | Severity)}>
            <option value="">All</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </label>
      </div>
      <ResourceView resource={events} title="events" what="list detections and alerts for the cameras you may review, newest first.">
        {(page) =>
          page.events.length === 0 ? (
            <p className="text-muted">No events match.</p>
          ) : (
            <>
              <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,15rem),1fr))]" aria-label="Events">
                {page.events.map((e) => (
                  <li key={e.id} className={`overflow-hidden rounded-lg border border-line bg-panel ${e.reviewed ? 'opacity-60' : ''}`}>
                    {e.has_thumbnail ? (
                      <img src={eventThumbnailUrl(e.id)} alt="" loading="lazy" className="aspect-video w-full bg-panel2 object-cover" />
                    ) : (
                      <div className="aspect-video w-full bg-panel2" aria-hidden="true" />
                    )}
                    <div className="space-y-0.5 px-3 py-2">
                      <p className="font-medium">
                        <span className={e.severity === 'alert' ? 'text-unc' : 'text-muted'}>{e.severity}</span> · {e.label}
                      </p>
                      <p className="text-muted">
                        {names.get(e.camera_id) ?? e.camera_id} · {formatDateTime(e.start_utc)}
                      </p>
                      {e.footage.state === 'expired' && <p className="text-xs text-muted">Footage expired</p>}
                      {e.footage.state === 'available' && (
                        <Link to={`/camera/${encodeURIComponent(e.camera_id)}`} className="text-xs text-accent hover:underline">
                          Open recordings
                        </Link>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              {page.next_cursor && <p className="mt-3 text-muted">Showing the newest {page.events.length}. Narrow the filters to see older ones.</p>}
            </>
          )
        }
      </ResourceView>
    </>
  );
}
