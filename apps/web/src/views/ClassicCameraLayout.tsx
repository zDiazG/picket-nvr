import { Link } from 'react-router-dom';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { CameraVideoPanel } from './CameraVideoPanel.tsx';
import { ClipsPanel } from './ClipsPanel.tsx';
import { TimelinePanel } from './TimelinePanel.tsx';
import { TransportPanel } from './TransportPanel.tsx';

/** The stacked camera page: picture and transport, timeline, PTZ, recent clips. */
export function ClassicCameraLayout(page: CameraPageModel) {
  const tr = useT();
  const { camera, id } = page;
  return (
    <div className="mx-auto max-w-5xl space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/" className="text-accent hover:underline">{tr('nav.live')}</Link>
        <span className="text-muted" aria-hidden="true">/</span>
        <h1 className="text-base font-semibold">{camera?.name ?? id}</h1>
        {camera && <CaptureBadge camera={camera} />}
      </div>

      <div className="overflow-hidden rounded-lg border border-line bg-panel">
        <CameraVideoPanel {...page} />
        <TransportPanel {...page} />
      </div>

      <TimelinePanel {...page} />

      {camera && canMove(camera) && <PtzControl camera={camera} />}

      <ClipsPanel {...page} />
    </div>
  );
}
