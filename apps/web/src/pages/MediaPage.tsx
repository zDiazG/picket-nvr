import { useCallback, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { listCameras } from '../api/client.ts';
import type { Camera } from '../api/types.ts';
import { ClipCard } from '../components/ClipCard.tsx';
import { MiniSelect } from '../components/MiniSelect.tsx';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { loadNodeClips, type ClipItem, type ClipKind } from '../lib/clips.ts';
import { loadContinuousHours } from '../lib/continuous.ts';
import { tp, useT, type MessageKey } from '../i18n/index.ts';
import { useResource } from '../lib/resource.ts';
import { addDays, nowMs, useTimeZone, ymdOf } from '../lib/time.ts';

const PERIODS = [
  { id: '24h', labelKey: 'media.period.24h', days: 1 },
  { id: '7d', labelKey: 'media.period.7d', days: 7 },
  { id: '30d', labelKey: 'media.period.30d', days: 30 },
] as const;
type PeriodId = (typeof PERIODS)[number]['id'];
const KINDS: ReadonlyArray<{ id: 'all' | ClipKind; labelKey: MessageKey }> = [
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
const SHOW_KEY = 'picket.media.show247';

function readStore(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
function writeStore(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // A blocked store only loses the preference.
  }
}
export function continuousLayout(): ContinuousLayout {
  return readStore(LAYOUT_KEY) === 'tab' ? 'tab' : 'section';
}
const PAGE = 24;

interface Found {
  clips: ClipItem[];
  /** 24/7 hours, newest first; only cameras with the archive grant have them. */
  hours: ClipItem[];
  failed: string[];
}

/** Cameras this account may open media of: the live grant gives the last day, the archive grant all of it. */
const mediaCameras = (cameras: Camera[]) => cameras.filter((c) => c.actions.includes('view_live') || c.actions.includes('view_archive'));
const fullAccess = (c: Camera) => c.actions.includes('view_archive');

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
      <PageTitle>{t('nav.media')}</PageTitle>
      <ResourceView resource={cameras} title={t('media.resourceTitle')} what={t('media.what')}>
        {(list) => <Browser cameras={mediaCameras(list)} />}
      </ResourceView>
    </>
  );
}

