import { describe, expect, it, vi } from 'vitest';
import type { ExportJob, HubEvent } from '../api/types.ts';
import { apiError, exportJob, hubEvent, json, stubHub } from '../test/hub.ts';
import type { NodeClip } from '../api/types.ts';
import { clipDetail, clipHeading, clipTitle, clusterMarkers, itemFromEvent, itemFromExport, itemFromNodeClip, kindOfEvent, loadClips, loadNodeClips, shortCameraName, type ClipItem } from './clips.ts';

const ev = (id: string, over: Record<string, unknown> = {}) => hubEvent(id, over) as unknown as HubEvent;
const job = (id: string, over: Record<string, unknown> = {}) => exportJob(id, over) as unknown as ExportJob;

describe('clip model', () => {
  it('maps the event sources to clip kinds, and a future scheduled source too', () => {
    expect(kindOfEvent({ source: 'manual' })).toBe('manual');
    expect(kindOfEvent({ source: 'detector' })).toBe('motion');
    expect(kindOfEvent({ source: 'motion' })).toBe('motion');
    expect(kindOfEvent({ source: 'scheduled' as HubEvent['source'] })).toBe('scheduled');
  });

  it('takes the category of a detection and the description of a clip as the label', () => {
    expect(itemFromEvent(ev('1', { label: 'dog' })).label).toBe('dog');
    expect(itemFromEvent(ev('2', { source: 'manual', description: 'Gate' })).label).toBe('Gate');
    expect(itemFromEvent(ev('3', { source: 'manual' })).label).toBe('Manual clip');
    expect(itemFromEvent(ev('4', { footage: { state: 'expired' } })).footageAvailable).toBe(false);
    expect(itemFromEvent(ev('5', { footage: { state: 'unknown' } })).footageAvailable).toBe(true);
    expect(itemFromEvent(ev('5', { end_utc: null })).endMs).toBeNull();
  });

  it('treats an export as a manual clip and offers the file only when it is ready', () => {
    expect(itemFromExport(job('1'))).toMatchObject({ kind: 'manual', downloadUrl: '/api/v1/exports/00000000-0000-4000-8000-000000000001/download' });
    expect(itemFromExport(job('2', { state: 'running' })).downloadUrl).toBeNull();
    expect(itemFromExport(job('3', { state: 'failed' })).footageAvailable).toBe(false);
  });
});

describe('loadClips', () => {
  const ctl = () => new AbortController().signal;
  const quota = { used_bytes: 0, max_bytes: 1 };

  it('answers 501 only when both routes do', async () => {
    stubHub({ 'GET /events': () => apiError(501, 'not_implemented'), 'GET /exports': () => apiError(501, 'not_implemented') });
    await expect(loadClips('cam01', null, ctl())).rejects.toMatchObject({ status: 501 });
  });

  it('uses the route that works when the other is not built', async () => {
    stubHub({ 'GET /events': () => apiError(501, 'not_implemented'), 'GET /exports': () => json(200, { jobs: [job('1'), job('2', { camera_id: 'cam09' })], quota }) });
    const items = await loadClips('cam01', null, ctl());
    expect(items.map((i) => i.id)).toEqual(['export:00000000-0000-4000-8000-000000000001']);
  });

  it('does not hide a real failure behind the route that works', async () => {
    stubHub({ 'GET /events': () => apiError(500, 'internal', 'boom'), 'GET /exports': () => json(200, { jobs: [], quota }) });
    await expect(loadClips('cam01', null, ctl())).rejects.toMatchObject({ status: 500 });
  });

  it('keeps only exports that overlap the range and sorts newest first', async () => {
    stubHub({
      'GET /events': () => json(200, { events: [ev('1', { start_utc: '2026-11-14T10:00:00Z' })], next_cursor: null }),
      'GET /exports': () =>
        json(200, {
          jobs: [
            job('2', { from_utc: '2026-11-14T23:30:00Z', to_utc: '2026-11-15T00:30:00Z' }),
            job('3', { from_utc: '2026-11-13T09:00:00Z', to_utc: '2026-11-13T09:05:00Z' }),
            job('4', { from_utc: '2026-11-14T12:00:00Z', to_utc: '2026-11-14T12:05:00Z' }),
          ],
          quota,
        }),
    });
    const range = { fromMs: Date.UTC(2026, 10, 14), toMs: Date.UTC(2026, 10, 15) };
    const items = await loadClips('cam01', range, ctl());
    expect(items.map((i) => i.id.slice(-1))).toEqual(['2', '4', '1']);
  });

  it('passes the range and camera to the events route', async () => {
    const seen = vi.fn();
    stubHub({
      'GET /events': ({ url }) => {
        seen(Object.fromEntries(url.searchParams));
        return json(200, { events: [], next_cursor: null });
      },
      'GET /exports': () => json(200, { jobs: [], quota }),
    });
    await loadClips('cam01', { fromMs: Date.UTC(2026, 10, 14), toMs: Date.UTC(2026, 10, 15) }, ctl());
    expect(seen).toHaveBeenCalledWith({ camera_id: 'cam01', from: '2026-11-14T00:00:00Z', to: '2026-11-15T00:00:00Z', limit: '500' });
  });
});

