import { Link, useParams } from 'react-router-dom';
import { getCamera, listCameras } from '../api/client.ts';
import { useCallback, useState } from 'react';
import { formatDateTime } from '../lib/format.ts';
import { useRoles } from '../lib/access.ts';
import { useResource } from '../lib/resource.ts';
import { CameraSettings } from '../components/CameraSettings.tsx';
import { RemoveCamera } from '../components/RemoveCamera.tsx';
import { Card, PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { CaptureBadge } from './LivePage.tsx';

export function CamerasPage() {
  const cameras = useResource(listCameras);
  const isAdmin = useRoles().includes('admin');
  return (
    <>
      <PageTitle
        actions={
          isAdmin ? (
            <>
              <Link to="/cameras/import" className="btn">Import configuration</Link>
              <Link to="/cameras/new" className="btn btn-primary">Add camera</Link>
            </>
          ) : undefined
        }
      >
        Cameras
      </PageTitle>
      <ResourceView resource={cameras} title="cameras" what="list your cameras.">
        {(list) =>
          list.length === 0 ? (
            <p className="text-muted">No cameras yet.{isAdmin && ' Use Add camera to connect the first one.'}</p>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-line bg-panel">
              <table className="w-full text-left">
                <caption className="sr-only">Cameras</caption>
                <thead className="text-xs uppercase text-muted">
                  <tr>
                    <th className="p-2">Name</th>
                    <th className="p-2">Capture</th>
                    <th className="p-2">Recording</th>
                    <th className="p-2">Detection</th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((c) => (
                    <tr key={c.id} className="border-t border-line">
                      <td className="p-2">
                        <Link to={`/cameras/${encodeURIComponent(c.id)}`} className="font-medium text-accent hover:underline">
                          {c.name}
                        </Link>
                      </td>
                      <td className="p-2"><CaptureBadge camera={c} /></td>
                      <td className="p-2">{c.state.recording}</td>
                      <td className="p-2">{c.state.detection}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
      </ResourceView>
    </>
  );
}

export function CameraDetailRoute() {
  const { id = '' } = useParams();
  return <CameraDetail key={id} id={id} />;
}

function CameraDetail({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => getCamera(id, signal), [id]);
  const camera = useResource(load);
  const isAdmin = useRoles().includes('admin');
  const q = encodeURIComponent(id);
  const [removed, setRemoved] = useState<string | null>(null);
  if (removed !== null) {
    return (
      <div className="space-y-2" role="status">
        <h1 className="text-lg font-semibold">Camera removed</h1>
        <p>{removed} is no longer on the hub or its storage node. Its footage stays under retention.</p>
        <Link to="/cameras" className="btn">Back to cameras</Link>
      </div>
    );
  }
  return (
    <ResourceView resource={camera} title="camera details" what="show the camera's state and settings.">
      {(c) => (
        <>
          <PageTitle
            actions={
              <>
                {c.actions.includes('view_live') && <Link to="/" className="btn">Live</Link>}
                {c.actions.includes('view_archive') && <Link to={`/camera/${q}`} className="btn">Recordings</Link>}
              </>
            }
          >
            {c.name}
          </PageTitle>
          <div className="grid gap-3 md:grid-cols-2">
            <Card title="State">
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
                <dt className="text-muted">Capture</dt><dd><CaptureBadge camera={c} /></dd>
                <dt className="text-muted">Recording</dt><dd>{c.state.recording}</dd>
                <dt className="text-muted">Detection</dt><dd>{c.state.detection}{c.state.detection_reason ? ` (${c.state.detection_reason.replaceAll('_', ' ')})` : ''}</dd>
                <dt className="text-muted">Last segment</dt><dd>{formatDateTime(c.state.last_segment_utc)}</dd>
                <dt className="text-muted">Offline since</dt><dd>{formatDateTime(c.state.offline_since_utc)}</dd>
              </dl>
            </Card>
            <Card title="Capabilities and access">
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
                <dt className="text-muted">PTZ</dt><dd>{c.capabilities.ptz ? 'yes' : 'no'}</dd>
                <dt className="text-muted">Presets</dt><dd>{c.capabilities.presets ? 'yes' : 'no'}</dd>
                <dt className="text-muted">Your actions</dt><dd>{c.actions.join(', ') || 'none'}</dd>
                {c.nodes && (
                  <>
                    <dt className="text-muted">Vision node</dt><dd>{c.nodes.vision_node_id ?? '-'}</dd>
                    <dt className="text-muted">Storage node</dt><dd>{c.nodes.storage_node_id ?? '-'}</dd>
                  </>
                )}
              </dl>
            </Card>
          </div>
          {isAdmin ? (
            <CameraSettings camera={c} onChanged={camera.reload} />
          ) : null}
          {isAdmin && <RemoveCamera camera={c} onRemoved={() => setRemoved(c.name)} />}
        </>
      )}
    </ResourceView>
  );
}
