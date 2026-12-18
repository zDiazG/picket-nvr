import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useCameraPage } from '../hooks/useCameraPage.ts';
import { useVariant } from '../hooks/useVariant.ts';
import { ClassicCameraLayout } from '../views/ClassicCameraLayout.tsx';
import { WallCameraLayout } from '../views/WallCameraLayout.tsx';
import { WorkspaceCameraLayout } from '../views/WorkspaceCameraLayout.tsx';
import { useT } from '../i18n/index.ts';

export function CameraRoute() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  const at = Date.parse(params.get('at') ?? '');
  // ?at=<UTC time> opens the recording at that moment, as the Media page's 24/7 cards link it.
  return <CameraPage key={id} id={id} startAt={Number.isNaN(at) ? null : at} />;
}

function CameraPage({ id, startAt }: { id: string; startAt: number | null }) {
  const tr = useT();
  const page = useCameraPage(id, startAt);
  const variant = useVariant();
  if (page.cameraError) {
    return (
      <div className="stack-2">
        <p role="alert" className="text-danger">{page.cameraError}</p>
        <Link to="/" className="text-accent hover:underline">{tr('camera.backToCameras')}</Link>
      </div>
    );
  }
  if (variant === 'workspace') return <WorkspaceCameraLayout {...page} />;
  if (variant === 'wall') return <WallCameraLayout {...page} />;
  return <ClassicCameraLayout {...page} />;
}
