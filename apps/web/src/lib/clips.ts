import { useCallback, useEffect } from 'react';
import { HubError, exportDownloadUrl, listCameraClips, listEvents, listExports, mediaUrl } from '../api/client.ts';
import type { ExportJob, HubEvent, NodeClip } from '../api/types.ts';
import { formatDuration, zonedParts } from './time.ts';
import { locale, t, tp } from '../i18n/index.ts';
import { DETECT_CLASS, EXPORT_STATE, labelFor } from '../i18n/labels.ts';
import { formatUtc, parseUtc } from './time.ts';
import { useResource, type Resource } from './resource.ts';

/**
 * What the timeline markers and the clip list show, put together from the contract's events and
 * exports operations and from the clip files of the storage node. A hub that does not serve one
 * answers 501; callers treat that as "nothing to show", never as an error.
 */
export type ClipKind = 'manual' | 'scheduled' | 'motion' | 'continuous';

export const CLIP_KIND_LABEL: Record<ClipKind, string> = {
  manual: 'Manual clip',
  scheduled: 'Scheduled clip',
  motion: 'Motion',
  continuous: '24/7 recording',
};

export interface ClipItem {
  id: string;
  kind: ClipKind;
  cameraId: string;
  /** Detection category for the icon (person, car, dog, motion), or a short name for a clip. */
  label: string;
  startMs: number;
  endMs: number | null;
  /** False once retention removed the footage. True when the hub did not look it up. */
  footageAvailable: boolean;
  downloadUrl: string | null;
  /** Export state, shown for clips that are files. */
  fileState: ExportJob['state'] | null;
  /** Where the clip file plays, for clips the storage node holds. */
  playUrl?: string;
  /** The quality of a clip file: FHD for the main stream, SD for the sub stream; null for events and exports. */
  quality: 'FHD' | 'SD' | null;
  /** Who made the clip file (a person, Vision, the system); null for events and exports. */
  recordedBy: RecordedBy | null;
  /** How `playUrl` plays: a single file (the default) or an HLS playlist (24/7 hours). */
  playsAs?: 'file' | 'hls';
  /** The still picture's source when it differs from `playUrl`. */
  thumbUrl?: string;
  /** 24/7 hours: recorded time inside the hour and the holes in it. */
  coveredMs?: number;
  gaps?: number;
}

export type RecordedBy = NonNullable<NodeClip['recorded_by']>;

export function kindOfEvent(e: Pick<HubEvent, 'source'>): ClipKind {
  // The contract names detector, motion and manual. A hub that later reports scheduled
  // clips as an event source needs no change here.
  const source: string = e.source;
  if (source === 'manual') return 'manual';
  if (source === 'scheduled') return 'scheduled';
  return 'motion';
}

export function itemFromEvent(e: HubEvent): ClipItem {
  const kind = kindOfEvent(e);
  return {
    id: `event:${e.id}`,
    kind,
    cameraId: e.camera_id,
    label: kind === 'motion' ? e.label : (e.description ?? CLIP_KIND_LABEL[kind]),
    startMs: parseUtc(e.start_utc),
    endMs: e.end_utc ? parseUtc(e.end_utc) : null,
    footageAvailable: e.footage.state === 'available' || e.footage.state === 'unknown',
    downloadUrl: null,
    fileState: null,
    quality: null,
    recordedBy: null,
  };
}

/** An export is a clip someone cut by hand, so it counts as a manual clip. */
export function itemFromExport(j: ExportJob): ClipItem {
  return {
    id: `export:${j.id}`,
    kind: 'manual',
    cameraId: j.camera_id,
    label: 'Export',
    startMs: parseUtc(j.from_utc),
    endMs: parseUtc(j.to_utc),
    footageAvailable: j.state !== 'failed' && j.state !== 'cancelled',
    downloadUrl: j.state === 'ready' ? exportDownloadUrl(j.id) : null,
    fileState: j.state,
    quality: null,
    recordedBy: null,
  };
}

/**
 * A clip file of the storage node. Manual recordings come as parts of at most 15 minutes, so a
 * later part says which one it is. Motion and object clips are listed as motion. A fallback
 * recording segment is not a clip someone looks for, so it is left out.
 */
