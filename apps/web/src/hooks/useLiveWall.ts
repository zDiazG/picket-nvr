import { useEffect, useState } from 'react';
import { HubError, listCameras } from '../api/client.ts';
import type { Camera } from '../api/types.ts';
import { describeHubError } from '../lib/errors.ts';
import { t } from '../i18n/index.ts';

/** Cameras on the live wall, the load state, and the one open movement panel. */
export function useLiveWall() {
  const [cameras, setCameras] = useState<Camera[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The camera whose movement panel is open. One at a time: the panel binds keys to the window. */
  const [moving, setMoving] = useState<string | null>(null);

  useEffect(() => {
    const ctl = new AbortController();
    listCameras(ctl.signal)
      .then((c) => setCameras(c.filter((x) => x.actions.includes('view_live') || x.actions.includes('view_archive'))))
      .catch((e: unknown) => {
        if (!ctl.signal.aborted) setError(e instanceof HubError ? describeHubError(e) : t('live.loadError'));
      });
    return () => ctl.abort();
  }, []);

  const toggleMove = (id: string) => setMoving((m) => (m === id ? null : id));
  return { cameras, error, moving, toggleMove };
}

export type LiveWall = ReturnType<typeof useLiveWall>;
