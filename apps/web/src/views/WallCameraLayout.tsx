import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import { useControlsReveal } from '../hooks/useControlsReveal.ts';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { CameraVideoPanel } from './CameraVideoPanel.tsx';
import { ClipsPanel } from './ClipsPanel.tsx';
import { TimelinePanel } from './TimelinePanel.tsx';
import { TransportPanel } from './TransportPanel.tsx';

/** Idle time after which the overlay controls fade out. */
const IDLE_MS = 3000;

/**
 * The wall camera page: full-bleed picture, with transport, timeline and the camera name as overlays.
 * The overlays fade after IDLE_MS without pointer movement and stay while focus is inside them;
 * Escape hides them at once, or closes the clips and PTZ drawer first. The drawer is a panel at the right.
 */
export function WallCameraLayout(page: CameraPageModel) {
  const tr = useT();
  const { camera, id } = page;
  const { shown, show, hide, setPinned } = useControlsReveal(IDLE_MS);
  const [panels, setPanels] = useState(false);

  // Escape works wherever focus is, including on the page body after a click on the picture.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (panels) {
        e.preventDefault();
        setPanels(false);
        return;
      }
      hide();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [panels, hide]);

  return (
    <div
      className="wall-camera"
      data-controls={shown || panels ? 'shown' : 'hidden'}
      data-panels={panels ? 'open' : undefined}
      onPointerMove={show}
      onPointerDown={show}
      onFocus={() => setPinned(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setPinned(false);
      }}
    >
      <div className="wall-video">
        <CameraVideoPanel {...page} />
      </div>

      <div className="wall-top">
        <Link to="/" className="btn btn-sm">
          {tr('nav.live')}
        </Link>
        <h1 className="wall-name min-w-0 truncate text-base font-semibold">{camera?.name ?? id}</h1>
        {camera && <CaptureBadge camera={camera} />}
        <button type="button" className="btn btn-sm ml-auto" aria-expanded={panels} aria-controls="wall-drawer" onClick={() => setPanels((v) => !v)}>
          {tr('camera.wall.panels')}
        </button>
      </div>

      <div className="wall-bar">
        <TransportPanel {...page} />
        <TimelinePanel {...page} />
      </div>

      <aside id="wall-drawer" className="wall-drawer" aria-label={tr('camera.wall.panels')}>
        <div className="flex items-center justify-between gap-2 border-b border-line p-2">
          <h2 className="text-sm font-semibold">{tr('camera.wall.panels')}</h2>
          <button type="button" className="btn btn-sm" onClick={() => setPanels(false)}>
            {tr('camera.wall.close')}
          </button>
        </div>
        <div className="stack-3 p-2">
          <ClipsPanel {...page} />
          {camera && canMove(camera) && <PtzControl camera={camera} />}
        </div>
      </aside>
    </div>
  );
}
