import { Link } from 'react-router-dom';
import { listCameras } from '../api/client.ts';
import { useResource } from '../lib/resource.ts';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { CaptureBadge } from './LivePage.tsx';
import { useT } from '../i18n/index.ts';

/** Entry to the per-camera recordings view (the camera page). */
export function RecordingsPage() {
  const t = useT();
  const cameras = useResource(listCameras);
  return (
    <>
      <PageTitle>{t('recordings.title')}</PageTitle>
      <p className="mb-3 text-muted">{t('recordings.intro')}</p>
      <ResourceView resource={cameras} title={t('recordings.title')} what={t('recordings.unavailableWhat')}>
        {(list) => {
          const playable = list.filter((c) => c.actions.includes('view_archive'));
          if (playable.length === 0) return <p className="text-muted">{t('recordings.empty')}</p>;
          return (
            <ul className="grid gap-2 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]" aria-label={t('recordings.listLabel')}>
              {playable.map((c) => (
                <li key={c.id}>
                  <Link
                    to={`/camera/${encodeURIComponent(c.id)}`}
                    className="flex items-center justify-between gap-2 rounded-lg border border-line bg-panel px-3 py-3 hover:border-accent"
                  >
                    <span className="truncate font-medium">{c.name}</span>
                    <CaptureBadge camera={c} />
                  </Link>
                </li>
              ))}
            </ul>
          );
        }}
      </ResourceView>
    </>
  );
}
