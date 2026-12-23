/** How far the playhead trails the most recent buffered live frame. */
export const LIVE_EDGE_SECONDS = 1;

export function distanceFromLiveEdge(video: HTMLVideoElement): number | null {
  const ranges = video.buffered;
  if (ranges.length === 0) return null;
  const last = ranges.length - 1;
  const end = ranges.end(last);
  const current = video.currentTime;
  if (!Number.isFinite(end) || !Number.isFinite(current)) return null;
  return Math.max(0, end - current);
}

/** Playhead on the latest buffered range that leaves the requested distance to its live edge. */
export function timeAtLiveEdgeDistance(video: HTMLVideoElement, distance: number): number | null {
  const ranges = video.buffered;
  if (ranges.length === 0 || !Number.isFinite(distance)) return null;
  const last = ranges.length - 1;
  const start = ranges.start(last);
  const end = ranges.end(last);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;
  return Math.max(start, Math.min(end, end - distance));
}
