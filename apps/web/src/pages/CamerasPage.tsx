import { Link, useParams } from 'react-router-dom';
import { getCamera, listCameras } from '../api/client.ts';
import { useCallback, useState } from 'react';
import { formatDateTime } from '../lib/format.ts';
import { useRoles } from '../lib/access.ts';
import { useResource } from '../lib/resource.ts';
import { CameraSettings } from '../components/CameraSettings.tsx';
import { RemoveCamera } from '../components/RemoveCamera.tsx';
import { Card, ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { useT } from '../i18n/index.ts';
import { DETECTION, DETECTION_REASON, GRANT_ACTION, RECORDING, labelFor } from '../i18n/labels.ts';

export function CamerasPage() {
  const t = useT();
  const cameras = useResource(listCameras);
  const isAdmin = useRoles().includes('admin');
  return (
    <>
      <PageHeader
        actions={
          isAdmin ? (
            <>
              <Link to="/cameras/import" className="btn">{t('cameras.import')}</Link>
              <Link to="/cameras/new" className="btn btn-primary">{t('cameras.add')}</Link>
            </>
          ) : undefined
        }
      >
        {t('nav.cameras')}
      </PageHeader>
      <ResourceView resource={cameras} title={t('nav.cameras')} what={t('cameras.unavailableWhat')}>
        {(list) =>
          list.length === 0 ? (
            <p className="text-muted">{t('cameras.empty')}{isAdmin && ` ${t('cameras.emptyAdmin')}`}</p>
          ) : (
            <div className="overflow-x-auto rounded-card border border-line bg-panel">
              <table className="w-full text-left table-stack">
                <caption className="sr-only">{t('nav.cameras')}</caption>
                <thead className="text-xs uppercase text-muted">
                  <tr>
                    <th className="p-2">{t('cameras.col.name')}</th>
                    <th className="p-2">{t('cameras.col.capture')}</th>
                    <th className="p-2">{t('cameras.col.recording')}</th>
                    <th className="p-2">{t('cameras.col.detection')}</th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((c) => (
                    <tr key={c.id} className="border-t border-line">
                      <td data-label={t('cameras.col.name')} className="p-2">
                        <Link to={`/cameras/${encodeURIComponent(c.id)}`} className="font-medium text-accent hover:underline">
                          {c.name}
                        </Link>
                      </td>
                      <td data-label={t('cameras.col.capture')} className="p-2"><CaptureBadge camera={c} /></td>
                      <td data-label={t('cameras.col.recording')} className="p-2">{labelFor(t, RECORDING, c.state.recording)}</td>
                      <td data-label={t('cameras.col.detection')} className="p-2">{labelFor(t, DETECTION, c.state.detection)}</td>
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
  const t = useT();
  const load = useCallback((signal: AbortSignal) => getCamera(id, signal), [id]);
  const camera = useResource(load);
  const isAdmin = useRoles().includes('admin');
  const q = encodeURIComponent(id);
  const [removed, setRemoved] = useState<string | null>(null);
  if (removed !== null) {
    return (
      <div className="stack-2" role="status">
        <h1 className="text-lg font-semibold">{t('cameras.removed')}</h1>
        <p>{t('cameras.removedBody', { name: removed })}</p>
        <Link to="/cameras" className="btn">{t('camera.backToCameras')}</Link>
      </div>
    );
  }
  return (
    <ResourceView resource={camera} title={t('cameras.detailsTitle')} what={t('cameras.detailsWhat')}>
      {(c) => (
        <>
          <PageHeader
            actions={
              <>
                {c.actions.includes('view_live') && <Link to="/" className="btn">{t('nav.live')}</Link>}
                {c.actions.includes('view_archive') && <Link to={`/camera/${q}`} className="btn">{t('cameras.open')}</Link>}
              </>
            }
          >
            {c.name}
          </PageHeader>
          <div className="grid gap-3 md:grid-cols-2">
            <Card title={t('cameras.state')}>
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
                <dt className="text-muted">{t('cameras.col.capture')}</dt><dd><CaptureBadge camera={c} /></dd>
                <dt className="text-muted">{t('cameras.col.recording')}</dt><dd>{labelFor(t, RECORDING, c.state.recording)}</dd>
                <dt className="text-muted">{t('cameras.col.detection')}</dt><dd>{labelFor(t, DETECTION, c.state.detection)}{c.state.detection_reason ? ` (${labelFor(t, DETECTION_REASON, c.state.detection_reason)})` : ''}</dd>
                <dt className="text-muted">{t('cameras.lastSegment')}</dt><dd>{formatDateTime(c.state.last_segment_utc)}</dd>
                <dt className="text-muted">{t('cameras.offlineSince')}</dt><dd>{formatDateTime(c.state.offline_since_utc)}</dd>
              </dl>
            </Card>
            <Card title={t('cameras.capabilities')}>
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
                <dt className="text-muted">PTZ</dt><dd>{c.capabilities.ptz ? t('common.yes') : t('common.no')}</dd>
                <dt className="text-muted">{t('ptz.presetsAria')}</dt><dd>{c.capabilities.presets ? t('common.yes') : t('common.no')}</dd>
                <dt className="text-muted">{t('cameras.yourActions')}</dt><dd>{c.actions.map((a) => labelFor(t, GRANT_ACTION, a)).join(', ') || t('common.none')}</dd>
                {c.nodes && (
                  <>
                    <dt className="text-muted">{t('cameras.visionNode')}</dt><dd>{c.nodes.vision_node_id ?? '-'}</dd>
                    <dt className="text-muted">{t('cameras.storageNode')}</dt><dd>{c.nodes.storage_node_id ?? '-'}</dd>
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
