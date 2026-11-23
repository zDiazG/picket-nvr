import { exportDownloadUrl, listCameras, listExports } from '../api/client.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';

export function ExportsPage() {
  const exports = useResource(listExports);
  const cameras = useResource(listCameras);
  const names = new Map(cameras.status === 'ready' ? cameras.data.map((c) => [c.id, c.name]) : []);
  return (
    <>
      <PageTitle>Exports</PageTitle>
      <ResourceView resource={exports} title="exports" what="list your export jobs, their state and the quota in use, with a download link for finished ones.">
        {({ jobs, quota }) => (
          <div className="space-y-3">
            <p className="text-muted">
              Quota in use: {formatBytes(quota.used_bytes)} of {formatBytes(quota.max_bytes)}.
            </p>
            {jobs.length === 0 ? (
              <p className="text-muted">No exports yet.</p>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-line bg-panel">
                <table className="w-full text-left">
                  <caption className="sr-only">Export jobs</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr>
                      <th className="p-2">Camera</th>
                      <th className="p-2">Range</th>
                      <th className="p-2">State</th>
                      <th className="p-2">Size</th>
                      <th className="p-2"><span className="sr-only">Download</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.map((j) => (
                      <tr key={j.id} className="border-t border-line">
                        <td className="p-2">{names.get(j.camera_id) ?? j.camera_id}</td>
                        <td className="p-2">{formatDateTime(j.from_utc)} to {formatDateTime(j.to_utc)}</td>
                        <td className="p-2">{j.state}{j.failure_code ? ` (${j.failure_code})` : ''}</td>
                        <td className="p-2">{j.byte_length ? formatBytes(j.byte_length) : '-'}</td>
                        <td className="p-2">
                          {j.state === 'ready' && (
                            <a className="text-accent hover:underline" href={exportDownloadUrl(j.id)} download>Download</a>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="text-xs text-muted">New exports start from a camera's recordings in a later change.</p>
          </div>
        )}
      </ResourceView>
    </>
  );
}
