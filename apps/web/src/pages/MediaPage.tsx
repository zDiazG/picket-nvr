import { listCameras } from '../api/client.ts';
import { ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { useMediaBrowser, mediaCameras } from '../hooks/useMediaBrowser.ts';
import { MediaBrowserView } from '../views/MediaBrowserView.tsx';
import { useT } from '../i18n/index.ts';
import { useResource } from '../lib/resource.ts';
import type { Camera } from '../api/types.ts';

export { continuousLayout, type ContinuousLayout } from '../hooks/useMediaBrowser.ts';

/**
 * Every clip file of the cameras you may see, newest first, grouped by day. Filters pick the
 * cameras, the kind and how far back to look. The archive grant of a camera shows all of its
 * clips and the live grant only the last 24 hours; the hub enforces both, the page just says so.
 */
export function MediaPage() {
  const t = useT();
  const cameras = useResource(listCameras);
  return (
    <>
      <PageHeader>{t('nav.media')}</PageHeader>
      <ResourceView resource={cameras} title={t('media.resourceTitle')} what={t('media.what')}>
        {(list) => <MediaBrowser cameras={mediaCameras(list)} />}
      </ResourceView>
    </>
  );
}

function MediaBrowser({ cameras }: { cameras: Camera[] }) {
  return <MediaBrowserView {...useMediaBrowser(cameras)} />;
}
