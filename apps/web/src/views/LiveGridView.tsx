import { Link } from 'react-router-dom';
import { LiveView } from '../components/LiveView.tsx';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import type { LiveWall } from '../hooks/useLiveWall.ts';
import { useT } from '../i18n/index.ts';

/** The uniform tile grid of the live wall, with the status line of each state. */
export function LiveGridView({ cameras, error, moving, toggleMove }: LiveWall) {
  const tr = useT();
  if (error) return <p role="alert" className="text-danger">{error}</p>;
  if (!cameras) return <p className="text-muted">{tr('live.loading')}</p>;
  if (cameras.length === 0) return <p className="text-muted">{tr('live.empty')}</p>;

  return (
    <ul className="tile-grid [grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--tile-min)),1fr))]" aria-label={tr('live.listLabel')}>
      {cameras.map((c) => (
        <li key={c.id} className="overflow-hidden rounded-card border border-line bg-panel">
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
                  onClick={() => toggleMove(c.id)}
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
