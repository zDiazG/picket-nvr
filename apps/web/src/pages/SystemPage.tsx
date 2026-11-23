import { getAbout, getHealthOverview, getServiceHealth } from '../api/client.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { Card, PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { ReserveBar, StatusBadge } from '../components/StatusBadge.tsx';

export function SystemPage() {
  const health = useResource(getServiceHealth);
  const about = useResource(getAbout);
  const overview = useResource(getHealthOverview);

  return (
    <>
      <PageTitle actions={<button type="button" className="btn" onClick={overview.reload}>Refresh</button>}>System</PageTitle>
      <div className="mb-3">
        <Card title="Hub">
          <ResourceView resource={health} title="the hub status" what="show whether the hub is ready.">
            {(h) => (
              <p>
                Status: <StatusBadge value={h.ready ? 'ready' : 'not ready'} />
              </p>
            )}
          </ResourceView>
          <ResourceView resource={about} title="version information" what="show the running version.">
            {(a) => (
              <p className="mt-1 text-muted">
                {a.name} {a.version}
                {a.commit ? ` (${a.commit.slice(0, 7)})` : ''}, {a.license}.{' '}
                <a className="text-accent hover:underline" href={a.source_url} rel="noreferrer">Source</a>
              </p>
            )}
          </ResourceView>
        </Card>
      </div>

      <ResourceView resource={overview} title="the health overview" what="list every node with its state and free space, and the state of each camera.">
        {(o) => (
          <div className="space-y-3">
            <p className="text-xs text-muted">Generated {formatDateTime(o.generated_utc)}.</p>
            <Card title="Nodes and storage">
              <div className="overflow-x-auto">
                <table className="w-full text-left">
                  <caption className="sr-only">Nodes</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr><th className="p-2">Node</th><th className="p-2">Role</th><th className="p-2">State</th><th className="p-2">Last contact</th><th className="p-2">Alerts</th><th className="w-48 p-2">Free space</th></tr>
                  </thead>
                  <tbody>
                    {o.nodes.map((n) => (
                      <tr key={n.node_id} className="border-t border-line">
                        <td className="p-2 font-medium">{n.node_id}</td>
                        <td className="p-2">{n.role}</td>
                        <td className="p-2"><StatusBadge value={n.stale && n.state === 'reachable' ? 'stale' : n.state} /></td>
                        <td className="p-2">{formatDateTime(n.last_contact_utc)}</td>
                        <td className="p-2">{n.open_alerts}</td>
                        <td className="p-2">
                          {n.reserve ? (
                            <div className="space-y-1">
                              <ReserveBar free={n.reserve.free_bytes} reserve={n.reserve.reserve_bytes} />
                              <span className="text-xs text-muted">{formatBytes(n.reserve.free_bytes)} free, reserve {formatBytes(n.reserve.reserve_bytes)}</span>
                            </div>
                          ) : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
            <Card title="Cameras">
              <ul className="grid gap-2 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]" aria-label="Camera health">
                {o.cameras.map((c) => (
                  <li key={c.camera_id} className="flex items-center justify-between gap-2 rounded border border-line px-3 py-2">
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
