import { PtzControl, canMove } from '../components/PtzControl.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { PageHeader } from '../components/PageHeader.tsx';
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
    <div className="mx-auto max-w-5xl stack-2">
      <PageHeader breadcrumbs={[{ label: tr('nav.live'), to: '/' }]} actions={camera && <CaptureBadge camera={camera} />}>
        {camera?.name ?? id}
      </PageHeader>

      <div className="overflow-hidden rounded-card border border-line bg-panel">
        <CameraVideoPanel {...page} />
        <TransportPanel {...page} />
      </div>

      <TimelinePanel {...page} />

      {camera && canMove(camera) && <PtzControl camera={camera} />}

      <ClipsPanel {...page} />
    </div>
  );
}
