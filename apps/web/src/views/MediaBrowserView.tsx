import { Link } from 'react-router-dom';
import { ClipCard } from '../components/ClipCard.tsx';
import { MiniSelect } from '../components/MiniSelect.tsx';
import { addDays, ymdOf } from '../lib/time.ts';
import { tp, useT } from '../i18n/index.ts';
import { KINDS, PERIODS, fullAccess, type ContinuousLayout, type Found, type MediaBrowserModel } from '../hooks/useMediaBrowser.ts';
import type { ClipItem, ClipKind } from '../lib/clips.ts';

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

/** Filter bar, limits note and the result area of the media page. */
export function MediaBrowserView(m: MediaBrowserModel) {
  const t = useT();
  const { cameras, chosen, selected, limited, toggle, selectAll, selectNone, kind, changeKind, period, changePeriod, layout, tab, changeTab, show247, changeShow247, openId, setOpenId, shown, more, timeZone, today, found, names } = m;
  if (cameras.length === 0) return <p className="text-muted">{t('media.noCameras')}</p>;

  return (
    <div className="stack-3">
      {layout === 'tab' && (
        <div role="tablist" aria-label={t('nav.media')} className="flex gap-1 border-b border-line">
          {(['clips', 'continuous'] as const).map((id) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              className={`-mb-px border-b-2 px-3 py-1.5 text-sm ${tab === id ? 'border-accent font-medium' : 'border-transparent text-muted hover:text-inherit'}`}
              onClick={() => changeTab(id)}
            >
              {id === 'clips' ? t('media.tabClips') : t('media.tab247')}
            </button>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t('media.filters')}>
        <details className="relative">
          <summary className="btn btn-sm cursor-pointer list-none !px-2 text-sm" aria-label={t('media.camerasFilter')}>
            {chosen === null ? t('camera.allCameras') : selected.length === 1 && selected[0] ? selected[0].name : tp('media.cameras', selected.length)}
          </summary>
          <div className="reveal absolute left-0 top-full z-20 mt-1 w-56 rounded-card border border-line bg-panel p-2 shadow-pop">
            <div className="mb-1 flex gap-1">
              <button type="button" className="btn btn-xs !px-2 text-xs" onClick={selectAll}>{t('media.selectAll')}</button>
              <button type="button" className="btn btn-xs !px-2 text-xs" onClick={selectNone}>{t('media.selectNone')}</button>
            </div>
            <ul className="max-h-60 stack-half overflow-y-auto">
              {cameras.map((c) => (
                <li key={c.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded-control px-1 py-1 text-sm hover:bg-panel2">
                    <input type="checkbox" checked={!chosen || chosen.has(c.id)} onChange={() => toggle(c.id)} aria-label={c.name} />
                    <span className="min-w-0 flex-1 truncate">{c.name}</span>
                    {!fullAccess(c) && <span className="text-1 text-muted" title={t('media.limitedTitle')}>{t('media.h24')}</span>}
                  </label>
                </li>
              ))}
            </ul>
          </div>
        </details>
        <MiniSelect aria-label={t('media.typeAria')} value={kind} onChange={(e) => changeKind(e.target.value as 'all' | ClipKind)}>
          {KINDS.filter((k) => layout === 'section' || k.id !== 'continuous').map((k) => <option key={k.id} value={k.id}>{t(k.labelKey)}</option>)}
        </MiniSelect>
        {layout === 'section' && (
          <label className="flex cursor-pointer items-center gap-1.5 text-sm">
            <input type="checkbox" checked={show247} onChange={(e) => changeShow247(e.target.checked)} />
            {t('media.show247')}
          </label>
        )}
        <MiniSelect aria-label={t('media.periodAria')} value={period} onChange={(e) => changePeriod(e.target.value as (typeof PERIODS)[number]['id'])}>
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
        <Results found={found.data} kind={kind} layout={layout} tab={tab} show247={show247} names={names} timeZone={timeZone} today={today} openId={openId} onOpen={setOpenId} shown={shown} onMore={more} />
      ) : found.status === 'error' ? (
        <p role="alert" className="text-danger">{found.message}</p>
      ) : (
        <p className="text-muted">{t('media.forbidden')}</p>
      )}
    </div>
  );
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
          <section key={g.day} aria-label={g.day} className="stack-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{dayLabel(g.day)}</h2>
            <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--card-min)),1fr))]">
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
        <p className="text-muted">{t('media.noClips')} <Link to="/" className="text-accent hover:underline">{t('media.openCamera')}</Link>{t('media.toRecord')}</p>
      ) : (
        groups.map((g) => (
          <section key={g.day} aria-label={dayLabel(g.day)} className="stack-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{dayLabel(g.day)}</h2>
            <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--card-min)),1fr))]">
              {g.items.map((c) => <li key={c.id} className="reveal">{card(c)}</li>)}
            </ul>
            {hoursOf(g.day).length > 0 && (
              <details open={onlyContinuous} className="rounded-card border border-line bg-panel2/40 px-2 py-1">
                <summary className="cursor-pointer py-1 text-sm font-medium">
                  <span className="mr-1.5 inline-block h-2 w-2 rounded-full bg-cont align-middle" aria-hidden="true" />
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