export function itemFromNodeClip(c: NodeClip): ClipItem | null {
  if (c.category === 'segment') return null;
  const kind: ClipKind = c.category === 'motion' || c.category === 'object' ? 'motion' : 'manual';
  return {
    id: `clip:${c.clip_id}`,
    kind,
    cameraId: c.camera_id,
    label: kind === 'manual' ? (c.part_index !== null && c.part_index > 0 ? `part ${c.part_index + 1}` : 'Manual') : c.category === 'object' ? 'object' : 'Motion',
    startMs: parseUtc(c.start),
    endMs: parseUtc(c.end),
    footageAvailable: true,
    downloadUrl: mediaUrl(c.clip_id),
    fileState: 'ready',
    playUrl: mediaUrl(c.clip_id),
    // The main stream is the full-HD one; anything else is the sub stream.
    quality: c.actual_profile === 'main' ? 'FHD' : 'SD',
    recordedBy: c.recorded_by,
  };
}

const NODE_PAGES = 10;
const NODE_PAGE_SIZE = 200;
/** The recent list and the page's clip load reach this far back. */
export const RECENT_DAYS = 7;

/**
 * The clips of one camera that overlap a range (the last week when none is given), newest first.
 * The node lists oldest first with a cursor, so this reads the pages and turns them around.
 */
export async function loadNodeClips(
  cameraId: string,
  range: ClipRange | null,
  signal: AbortSignal,
  category?: NonNullable<NodeClip['category']>,
): Promise<ClipItem[]> {
  const from = formatUtc(range ? range.fromMs : Date.now() - RECENT_DAYS * 86_400_000);
  const to = range ? formatUtc(range.toMs) : undefined;
  const items: ClipItem[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < NODE_PAGES; page++) {
    const answer = await listCameraClips(cameraId, { from, to, category, cursor, limit: NODE_PAGE_SIZE }, signal);
    for (const c of answer.clips) {
      const item = itemFromNodeClip(c);
      if (item) items.push(item);
    }
    if (!answer.next_cursor) break;
    cursor = answer.next_cursor;
  }
  return items.sort((a, b) => b.startMs - a.startMs);
}

export interface ClipRange {
  fromMs: number;
  toMs: number;
}

const refused = (e: unknown, ...statuses: number[]) => e instanceof HubError && statuses.includes(e.status);

/**
 * Events, exports and clip files of one camera, newest first. With a range, only items that
 * start in it (or exports that overlap it). All three 501: the whole answer is 501. A 501 or
 * 403 from some of them: the items of the others. Any other failure is an error.
 */
export async function loadClips(cameraId: string, range: ClipRange | null, signal: AbortSignal): Promise<ClipItem[]> {
  const [events, exports, files] = await Promise.allSettled([
    listEvents(
      {
        camera_id: cameraId,
        ...(range ? { from: formatUtc(range.fromMs), to: formatUtc(range.toMs) } : {}),
        limit: range ? 500 : 50,
      },
      signal,
    ),
    listExports(signal),
    loadNodeClips(cameraId, range, signal),
  ]);
  if (signal.aborted) return [];
  const items: ClipItem[] = [];
  const failures: unknown[] = [];
  for (const r of [events, exports, files]) if (r.status === 'rejected') failures.push(r.reason as unknown);
  // Not built or not allowed is no news. A clip listing for a camera the hub does not show is 404.
  const noNews = (e: unknown) => refused(e, 501, 403) || (files.status === 'rejected' && e === files.reason && refused(e, 404));
  const hard = failures.find((e) => !noNews(e));
  if (hard) throw hard;
  if (failures.length === 3) throw failures.find((e) => refused(e, 501)) ?? failures[0];

  if (events.status === 'fulfilled') items.push(...events.value.events.map(itemFromEvent));
  if (exports.status === 'fulfilled') {
    for (const j of exports.value.jobs) {
      if (j.camera_id !== cameraId || j.state === 'expired') continue;
      const item = itemFromExport(j);
      if (!range || (item.startMs < range.toMs && (item.endMs ?? item.startMs) >= range.fromMs)) items.push(item);
    }
  }
  if (files.status === 'fulfilled') items.push(...files.value);
  return items.sort((a, b) => b.startMs - a.startMs);
}

