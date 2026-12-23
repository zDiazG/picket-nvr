import { useState } from 'react';
import { Link } from 'react-router-dom';
import { LiveView } from '../components/LiveView.tsx';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import type { LiveWall } from '../hooks/useLiveWall.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { useT } from '../i18n/index.ts';

/**
 * The live wall: a uniform tile grid of the status line of each state. With `focusWall` (the
 * workspace layout) one tile is large and the rest form a strip under it; a strip tile's Focus
 * button promotes it. Promotion only reorders with CSS, so no tile remounts and no stream restarts.
 */
export function LiveGridView({ cameras, error, moving, toggleMove, retry, focusWall = false }: LiveWall & { focusWall?: boolean }) {
  const tr = useT();
  const { isAdmin } = useAppearance();
  const [focusId, setFocusId] = useState<string | null>(null);
  if (error) {
    return (
      <section role="alert" className="mx-auto mt-8 grid max-w-md justify-items-center gap-3 rounded-card border border-line bg-panel p-6 text-center">
        <h2 className="text-base font-semibold">{tr('live.errorTitle')}</h2>
        <p className="text-danger">{error}</p>
        <button type="button" className="btn btn-primary" onClick={retry}>{tr('common.tryAgain')}</button>
      </section>
    );
  }
  if (!cameras) return <p className="text-muted">{tr('live.loading')}</p>;
  if (cameras.length === 0) {
    return (
      <section className="mx-auto mt-8 grid max-w-md justify-items-center gap-3 text-center">
        <h2 className="text-base font-semibold">{tr('live.empty')}</h2>
        <p className="text-muted">{tr(isAdmin ? 'live.emptyAdmin' : 'live.emptyUser')}</p>
        {isAdmin && <Link to="/cameras/new" className="btn btn-primary">{tr('live.addCamera')}</Link>}
      </section>
    );
  }
  const focused = focusWall && cameras.length > 1 ? (cameras.find((c) => c.id === focusId) ?? cameras[0]) : null;

  return (
    <ul
      className="tile-grid"
      aria-label={tr('live.listLabel')}
      data-focus-wall={focused ? '' : undefined}
    >
      {cameras.map((c) => (
        <li
          key={c.id}
          data-focused={focused?.id === c.id ? '' : undefined}
          className="tile-item relative overflow-hidden rounded-card border border-line bg-panel"
        >
          {c.actions.includes('view_live') ? (
            <LiveView cameraId={c.id} profilePreference="sd" className="tile-media aspect-video w-full" />
          ) : (
            <div className="grid aspect-video w-full place-items-center bg-black px-3 text-center text-sm text-muted">{tr('live.recordingsOnly')}</div>
          )}
          <div className="tile-info flex items-center justify-between gap-2 px-3 py-2">
            <Link to={`/camera/${encodeURIComponent(c.id)}`} className="truncate font-medium hover:underline">
              {c.name}
            </Link>
            <span className="flex items-center gap-2">
              {focused && focused.id !== c.id && (
                <button
                  type="button"
                  className="btn"
                  aria-label={tr('live.focusAria', { name: c.name })}
                  onClick={() => setFocusId(c.id)}
                >
                  {tr('live.focus')}
                </button>
              )}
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
