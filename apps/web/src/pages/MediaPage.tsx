import { useCallback, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { listCameras } from '../api/client.ts';
import type { Camera } from '../api/types.ts';
import { ClipCard } from '../components/ClipCard.tsx';
import { MiniSelect } from '../components/MiniSelect.tsx';
import { PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { loadNodeClips, type ClipItem, type ClipKind } from '../lib/clips.ts';
import { useResource } from '../lib/resource.ts';
import { addDays, browserTimeZone, nowMs, ymdOf } from '../lib/time.ts';

const PERIODS = [
  { id: '24h', label: 'Last 24 hours', days: 1 },
  { id: '7d', label: 'Last 7 days', days: 7 },
  { id: '30d', label: 'Last 30 days', days: 30 },
] as const;
type PeriodId = (typeof PERIODS)[number]['id'];
const KINDS: ReadonlyArray<{ id: 'all' | ClipKind; label: string }> = [
  { id: 'all', label: 'All types' },
  { id: 'manual', label: 'Manual' },
  { id: 'motion', label: 'Motion' },
];
const PAGE = 24;

interface Found {
  clips: ClipItem[];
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
  const cameras = useResource(listCameras);
  return (
    <>
      <PageTitle>Media</PageTitle>
      <ResourceView resource={cameras} title="media" what="list the clips of your cameras.">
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
  const [shown, setShown] = useState(PAGE);
  const timeZone = useMemo(() => browserTimeZone(), []);
  const [today] = useState(() => ymdOf(nowMs(), timeZone));

  const selected = useMemo(() => cameras.filter((c) => !chosen || chosen.has(c.id)), [cameras, chosen]);
  const key = selected.map((c) => c.id).join(',');
  const days = PERIODS.find((p) => p.id === period)?.days ?? 7;

  const load = useCallback(
    async (signal: AbortSignal): Promise<Found> => {
      const ids = key ? key.split(',') : [];
      const to = Date.now() + 60_000;
      const range = { fromMs: Date.now() - days * 86_400_000, toMs: to };
      const results = await Promise.allSettled(ids.map((id) => loadNodeClips(id, range, signal)));
      const clips: ClipItem[] = [];
      const failed: string[] = [];
      results.forEach((r, i) => (r.status === 'fulfilled' ? clips.push(...r.value) : failed.push(ids[i] ?? '')));
      if (ids.length > 0 && failed.length === ids.length) {
        const first = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
        throw first?.reason as unknown;
      }
      return { clips: clips.sort((a, b) => b.startMs - a.startMs), failed };
    },
    [key, days],
  );
  const found = useResource(load);
  const names = useMemo(() => new Map(cameras.map((c) => [c.id, c.name])), [cameras]);

  if (cameras.length === 0) return <p className="text-muted">No camera has media shared with you yet.</p>;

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
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filters">
        <details className="relative">
          <summary className="btn !min-h-7 cursor-pointer list-none !px-2 text-sm" aria-label="Cameras filter">
            {chosen === null ? 'All cameras' : selected.length === 1 ? (selected[0]?.name ?? '1 camera') : `${selected.length} cameras`}
          </summary>
          <div className="reveal absolute left-0 top-full z-20 mt-1 w-56 rounded-lg border border-line bg-panel p-2 shadow-lg">
            <div className="mb-1 flex gap-1">
              <button type="button" className="btn !min-h-6 !px-2 text-xs" onClick={() => { setChosen(null); setShown(PAGE); }}>All</button>
              <button type="button" className="btn !min-h-6 !px-2 text-xs" onClick={() => { setChosen(new Set()); setShown(PAGE); }}>None</button>
            </div>
            <ul className="max-h-60 space-y-0.5 overflow-y-auto">
              {cameras.map((c) => (
                <li key={c.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-sm hover:bg-panel2">
                    <input type="checkbox" checked={!chosen || chosen.has(c.id)} onChange={() => toggle(c.id)} aria-label={c.name} />
                    <span className="min-w-0 flex-1 truncate">{c.name}</span>
                    {!fullAccess(c) && <span className="text-[10px] text-muted" title="Your account sees the last 24 hours of this camera">24 h</span>}
                  </label>
                </li>
              ))}
            </ul>
          </div>
        </details>
        <MiniSelect aria-label="Type" value={kind} onChange={(e) => { setKind(e.target.value as 'all' | ClipKind); setShown(PAGE); }}>
          {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
        </MiniSelect>
        <MiniSelect aria-label="Period" value={period} onChange={(e) => { setPeriod(e.target.value as PeriodId); setShown(PAGE); }}>
          {PERIODS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
        </MiniSelect>
      </div>
      {limited.length > 0 && (
        <p className="text-xs text-muted">
          {limited.map((c) => c.name).join(', ')}: your account sees the last 24 hours of {limited.length === 1 ? 'this camera' : 'these cameras'}.
        </p>
      )}

      {selected.length === 0 ? (
        <p className="text-muted">Pick at least one camera.</p>
      ) : found.status === 'loading' ? (
        <p className="text-muted">Loading</p>
      ) : found.status === 'ready' ? (
        <Results found={found.data} kind={kind} names={names} timeZone={timeZone} today={today} openId={openId} onOpen={setOpenId} shown={shown} onMore={() => setShown((n) => n + PAGE)} />
      ) : found.status === 'error' ? (
        <p role="alert" className="text-danger">{found.message}</p>
      ) : (
        <p className="text-muted">Your account may not open the media of these cameras.</p>
      )}
    </div>
  );
}

function dayName(ms: number, timeZone: string, today: string): string {
  const day = ymdOf(ms, timeZone);
  if (day === today) return 'Today';
  if (day === addDays(today, -1)) return 'Yesterday';
  return day;
}

function Results({ found, kind, names, timeZone, today, openId, onOpen, shown, onMore }: {
  found: Found; kind: 'all' | ClipKind; names: Map<string, string>; timeZone: string; today: string;
  openId: string | null; onOpen: (id: string | null) => void; shown: number; onMore: () => void;
}) {
  const all = found.clips.filter((c) => kind === 'all' || c.kind === kind);
  const visible = all.slice(0, shown);
  const groups: { day: string; items: ClipItem[] }[] = [];
  for (const clip of visible) {
    const day = dayName(clip.startMs, timeZone, today);
    const last = groups[groups.length - 1];
    if (last && last.day === day) last.items.push(clip);
    else groups.push({ day, items: [clip] });
  }
  return (
    <>
      {found.failed.length > 0 && (
        <p role="alert" className="text-sm text-danger">Could not read the clips of {found.failed.map((id) => names.get(id) ?? id).join(', ')}.</p>
      )}
      {all.length === 0 ? (
        <p className="text-muted">No clips in this period. Manual recordings and detections appear here as they are saved. <Link to="/recordings" className="text-accent hover:underline">Open a camera</Link> to record one.</p>
      ) : (
        groups.map((g) => (
          <section key={g.day} aria-label={g.day} className="space-y-2">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">{g.day}</h2>
            <ul className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,16rem),1fr))]">
              {g.items.map((c) => (
                <li key={c.id} className="reveal">
                  <ClipCard clip={c} cameraName={names.get(c.cameraId) ?? c.cameraId} timeZone={timeZone} active={openId === c.id} onToggle={() => onOpen(openId === c.id ? null : c.id)} />
                </li>
              ))}
            </ul>
          </section>
        ))
      )}
      {all.length > shown && (
        <button type="button" className="btn" onClick={onMore}>Show more ({all.length - shown})</button>
      )}
    </>
  );
}