describe('clusterMarkers', () => {
  const at = (iso: string, over: Partial<ClipItem> = {}): ClipItem => ({
    id: iso,
    kind: 'motion',
    cameraId: 'cam01',
    label: 'person',
    startMs: Date.parse(iso),
    endMs: null,
    footageAvailable: true,
    downloadUrl: null,
    fileState: null,
    quality: null,
    recordedBy: null,
    ...over,
  });
  const from = Date.UTC(2026, 10, 14);
  const to = from + 86_400_000;

  it('keeps markers apart when they fit and merges the ones that would touch', () => {
    // 960 px: 40 px an hour. 20 px is half an hour.
    const items = [at('2026-11-14T01:00:00Z'), at('2026-11-14T01:20:00Z'), at('2026-11-14T03:00:00Z')];
    const g = clusterMarkers(items, from, to, 960, 20);
    expect(g.map((x) => x.items.length)).toEqual([2, 1]);
    expect(g[0]?.ms).toBe(Date.parse('2026-11-14T01:00:00Z'));
    expect(g[1]?.leftPct).toBeCloseTo((3 / 24) * 100);
  });

  it('merges nothing on a wide bar and sorts by time', () => {
    const g = clusterMarkers([at('2026-11-14T05:00:00Z'), at('2026-11-14T01:00:00Z')], from, to, 4800, 20);
    expect(g.map((x) => x.items[0]?.startMs)).toEqual([Date.parse('2026-11-14T01:00:00Z'), Date.parse('2026-11-14T05:00:00Z')]);
  });

  it('drops what is outside the range and pins a clip that began before it to the left edge', () => {
    const items = [
      at('2026-11-13T22:00:00Z'),
      at('2026-11-13T23:30:00Z', { endMs: Date.parse('2026-11-14T00:30:00Z') }),
      at('2026-11-15T00:00:00Z'),
    ];
    const g = clusterMarkers(items, from, to, 960, 20);
    expect(g).toHaveLength(1);
    expect(g[0]).toMatchObject({ ms: from, leftPct: 0 });
  });

  it('returns nothing for an empty range or width', () => {
    expect(clusterMarkers([at('2026-11-14T01:00:00Z')], from, from, 960)).toEqual([]);
    expect(clusterMarkers([at('2026-11-14T01:00:00Z')], from, to, 0)).toEqual([]);
  });
});

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
export const nodeClip = (n: number, over: Partial<NodeClip> = {}): NodeClip => ({
  clip_id: ID(n), camera_id: 'cam01', category: 'manual', start: '2026-11-14T10:00:00.000Z', end: '2026-11-14T10:05:00.000Z',
  state: 'published', requested_profile: 'main', actual_profile: 'main', fallback_reason: null, sha256: null,
  capture_session_id: null, part_index: 0, recorded_by: { kind: 'system', name: null }, ...over,
});

