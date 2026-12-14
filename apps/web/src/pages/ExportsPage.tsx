import { exportDownloadUrl, listCameras, listExports } from '../api/client.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { useT } from '../i18n/index.ts';
import { EXPORT_FAILURE, EXPORT_STATE, labelFor } from '../i18n/labels.ts';

export function ExportsPage() {
  const t = useT();
  const exports = useResource(listExports);
  const cameras = useResource(listCameras);
  const names = new Map(cameras.status === 'ready' ? cameras.data.map((c) => [c.id, c.name]) : []);
  return (
    <>
      <PageHeader>{t('nav.exports')}</PageHeader>
      <ResourceView resource={exports} title={t('exports.resourceTitle')} what={t('exports.what')}>
        {({ jobs, quota }) => (
          <div className="stack-3">
            <p className="text-muted">
              {t('exports.quota', { used: formatBytes(quota.used_bytes), max: formatBytes(quota.max_bytes) })}
            </p>
            {jobs.length === 0 ? (
              <p className="text-muted">{t('exports.none')}</p>
            ) : (
              <div className="overflow-x-auto rounded-card border border-line bg-panel">
                <table className="w-full text-left table-stack">
                  <caption className="sr-only">{t('exports.jobsCaption')}</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr>
                      <th className="p-2">{t('camera.login.camera')}</th>
                      <th className="p-2">{t('exports.col.range')}</th>
                      <th className="p-2">{t('exports.col.state')}</th>
                      <th className="p-2">{t('exports.col.size')}</th>
                      <th className="p-2"><span className="sr-only">{t('common.download')}</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {jobs.map((j) => (
                      <tr key={j.id} className="border-t border-line">
                        <td data-label={t('camera.login.camera')} className="p-2">{names.get(j.camera_id) ?? j.camera_id}</td>
                        <td data-label={t('exports.col.range')} className="p-2">{t('exports.range', { from: formatDateTime(j.from_utc), to: formatDateTime(j.to_utc) })}</td>
                        <td data-label={t('exports.col.state')} className="p-2">
                          {t(EXPORT_STATE[j.state])}
                          {j.failure_code ? ` (${labelFor(t, EXPORT_FAILURE, j.failure_code)})` : ''}
                        </td>
                        <td data-label={t('exports.col.size')} className="p-2">{j.byte_length ? formatBytes(j.byte_length) : '-'}</td>
                        <td className="p-2">
                          {j.state === 'ready' && (
                            <a className="text-accent hover:underline" href={exportDownloadUrl(j.id)} download>{t('common.download')}</a>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="text-xs text-muted">{t('exports.later')}</p>
          </div>
        )}
      </ResourceView>
    </>
  );
}