/**
 * Loads the clips of one camera, over `range` or the latest ones. `pollMs` refreshes
 * while the page is open, for the day that is still being recorded.
 */
export function useClips(cameraId: string, range: ClipRange | null, pollMs: number | null): Resource<ClipItem[]> {
  const fromMs = range?.fromMs;
  const toMs = range?.toMs;
  const load = useCallback(
    (signal: AbortSignal) => loadClips(cameraId, fromMs !== undefined && toMs !== undefined ? { fromMs, toMs } : null, signal),
    [cameraId, fromMs, toMs],
  );
  const res = useResource(load);
  const { reload } = res;
  useEffect(() => {
    if (pollMs === null) return;
    const t = setInterval(reload, pollMs);
    return () => clearInterval(t);
  }, [pollMs, reload]);
  return res;
}

// --- markers --------------------------------------------------------------

export interface MarkerGroup {
  items: ClipItem[];
  /** Start of the earliest item, inside the range. */
  ms: number;
  leftPct: number;
}

/**
 * Groups items whose markers would sit closer than `minGapPx` on a bar `widthPx` wide, so
 * icons never overlap. An item that started before the range sits at its left edge.
 */
/** Clips this close in time read as one marker: a gap up to five minutes, or up to ten between short clips. */
export const GROUP_GAP_MS = 5 * 60_000;
export const SHORT_CLIP_MS = 2 * 60_000;
export const SHORT_CHAIN_GAP_MS = 10 * 60_000;

const endOf = (i: ClipItem) => i.endMs ?? i.startMs;
const isShort = (i: ClipItem) => endOf(i) - i.startMs <= SHORT_CLIP_MS;

/** True when `item` belongs with the clips already in `group`: close in time to them. */
export function closeInTime(group: { items: readonly ClipItem[] }, item: ClipItem): boolean {
  const gap = item.startMs - Math.max(...group.items.map(endOf));
  if (gap <= GROUP_GAP_MS) return true;
  return gap <= SHORT_CHAIN_GAP_MS && isShort(item) && group.items.every(isShort);
}

/** Markers closer than the icon plus room for the count badge (about 32 px) are one group. */
export function clusterMarkers(items: readonly ClipItem[], fromMs: number, toMs: number, widthPx: number, minGapPx = 32): MarkerGroup[] {
  const span = toMs - fromMs;
  if (!(span > 0) || widthPx <= 0) return [];
  const inRange = items
    .filter((i) => i.startMs < toMs && (i.endMs ?? i.startMs) >= fromMs)
    .map((i) => ({ item: i, ms: Math.max(i.startMs, fromMs) }))
    .sort((a, b) => a.ms - b.ms);
  const px = (ms: number) => ((ms - fromMs) / span) * widthPx;
  const groups: MarkerGroup[] = [];
  let anchor = -Infinity;
  for (const { item, ms } of inRange) {
    const last = groups[groups.length - 1];
    if (last && (px(ms) - anchor < minGapPx || closeInTime(last, item))) {
      last.items.push(item);
    } else {
      groups.push({ items: [item], ms, leftPct: ((ms - fromMs) / span) * 100 });
      anchor = px(ms);
    }
  }
  return groups;
}

// --- titles -----------------------------------------------------------------

/**
 * "Sun, 22/11/2026, 09:22:34am" in the given time zone: day-first date, and in English a 12-hour clock with
 * a lowercase am or pm. Portuguese shows "dom, 22/11/2026, 09:22:34" on a 24-hour clock. The layout is built
 * by hand so it stays the same; only the weekday name follows the language.
 */
/**
 * A short start time for a list row: "18 Dec 21:41" (day, month, 24-hour clock), one line. The year
 * is added only for a clip from another year than now.
 */
export function compactStamp(ms: number, timeZone: string): string {
  const parts = new Intl.DateTimeFormat(locale(), { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone }).formatToParts(new Date(ms));
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? '';
  const year = zonedParts(ms, timeZone).year;
  const thisYear = zonedParts(Date.now(), timeZone).year;
  return `${get('day')} ${get('month')}${year === thisYear ? '' : ` ${year}`} ${get('hour')}:${get('minute')}`;
}