describe('clip files of the storage node', () => {
  const ctl = () => new AbortController().signal;

  it('maps a manual part, a detection and a later part, and leaves out a fallback segment', () => {
    expect(itemFromNodeClip(nodeClip(1))).toMatchObject({
      id: `clip:${ID(1)}`, kind: 'manual', label: 'Manual', endMs: Date.parse('2026-11-14T10:05:00Z'),
      playUrl: `/api/v1/media/${ID(1)}`, downloadUrl: `/api/v1/media/${ID(1)}`, footageAvailable: true,
    });
    expect(itemFromNodeClip(nodeClip(2, { part_index: 2 }))?.label).toBe('part 3');
    expect(itemFromNodeClip(nodeClip(3, { category: 'object' }))).toMatchObject({ kind: 'motion', label: 'object' });
    expect(itemFromNodeClip(nodeClip(4, { category: 'motion' }))).toMatchObject({ kind: 'motion', label: 'Motion' });
    expect(itemFromNodeClip(nodeClip(5, { category: null }))?.kind).toBe('manual');
    expect(itemFromNodeClip(nodeClip(6, { category: 'segment' }))).toBeNull();
  });

  it('reads every page, newest first, and asks for the window it was given', async () => {
    const hub = stubHub({
      'GET /cameras/cam01/clips': ({ url }) =>
        url.searchParams.get('cursor')
          ? json(200, { clips: [nodeClip(2, { start: '2026-11-14T12:00:00.000Z', end: '2026-11-14T12:01:00.000Z' })], next_cursor: null })
          : json(200, { clips: [nodeClip(1)], next_cursor: '2026-11-14T10:00:00.000Z|abc' }),
    });
    const items = await loadNodeClips('cam01', { fromMs: Date.parse('2026-11-14T00:00:00Z'), toMs: Date.parse('2026-11-15T00:00:00Z') }, ctl());
    expect(items.map((i) => i.id)).toEqual([`clip:${ID(2)}`, `clip:${ID(1)}`]);
    const calls = hub.find('GET', '/cameras/cam01/clips');
    expect(calls).toHaveLength(2);
  });

  it('shows the clip files with the markers when the events and exports routes are not built', async () => {
    stubHub({
      'GET /events': () => apiError(501, 'not_implemented'),
      'GET /exports': () => apiError(501, 'not_implemented'),
      'GET /cameras/cam01/clips': () => json(200, { clips: [nodeClip(1)], next_cursor: null }),
    });
    const items = await loadClips('cam01', null, ctl());
    expect(items.map((i) => i.id)).toEqual([`clip:${ID(1)}`]);
  });

  it('treats a camera the hub does not show as having no clip files, and any other failure as an error', async () => {
    stubHub({
      'GET /events': () => json(200, { events: [], next_cursor: null }),
      'GET /exports': () => json(200, { jobs: [], quota: { used_bytes: 0, max_bytes: 1 } }),
      'GET /cameras/cam01/clips': () => apiError(404, 'not_found'),
    });
    await expect(loadClips('cam01', null, ctl())).resolves.toEqual([]);
    stubHub({
      'GET /events': () => json(200, { events: [], next_cursor: null }),
      'GET /exports': () => json(200, { jobs: [], quota: { used_bytes: 0, max_bytes: 1 } }),
      'GET /cameras/cam01/clips': () => apiError(503, 'node_unreachable'),
    });
    await expect(loadClips('cam01', null, ctl())).rejects.toMatchObject({ status: 503 });
  });
});

