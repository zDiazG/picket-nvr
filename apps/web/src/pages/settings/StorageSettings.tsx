import { getHealthOverview } from '../../api/client.ts';
import { Card, ResourceView, Unavailable } from '../../components/ResourceView.tsx';
import { ReserveBar } from '../../components/StatusBadge.tsx';
import { formatBytes } from '../../lib/format.ts';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';

export function StorageSettings() {
  const t = useT();
  const overview = useResource(getHealthOverview);
  return (
    <div className="space-y-3">
      <Card title={t('settings.freeSpace')}>
        <ResourceView resource={overview} title={t('settings.storageFigures')} what={t('settings.storageWhat')}>
          {(o) => {
            const nodes = o.nodes.filter((n) => n.reserve);
            return nodes.length === 0 ? (
              <p className="text-muted">{t('settings.noStorage')}</p>
            ) : (
              <ul className="space-y-3">
                {nodes.map((n) => (
                  <li key={n.node_id} className="space-y-1">
                    <p className="font-medium">{n.node_id}</p>
                    {n.reserve && (
                      <>
                        <ReserveBar free={n.reserve.free_bytes} reserve={n.reserve.reserve_bytes} />
                        <p className="text-xs text-muted">{t('settings.freeReserve', { free: formatBytes(n.reserve.free_bytes), reserve: formatBytes(n.reserve.reserve_bytes) })}</p>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            );
          }}
        </ResourceView>
      </Card>
      <Unavailable title={t('settings.retentionTitle')} what={t('settings.retentionWhat')} />
    </div>
  );
}
