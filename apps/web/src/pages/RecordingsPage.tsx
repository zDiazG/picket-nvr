import { Link } from 'react-router-dom';
import { listCameras } from '../api/client.ts';
import { useResource } from '../lib/resource.ts';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { CaptureBadge } from './LivePage.tsx';

/** Entry to the per-camera recordings view (the camera page). */
export function RecordingsPage() {
  const cameras = useResource(listCameras);
  return (
    <>
      <PageTitle>Recordings</PageTitle>
      <p className="mb-3 text-muted">Pick a camera to see its recording coverage and play back any time.</p>
      <ResourceView resource={cameras} title="recordings" what="list the cameras you may review.">
        {(list) => {
          const playable = list.filter((c) => c.actions.includes('view_archive'));
          if (playable.length === 0) return <p className="text-muted">No camera has recordings shared with you yet.</p>;
          return (
            <ul className="grid gap-2 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]" aria-label="Cameras with recordings">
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
