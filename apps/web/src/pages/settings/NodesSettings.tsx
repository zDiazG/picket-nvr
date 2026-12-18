import { listNodes } from '../../api/client.ts';
import { ResourceView } from '../../components/ResourceView.tsx';
import { StatusBadge } from '../../components/StatusBadge.tsx';
import { formatDateTime } from '../../lib/format.ts';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';
import { NODE_ROLE, labelFor } from '../../i18n/labels.ts';

export function NodesSettings() {
  const t = useT();
  const nodes = useResource(listNodes);
  return (
    <ResourceView resource={nodes} title={t('settings.nodeList')} what={t('settings.nodesWhat')}>
      {({ nodes: list }) =>
        list.length === 0 ? (
          <p className="text-muted">{t('settings.noNodes')}</p>
        ) : (
          <div className="overflow-x-auto rounded-card border border-line bg-panel">
            <table className="w-full text-left table-stack">
              <caption className="sr-only">{t('settings.section.nodes')}</caption>
              <thead className="text-xs uppercase text-muted">
                <tr>
                  <th className="p-2">{t('settings.nodes.node')}</th>
                  <th className="p-2">{t('settings.nodes.role')}</th>
                  <th className="p-2">{t('settings.nodes.state')}</th>
                  <th className="p-2">{t('settings.nodes.version')}</th>
                  <th className="p-2">{t('settings.nodes.lastContact')}</th>
                </tr>
              </thead>
              <tbody>
                {list.map((n) => (
                  <tr key={n.node_id} className="border-t border-line">
                    <td data-label={t('settings.nodes.node')} className="p-2 font-medium">{n.node_id}</td>
                    <td data-label={t('settings.nodes.role')} className="p-2">{labelFor(t, NODE_ROLE, n.role)}</td>
                    <td data-label={t('settings.nodes.state')} className="p-2"><StatusBadge value={n.enabled ? n.state : 'disabled'} /></td>
                    <td data-label={t('settings.nodes.version')} className="p-2">{n.version ?? '-'}</td>
                    <td data-label={t('settings.nodes.lastContact')} className="p-2">{formatDateTime(n.last_contact_utc)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      }
    </ResourceView>
  );
}
