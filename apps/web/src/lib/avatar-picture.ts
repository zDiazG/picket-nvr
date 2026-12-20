import { useEffect, useState, useSyncExternalStore } from 'react';
import { getMyAvatar } from '../api/client.ts';

/**
 * The signed-in user's uploaded picture, kept as an object URL. The upload flow calls markAvatarChanged,
 * which makes every avatar on the page fetch the new picture once; a picture is never fetched twice for one version.
 */

let version = 0;
const listeners = new Set<() => void>();

export function markAvatarChanged(): void {
  version += 1;
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The URL of the uploaded picture, or null while it loads, when there is none, or when `enabled` is false. */
export function useOwnPicture(enabled: boolean): string | null {
  const v = useSyncExternalStore(subscribe, () => version);
  const [loaded, setLoaded] = useState<{ v: number; url: string | null } | null>(null);

  useEffect(() => {
    if (!enabled) return;
    const ctl = new AbortController();
    let made: string | null = null;
    getMyAvatar(ctl.signal)
      .then((blob) => {
        if (ctl.signal.aborted) return;
        made = blob ? URL.createObjectURL(blob) : null;
        setLoaded({ v, url: made });
      })
      .catch(() => {
        // The picture is a hint; the avatar falls back to the default design.
        if (!ctl.signal.aborted) setLoaded({ v, url: null });
      });
    return () => {
      ctl.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [enabled, v]);

  return enabled && loaded && loaded.v === v ? loaded.url : null;
}