export function stampOf(ms: number, timeZone: string): string {
  const p = zonedParts(ms, timeZone);
  const weekday = new Intl.DateTimeFormat(locale(), { weekday: 'short', timeZone }).format(new Date(ms));
  const date = `${pad2(p.day)}/${pad2(p.month)}/${p.year}`;
  if (locale().startsWith('pt')) return `${weekday}, ${date}, ${pad2(p.hour)}:${pad2(p.minute)}:${pad2(p.second)}`;
  const hour12 = p.hour % 12 === 0 ? 12 : p.hour % 12;
  const clock = `${pad2(hour12)}:${pad2(p.minute)}:${pad2(p.second)}${p.hour < 12 ? 'am' : 'pm'}`;
  return `${weekday}, ${date}, ${clock}`;
}

const pad2 = (n: number) => String(n).padStart(2, '0');

/** "Camera 01" reads "Cam01" in titles; any other name is kept as the owner wrote it. */
export function shortCameraName(name: string): string {
  return name.replace(/^camera\s*(\d+)(?=\s|$)/i, 'Cam$1');
}

/** "Cam01 · Sun, 22/11/2026, 09:22:34am · FHD": the camera, the moment and the quality. */
/** A clip's title in two parts: the camera name, which may be cut short, and the time, which must stay whole. */
export interface ClipTitle {
  name: string;
  when: string;
}

export function clipTitle(c: ClipItem, cameraName: string, timeZone: string): ClipTitle {
  const name = shortCameraName(cameraName);
  if (c.kind === 'continuous' && c.endMs !== null) {
    const a = zonedParts(c.startMs, timeZone);
    const z = zonedParts(c.endMs, timeZone);
    return { name, when: `${pad2(a.day)}/${pad2(a.month)}/${a.year} ${pad2(a.hour)}:00–${pad2(z.hour)}:00 · SD · 24/7` };
  }
  const when = stampOf(c.startMs, timeZone);
  return { name, when: c.quality ? `${when} · ${c.quality}` : when };
}

export function clipHeading(c: ClipItem, cameraName: string, timeZone: string): string {
  const title = clipTitle(c, cameraName, timeZone);
  return `${title.name} · ${title.when}`;
}

/** Who made it, in words: a person's name, Vision, the system. */
export function recorderText(r: RecordedBy | null): string {
  switch (r?.kind) {
    case 'user': return r.name ?? t('clip.removedUser');
    case 'vision': return t('clip.recorder.vision');
    case 'system': return t('clip.system');
    default: return t('clip.unknown');
  }
}

/**
 * The kind word of a clip. Detector labels such as "person" or "car" are data from the node and stay as they are.
 */
function kindText(c: ClipItem): string {
  if (c.kind === 'manual') return t('clip.kind.manual');
  if (c.kind === 'scheduled') return t('clip.kind.scheduled');
  if (c.kind === 'continuous') return t('clip.kind.continuous');
  // Labels are lowercase by contract; the lowercasing keeps a capitalized "Motion" from the node on the same key.
  return labelFor(t, DETECT_CLASS, c.label.toLowerCase());
}

/** "1min 3s · manual · by Ana": the length, the kind, who made it, and the state of an export or expired footage. */
export function clipDetail(c: ClipItem): string {
  if (c.kind === 'continuous') {
    const minutes = Math.max(1, Math.round((c.coveredMs ?? 0) / 60_000));
    const parts = [`${minutes} min`, kindText(c)];
    if (c.gaps) parts.push(tp('clip.gaps', c.gaps));
    return parts.join(' · ');
  }
  const seconds = c.endMs === null ? null : Math.max(1, Math.round((c.endMs - c.startMs) / 1000));
  const parts = [seconds === null ? null : formatDuration(seconds), kindText(c)];
  if (c.recordedBy) parts.push(t('clip.by', { who: recorderText(c.recordedBy) }));
  // The detail line keeps its words lowercase, so the export state is lowercased too.
  if (c.fileState && c.fileState !== 'ready') parts.push(labelFor(t, EXPORT_STATE, c.fileState).toLowerCase());
  if (!c.footageAvailable) parts.push(t('clip.footageExpired'));
  return parts.filter(Boolean).join(' · ');
}
