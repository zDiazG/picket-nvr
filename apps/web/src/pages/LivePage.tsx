import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { HubError, listCameras } from '../api/client.ts';
import type { Camera } from '../api/types.ts';
import { LiveView } from '../components/LiveView.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import { describeHubError } from '../lib/errors.ts';
import { t, useT } from '../i18n/index.ts';
import { CAPTURE, labelFor } from '../i18n/labels.ts';

export function CaptureBadge({ camera }: { camera: Camera }) {
  const { capture, stale, node_reachable } = camera.state;
  const ok = capture === 'capturing' && node_reachable && !stale;
  const t = useT();
  const text = !node_reachable ? t('state.offline') : stale ? t('state.stale') : labelFor(t, CAPTURE, capture);
  return (
    <span className={`inline-flex items-center gap-1 text-xs ${ok ? 'text-ok' : 'text-danger'}`}>
      <span aria-hidden="true" className={`h-2 w-2 rounded-full ${ok ? 'bg-ok' : 'bg-danger'}`} />
      {text}
    </span>
  );
}

export function LivePage() {
  const tr = useT();
  const [cameras, setCameras] = useState<Camera[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The camera whose movement panel is open. One at a time: the panel binds keys to the window. */
  const [moving, setMoving] = useState<string | null>(null);

  useEffect(() => {
    const ctl = new AbortController();
    listCameras(ctl.signal)
      .then((c) => setCameras(c.filter((x) => x.actions.includes('view_live') || x.actions.includes('view_archive'))))
      .catch((e: unknown) => {
        if (!ctl.signal.aborted) setError(e instanceof HubError ? describeHubError(e) : t('live.loadError'));
      });
    return () => ctl.abort();
  }, []);

  if (error) return <p role="alert" className="text-danger">{error}</p>;
  if (!cameras) return <p className="text-muted">{tr('live.loading')}</p>;
  if (cameras.length === 0) return <p className="text-muted">{tr('live.empty')}</p>;

  return (
    <ul className="tile-grid [grid-template-columns:repeat(auto-fill,minmax(min(100%,22rem),1fr))]" aria-label={tr('live.listLabel')}>
      {cameras.map((c) => (
        <li key={c.id} className="overflow-hidden rounded-lg border border-line bg-panel">
          {c.actions.includes('view_live') ? (
            <LiveView cameraId={c.id} className="aspect-video w-full" />
          ) : (
            <div className="grid aspect-video w-full place-items-center bg-black px-3 text-center text-sm text-muted">{tr('live.recordingsOnly')}</div>
          )}
          <div className="flex items-center justify-between gap-2 px-3 py-2">
            <Link to={`/camera/${encodeURIComponent(c.id)}`} className="truncate font-medium hover:underline">
              {c.name}
            </Link>
            <span className="flex items-center gap-2">
              {canMove(c) && c.actions.includes('view_live') && (
                <button
                  type="button"
                  className="btn"
                  aria-expanded={moving === c.id}
                  aria-label={tr('live.moveAria', { name: c.name })}
                  onClick={() => setMoving(moving === c.id ? null : c.id)}
                >
                  {tr('live.move')}
                </button>
              )}
              <CaptureBadge camera={c} />
            </span>
          </div>
          {moving === c.id && canMove(c) && c.actions.includes('view_live') && (
            <div className="border-t border-line p-2">
              <PtzControl camera={c} />
            </div>
          )}
        </li>
      ))}
    </ul>
  );
}