describe('clip titles, quality and who recorded', () => {
  const at = (iso: string, over: Partial<ClipItem> = {}): ClipItem => ({
    id: iso, kind: 'manual', cameraId: 'cam01', label: 'Manual', startMs: Date.parse(iso),
    endMs: Date.parse(iso) + 60_000, footageAvailable: true, downloadUrl: null, fileState: 'ready',
    playUrl: '/api/v1/media/x', quality: 'FHD', recordedBy: { kind: 'user', name: 'Ana' }, ...over,
  });

  it('maps the main stream to FHD and the sub stream to SD, and keeps who recorded the clip', () => {
    expect(itemFromNodeClip(nodeClip(1, { actual_profile: 'main' }))?.quality).toBe('FHD');
    expect(itemFromNodeClip(nodeClip(2, { actual_profile: 'sub' }))?.quality).toBe('SD');
    expect(itemFromNodeClip(nodeClip(3, { recorded_by: { kind: 'vision', name: null } }))?.recordedBy)
      .toEqual({ kind: 'vision', name: null });
  });

  it('titles a clip: short camera name, the moment with a lowercase am or pm, and the quality', () => {
    expect(clipHeading(at('2026-11-22T05:01:49Z'), 'Camera 01', 'UTC')).toBe('Cam01 · Sun, 22/11/2026, 05:01:49am · FHD');
    expect(clipHeading(at('2026-11-22T12:05:00Z'), 'Camera 01', 'UTC')).toBe('Cam01 · Sun, 22/11/2026, 12:05:00pm · FHD');
    // The name and the time are separate, so the layout can cut the name and keep the time whole.
    expect(clipTitle(at('2026-11-22T12:05:00Z'), 'Camera 01', 'UTC')).toEqual({ name: 'Cam01', when: 'Sun, 22/11/2026, 12:05:00pm · FHD' });
    expect(clipHeading(at('2026-11-22T00:00:09Z'), 'Camera 01', 'UTC')).toBe('Cam01 · Sun, 22/11/2026, 12:00:09am · FHD');
    expect(clipHeading(at('2026-11-22T05:01:49Z', { quality: null }), 'Camera 01', 'UTC')).toBe('Cam01 · Sun, 22/11/2026, 05:01:49am');
  });

  it('shows the moment in the viewer time zone, and keeps names that are not "Camera NN"', () => {
    expect(clipHeading(at('2026-11-22T05:01:49Z'), 'Camera 01', 'America/Sao_Paulo')).toBe('Cam01 · Sun, 22/11/2026, 02:01:49am · FHD');
    expect(shortCameraName('Camera 1 gate')).toBe('Cam1 gate');
    expect(shortCameraName('Camera 1A')).toBe('Camera 1A');
    expect(shortCameraName('Gate')).toBe('Gate');
  });

  it('says who made it and what kind it is, in the detail line', () => {
    expect(clipDetail(at('2026-11-22T05:01:49Z'))).toBe('1min · manual · by Ana');
    expect(clipDetail(at('2026-11-22T05:01:49Z', { recordedBy: { kind: 'vision', name: null } }))).toBe('1min · manual · by Vision');
    expect(clipDetail(at('2026-11-22T05:01:49Z', { recordedBy: { kind: 'user', name: null } }))).toBe('1min · manual · by a removed user');
    expect(clipDetail(at('2026-11-22T05:01:49Z', { recordedBy: { kind: 'unknown', name: null } }))).toBe('1min · manual · by unknown');
    expect(clipDetail(at('2026-11-22T05:01:49Z', { recordedBy: { kind: 'system', name: null }, kind: 'scheduled' }))).toBe('1min · scheduled · by system');
  });

  it('shows an export that is not ready and footage that expired', () => {
    expect(clipDetail(at('2026-11-22T05:01:49Z', { fileState: 'running', recordedBy: null }))).toBe('1min · manual · running');
    expect(clipDetail(at('2026-11-22T05:01:49Z', { footageAvailable: false, recordedBy: null }))).toBe('1min · manual · footage expired');
  });
});

describe('markers close in time become one', () => {
  const wide = 100_000;   // a day, wide enough that the pixel rule does not decide
  const day = Date.parse('2026-11-22T00:00:00Z');
  const clip = (id: string, minute: number, lengthMin: number): ClipItem => ({
    id, kind: 'manual', cameraId: 'cam01', label: 'Manual', startMs: day + minute * 60_000,
    endMs: day + (minute + lengthMin) * 60_000, footageAvailable: true, downloadUrl: null, fileState: 'ready',
    quality: 'FHD', recordedBy: null,
  } as ClipItem);

  it('joins clips up to five minutes apart', () => {
    const groups = clusterMarkers([clip('a', 10, 1), clip('b', 15, 1)], day, day + 86_400_000, wide);
    expect(groups.map((g) => g.items.length)).toEqual([2]);
  });

  it('keeps clips further apart as separate markers when they are not short', () => {
    const groups = clusterMarkers([clip('a', 10, 3), clip('b', 19, 3)], day, day + 86_400_000, wide);
    expect(groups.map((g) => g.items.length)).toEqual([1, 1]);
  });

  it('chains short clips up to ten minutes apart', () => {
    const shorts = [clip('a', 10, 1), clip('b', 19, 1), clip('c', 28, 1)];
    expect(clusterMarkers(shorts, day, day + 86_400_000, wide).map((g) => g.items.length)).toEqual([3]);
    const far = [clip('a', 10, 1), clip('b', 22, 1)];
    expect(clusterMarkers(far, day, day + 86_400_000, wide).map((g) => g.items.length)).toEqual([1, 1]);
  });
});