function Browser({ cameras }: { cameras: Camera[] }) {
  const [params] = useSearchParams();
  const wanted = params.get('camera');
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(() => (wanted && cameras.some((c) => c.id === wanted) ? new Set([wanted]) : null));
  const [kind, setKind] = useState<'all' | ClipKind>('all');
  const [period, setPeriod] = useState<PeriodId>('7d');
  const [openId, setOpenId] = useState<string | null>(null);
  const [layout] = useState<ContinuousLayout>(continuousLayout);
  const [tab, setTab] = useState<'clips' | 'continuous'>('clips');
  const [show247, setShow247] = useState(() => readStore(SHOW_KEY) !== 'off');
  const t = useT();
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

  if (cameras.length === 0) return <p className="text-muted">{t('media.noCameras')}</p>;

  const limited = selected.filter((c) => !fullAccess(c));
  const toggle = (id: string) => {
    const next = new Set(chosen ?? cameras.map((c) => c.id));
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setChosen(next.size === cameras.length ? null : next);
    setShown(PAGE);
  };

  return (
    <div className="space-y-3">
      {layout === 'tab' && (
        <div role="tablist" aria-label={t('nav.media')} className="flex gap-1 border-b border-line">
          {(['clips', 'continuous'] as const).map((id) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              className={`-mb-px border-b-2 px-3 py-1.5 text-sm ${tab === id ? 'border-accent font-medium' : 'border-transparent text-muted hover:text-inherit'}`}
              onClick={() => { setTab(id); setShown(PAGE); }}
            >
              {id === 'clips' ? t('media.tabClips') : t('media.tab247')}
            </button>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t('media.filters')}>
        <details className="relative">
          <summary className="btn !min-h-7 cursor-pointer list-none !px-2 text-sm" aria-label={t('media.camerasFilter')}>
            {chosen === null ? t('camera.allCameras') : selected.length === 1 && selected[0] ? selected[0].name : tp('media.cameras', selected.length)}
          </summary>
          <div className="reveal absolute left-0 top-full z-20 mt-1 w-56 rounded-lg border border-line bg-panel p-2 shadow-lg">
            <div className="mb-1 flex gap-1">
              <button type="button" className="btn !min-h-6 !px-2 text-xs" onClick={() => { setChosen(null); setShown(PAGE); }}>{t('media.selectAll')}</button>
              <button type="button" className="btn !min-h-6 !px-2 text-xs" onClick={() => { setChosen(new Set()); setShown(PAGE); }}>{t('media.selectNone')}</button>
            </div>
            <ul className="max-h-60 space-y-0.5 overflow-y-auto">
              {cameras.map((c) => (
                <li key={c.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-sm hover:bg-panel2">
                    <input type="checkbox" checked={!chosen || chosen.has(c.id)} onChange={() => toggle(c.id)} aria-label={c.name} />
                    <span className="min-w-0 flex-1 truncate">{c.name}</span>
                    {!fullAccess(c) && <span className="text-[10px] text-muted" title={t('media.limitedTitle')}>{t('media.h24')}</span>}
                  </label>
                </li>
              ))}
            </ul>
          </div>
        </details>
        <MiniSelect aria-label={t('media.typeAria')} value={kind} onChange={(e) => { setKind(e.target.value as 'all' | ClipKind); setShown(PAGE); }}>
          {KINDS.filter((k) => layout === 'section' || k.id !== 'continuous').map((k) => <option key={k.id} value={k.id}>{t(k.labelKey)}</option>)}
        </MiniSelect>
        {layout === 'section' && (
          <label className="flex cursor-pointer items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              checked={show247}
              onChange={(e) => { setShow247(e.target.checked); writeStore(SHOW_KEY, e.target.checked ? 'on' : 'off'); }}
            />
            {t('media.show247')}
          </label>
        )}
        <MiniSelect aria-label={t('media.periodAria')} value={period} onChange={(e) => { setPeriod(e.target.value as PeriodId); setShown(PAGE); }}>
          {PERIODS.map((p) => <option key={p.id} value={p.id}>{t(p.labelKey)}</option>)}
        </MiniSelect>
      </div>
      {limited.length > 0 && (
        <p className="text-xs text-muted">
          {t('media.limited', { names: limited.map((c) => c.name).join(', '), scope: limited.length === 1 ? t('media.scopeOne') : t('media.scopeMany') })}
        </p>
      )}

      {selected.length === 0 ? (
        <p className="text-muted">{t('media.pickOne')}</p>
      ) : found.status === 'loading' ? (
        <p className="text-muted">{t('common.loading')}</p>
      ) : found.status === 'ready' ? (
        <Results found={found.data} kind={kind} layout={layout} tab={tab} show247={show247} names={names} timeZone={timeZone} today={today} openId={openId} onOpen={setOpenId} shown={shown} onMore={() => setShown((n) => n + PAGE)} />
      ) : found.status === 'error' ? (
        <p role="alert" className="text-danger">{found.message}</p>
      ) : (
        <p className="text-muted">{t('media.forbidden')}</p>
      )}
    </div>
  );
}

function groupByDay(items: ClipItem[], timeZone: string, today: string): { day: string; first: number; items: ClipItem[] }[] {
  const groups: { day: string; first: number; items: ClipItem[] }[] = [];
  for (const item of items) {
    const day = dayName(item.startMs, timeZone, today);
    const last = groups[groups.length - 1];
    if (last && last.day === day) last.items.push(item);
    else groups.push({ day, first: item.startMs, items: [item] });
  }
  return groups;
}

function dayName(ms: number, timeZone: string, today: string): string {
  const day = ymdOf(ms, timeZone);
  if (day === today) return 'today';
  if (day === addDays(today, -1)) return 'yesterday';
  return day;
}

function Results({ found, kind, layout, tab, show247, names, timeZone, today, openId, onOpen, shown, onMore }: {
  found: Found; kind: 'all' | ClipKind; layout: ContinuousLayout; tab: 'clips' | 'continuous'; show247: boolean; names: Map<string, string>; timeZone: string; today: string;
  openId: string | null; onOpen: (id: string | null) => void; shown: number; onMore: () => void;
}) {
  const t = useT();
  // Day groups carry 'today' and 'yesterday' as tokens; other days are dates and show as they are.
  const dayLabel = (day: string) => (day === 'today' ? t('camera.today') : day === 'yesterday' ? t('media.yesterday') : day);
  const card = (c: ClipItem) => (
    <ClipCard clip={c} cameraName={names.get(c.cameraId) ?? c.cameraId} timeZone={timeZone} active={openId === c.id} onToggle={() => onOpen(openId === c.id ? null : c.id)} />
  );
  if (layout === 'tab' && tab === 'continuous') {
    const days = groupByDay(found.hours, timeZone, today);
    return found.hours.length === 0 ? (
      <p className="text-muted">{t('media.no247')}</p>
    ) : (
      <>
        {days.map((g) => (
          <section key={g.day} aria-label={g.day} className="space-y-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{dayLabel(g.day)}</h2>
            <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]">
              {g.items.map((c) => <li key={c.id} className="reveal">{card(c)}</li>)}
            </ul>
          </section>
        ))}
      </>
    );
  }
  const onlyContinuous = layout === 'section' && kind === 'continuous';
  const withHours = layout === 'section' && (kind === 'all' || kind === 'continuous') && (show247 || onlyContinuous);
  const all = onlyContinuous ? [] : found.clips.filter((c) => kind === 'all' || c.kind === kind);
  const visible = all.slice(0, shown);
  const groups = groupByDay(visible, timeZone, today);
  const hourDays = withHours ? groupByDay(found.hours, timeZone, today) : [];
  for (const h of hourDays) if (!groups.some((g) => g.day === h.day)) groups.push({ day: h.day, first: h.first, items: [] });
  groups.sort((a, b) => (b.first ?? 0) - (a.first ?? 0));
  const hoursOf = (day: string) => hourDays.find((h) => h.day === day)?.items ?? [];
  return (
    <>
      {found.failed.length > 0 && (
        <p role="alert" className="text-sm text-danger">{t('media.failedRead', { cameras: found.failed.map((id) => names.get(id) ?? id).join(', ') })}</p>
      )}
      {all.length === 0 && hourDays.length === 0 ? (
        <p className="text-muted">{t('media.noClips')} <Link to="/recordings" className="text-accent hover:underline">{t('media.openCamera')}</Link>{t('media.toRecord')}</p>
      ) : (
        groups.map((g) => (
          <section key={g.day} aria-label={dayLabel(g.day)} className="space-y-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{dayLabel(g.day)}</h2>
            <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]">
              {g.items.map((c) => <li key={c.id} className="reveal">{card(c)}</li>)}
            </ul>
            {hoursOf(g.day).length > 0 && (
              <details open={onlyContinuous} className="rounded-lg border border-line bg-panel2/40 px-2 py-1">
                <summary className="cursor-pointer py-1 text-sm font-medium">
                  <span className="mr-1.5 inline-block h-2 w-2 rounded-full bg-teal-500 align-middle" aria-hidden="true" />
                  {t('media.section247')} · {hoursOf(g.day).length} h
                </summary>
                <ul className="flex snap-x gap-3 overflow-x-auto pb-2 pt-1" aria-label={`${t('media.section247')} ${dayLabel(g.day)}`}>
                  {hoursOf(g.day).map((c) => <li key={c.id} className="w-64 shrink-0 snap-start">{card(c)}</li>)}
                </ul>
              </details>
            )}
          </section>
        ))
      )}
      {all.length > shown && (
        <button type="button" className="btn" onClick={onMore}>{t('media.showMore', { count: all.length - shown })}</button>
      )}
    </>
  );
}
