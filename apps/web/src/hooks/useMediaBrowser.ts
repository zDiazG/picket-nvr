import { useCallback, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { loadNodeClips, type ClipItem, type ClipKind } from '../lib/clips.ts';
import { loadContinuousHours } from '../lib/continuous.ts';
import type { Camera } from '../api/types.ts';
import type { MessageKey } from '../i18n/index.ts';
import { useResource } from '../lib/resource.ts';
import { nowMs, useTimeZone, ymdOf } from '../lib/time.ts';

export const PERIODS = [
  { id: '24h', labelKey: 'media.period.24h', days: 1 },
  { id: '7d', labelKey: 'media.period.7d', days: 7 },
  { id: '30d', labelKey: 'media.period.30d', days: 30 },
] as const;
export type PeriodId = (typeof PERIODS)[number]['id'];
export const KINDS: ReadonlyArray<{ id: 'all' | ClipKind; labelKey: MessageKey }> = [
  { id: 'all', labelKey: 'media.kind.all' },
  { id: 'manual', labelKey: 'recentClips.kind.manual' },
  { id: 'motion', labelKey: 'recentClips.kind.motion' },
  { id: 'continuous', labelKey: 'clip.kind.continuous' },
];

/**
 * Where the 24/7 hours go. `section`: under each day's clips, in a strip that folds. `tab`: a
 * tab of their own. Kept switchable for comparison on real data through
 * `localStorage['picket.dev.continuousLayout']`; `section` is the default.
 */
export type ContinuousLayout = 'section' | 'tab';
const LAYOUT_KEY = 'picket.dev.continuousLayout';
export const SHOW_KEY = 'picket.media.show247';

function readStore(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
export function writeStore(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // A blocked store only loses the preference.
  }
}
export function continuousLayout(): ContinuousLayout {
  return readStore(LAYOUT_KEY) === 'tab' ? 'tab' : 'section';
}
export const readShow247 = () => readStore(SHOW_KEY) !== 'off';
export const PAGE = 24;

export interface Found {
  clips: ClipItem[];
  /** 24/7 hours, newest first; only cameras with the archive grant have them. */
  hours: ClipItem[];
  failed: string[];
}

/** Cameras this account may open media of: the live grant gives the last day, the archive grant all of it. */
export const mediaCameras = (cameras: Camera[]) => cameras.filter((c) => c.actions.includes('view_live') || c.actions.includes('view_archive'));
export const fullAccess = (c: Camera) => c.actions.includes('view_archive');

/** Filters, selection and loaded clips of the media page. The view renders them. */
export function useMediaBrowser(cameras: Camera[]) {
  const [params] = useSearchParams();
  const wanted = params.get('camera');
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(() => (wanted && cameras.some((c) => c.id === wanted) ? new Set([wanted]) : null));
  const [kind, setKind] = useState<'all' | ClipKind>('all');
  const [period, setPeriod] = useState<PeriodId>('7d');
  const [openId, setOpenId] = useState<string | null>(null);
  const [layout] = useState<ContinuousLayout>(continuousLayout);
  const [tab, setTab] = useState<'clips' | 'continuous'>('clips');
  const [show247, setShow247] = useState(readShow247);
  const [shown, setShown] = useState(PAGE);
  const timeZone = useTimeZone();
  const today = useMemo(() => ymdOf(nowMs(), timeZone), [timeZone]);

  const selected = useMemo(() => cameras.filter((c) => !chosen || chosen.has(c.id)), [cameras, chosen]);
  const key = selected.map((c) => c.id).join(',');
  const days = PERIODS.find((p) => p.id === period)?.days ?? 7;

  const load = useCallback(
    async (signal: AbortSignal): Promise<Found> => {
      const ids = key ? key.split(',') : [];
      const to = Date.now() + 60_000;
      const range = { fromMs: Date.now() - days * 86_400_000, toMs: to };
      const archive = new Set(cameras.filter(fullAccess).map((c) => c.id));
      const [results, hourResults] = await Promise.all([
        Promise.allSettled(ids.map((id) => loadNodeClips(id, range, signal))),
        Promise.allSettled(ids.filter((id) => archive.has(id)).map((id) => loadContinuousHours(id, range, timeZone, signal))),
      ]);
      const hours: ClipItem[] = [];
      for (const r of hourResults) if (r.status === 'fulfilled') hours.push(...r.value);
      const clips: ClipItem[] = [];
      const failed: string[] = [];
      results.forEach((r, i) => (r.status === 'fulfilled' ? clips.push(...r.value) : failed.push(ids[i] ?? '')));
      if (ids.length > 0 && failed.length === ids.length) {
        const first = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
        throw first?.reason as unknown;
      }
      return { clips: clips.sort((a, b) => b.startMs - a.startMs), hours: hours.sort((a, b) => b.startMs - a.startMs), failed };
    },
    [key, days, cameras, timeZone],
  );
  const found = useResource(load);
  const names = useMemo(() => new Map(cameras.map((c) => [c.id, c.name])), [cameras]);

  const limited = selected.filter((c) => !fullAccess(c));
  const toggle = (id: string) => {
    const next = new Set(chosen ?? cameras.map((c) => c.id));
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setChosen(next.size === cameras.length ? null : next);
    setShown(PAGE);
  };
  const selectAll = () => {
    setChosen(null);
    setShown(PAGE);
  };
  const selectNone = () => {
    setChosen(new Set());
    setShown(PAGE);
  };
  const changeKind = (k: 'all' | ClipKind) => {
    setKind(k);
    setShown(PAGE);
  };
  const changePeriod = (p: PeriodId) => {
    setPeriod(p);
    setShown(PAGE);
  };
  const changeTab = (id: 'clips' | 'continuous') => {
    setTab(id);
    setShown(PAGE);
  };
  const changeShow247 = (v: boolean) => {
    setShow247(v);
    writeStore(SHOW_KEY, v ? 'on' : 'off');
  };

  return {
    cameras,
    chosen,
    selected,
    limited,
    toggle,
    selectAll,
    selectNone,
    kind,
    changeKind,
    period,
    changePeriod,
    layout,
    tab,
    changeTab,
    show247,
    changeShow247,
    openId,
    setOpenId,
    shown,
    more: () => setShown((n) => n + PAGE),
    timeZone,
    today,
    found,
    names,
  };
}

export type MediaBrowserModel = ReturnType<typeof useMediaBrowser>;
