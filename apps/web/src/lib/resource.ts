import { useCallback, useEffect, useState } from 'react';
import { HubError } from '../api/client.ts';
import { t } from '../i18n/index.ts';
import { describeHubError } from './errors.ts';

export type Resource<T> =
  | { status: 'loading' }
  | { status: 'ready'; data: T }
  /** The hub answered 501: the feature is planned but not built. */
  | { status: 'unavailable' }
  | { status: 'forbidden' }
  | { status: 'error'; message: string };

export function toResource<T>(err: unknown): Resource<T> {
  if (err instanceof HubError) {
    if (err.status === 501) return { status: 'unavailable' };
    if (err.status === 403) return { status: 'forbidden' };
    return { status: 'error', message: describeHubError(err) };
  }
  return { status: 'error', message: t('resource.unreachable') };
}

interface Settled<T> {
  load: unknown;
  tick: number;
  value: Resource<T>;
}

/**
 * Loads one hub resource. Pass a `load` that is stable between renders (module function
 * or useCallback); a new function starts a new request. `reload` repeats the request
 * and keeps the previous data visible meanwhile.
 */
export function useResource<T>(load: (signal: AbortSignal) => Promise<T>): Resource<T> & { reload: () => void } {
  const [tick, setTick] = useState(0);
  const [settled, setSettled] = useState<Settled<T> | null>(null);

  useEffect(() => {
    const ctl = new AbortController();
    load(ctl.signal)
      .then((data) => {
        if (!ctl.signal.aborted) setSettled({ load, tick, value: { status: 'ready', data } });
      })
      .catch((e: unknown) => {
        if (!ctl.signal.aborted) setSettled({ load, tick, value: toResource<T>(e) });
      });
    return () => ctl.abort();
  }, [load, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  // A reload keeps showing the last data until the new answer arrives, so open panels
  // and their messages stay in place.
  const current: Resource<T> =
    settled && settled.load === load && (settled.tick === tick || settled.value.status === 'ready')
      ? settled.value
      : { status: 'loading' };
  return { ...current, reload };
}

/**
 * The last ready answer, kept while a newer request loads. A page that refreshes a list when its
 * range moves keeps showing the previous list (its markers, its rows) instead of blanking it.
 */
export function useRetained<T>(res: Resource<T>): Resource<T> {
  // State, not a ref: React may discard a render, and a ref written during render breaks that rule.
  // Storing the last ready answer while rendering is the documented pattern for this.
  // Compared by data: a caller may hand over a new wrapper object on every render with the same data.
  const [last, setLast] = useState<Extract<Resource<T>, { status: 'ready' }> | null>(null);
  if (res.status === 'ready' && (last === null || last.data !== res.data)) setLast(res);
  return res.status === 'loading' && last ? last : res;
}

