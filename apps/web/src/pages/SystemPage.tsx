import { getAbout, getHealthOverview, getServiceHealth } from '../api/client.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { Card, ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { ReserveBar, StatusBadge } from '../components/StatusBadge.tsx';
import { useT } from '../i18n/index.ts';
import { NODE_ROLE, labelFor } from '../i18n/labels.ts';

export function SystemPage() {
  const t = useT();
  const health = useResource(getServiceHealth);
  const about = useResource(getAbout);
  const overview = useResource(getHealthOverview);

  return (
    <>
      <PageHeader actions={<button type="button" className="btn" onClick={overview.reload}>{t('system.refresh')}</button>}>{t('nav.system')}</PageHeader>
      <div className="mb-3">
        <Card title={t('system.hub')}>
          <ResourceView resource={health} title={t('system.health.title')} what={t('system.health.what')}>
            {(h) => (
              <p>
                {t('system.status')} <StatusBadge value={h.ready ? 'ready' : 'not ready'} />
              </p>
            )}
          </ResourceView>
          <ResourceView resource={about} title={t('system.about.title')} what={t('system.about.what')}>
            {(a) => (
              <p className="mt-1 text-muted">
                {a.name} {a.version}
                {a.commit ? ` (${a.commit.slice(0, 7)})` : ''}, {a.license}.{' '}
                <a className="text-accent hover:underline" href={a.source_url} rel="noreferrer">{t('system.source')}</a>
              </p>
            )}
          </ResourceView>
        </Card>
      </div>

      <ResourceView resource={overview} title={t('system.overview.title')} what={t('system.overview.what')}>
        {(o) => (
          <div className="stack-3">
            <p className="text-xs text-muted">{t('system.generated', { time: formatDateTime(o.generated_utc) })}</p>
            <Card title={t('system.nodesStorage')}>
              <div className="overflow-x-auto">
                <table className="w-full text-left table-stack">
                  <caption className="sr-only">{t('settings.section.nodes')}</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr><th className="p-2">{t('settings.nodes.node')}</th><th className="p-2">{t('settings.nodes.role')}</th><th className="p-2">{t('cameras.state')}</th><th className="p-2">{t('settings.nodes.lastContact')}</th><th className="p-2">{t('system.alerts')}</th><th className="w-48 p-2">{t('settings.freeSpace')}</th></tr>
                  </thead>
                  <tbody>
                    {o.nodes.map((n) => (
                      <tr key={n.node_id} className="border-t border-line">
                        <td data-label={t('settings.nodes.node')} className="p-2 font-medium">{n.node_id}</td>
                        <td data-label={t('settings.nodes.role')} className="p-2">{labelFor(t, NODE_ROLE, n.role)}</td>
                        <td data-label={t('cameras.state')} className="p-2"><StatusBadge value={n.stale && n.state === 'reachable' ? 'stale' : n.state} /></td>
                        <td data-label={t('settings.nodes.lastContact')} className="p-2">{formatDateTime(n.last_contact_utc)}</td>
                        <td data-label={t('system.alerts')} className="p-2">{n.open_alerts}</td>
                        <td data-label={t('settings.freeSpace')} className="p-2">
                          {n.reserve ? (
                            <div className="stack-1">
                              <ReserveBar free={n.reserve.free_bytes} reserve={n.reserve.reserve_bytes} />
                              <span className="text-xs text-muted">{t('system.freeReserve', { free: formatBytes(n.reserve.free_bytes), reserve: formatBytes(n.reserve.reserve_bytes) })}</span>
                            </div>
                          ) : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
            <Card title={t('nav.cameras')}>
              <ul className="grid gap-2 [grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--card-min)),1fr))]" aria-label={t('system.cameraHealth')}>
                {o.cameras.map((c) => (
                  <li key={c.camera_id} className="flex items-center justify-between gap-2 rounded-control border border-line px-3 py-2">
                    <span className="truncate">{c.name}</span>
                    <span className="flex gap-3">
                      <StatusBadge value={c.state.node_reachable ? c.state.capture : 'offline'} />
                      <StatusBadge value={c.state.recording} />
                    </span>
                  </li>
                ))}
              </ul>
            </Card>
          </div>
        )}
      </ResourceView>
    </>
  );
}
