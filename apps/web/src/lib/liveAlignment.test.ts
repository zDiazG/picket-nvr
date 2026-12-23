import { describe, expect, it } from 'vitest';
import { distanceFromLiveEdge, timeAtLiveEdgeDistance } from './liveAlignment.ts';

function video(currentTime: number, ranges: Array<[number, number]>): HTMLVideoElement {
  const buffered = {
    length: ranges.length,
    start: (index: number) => ranges[index]![0],
    end: (index: number) => ranges[index]![1],
  };
  return { currentTime, buffered } as HTMLVideoElement;
}

describe('live profile alignment', () => {
  it('compares distance to each profile live edge, not unrelated sequence timelines', () => {
    expect(distanceFromLiveEdge(video(9, [[0, 10]]))).toBe(1);
    expect(distanceFromLiveEdge(video(0, [[0, 3]]))).toBe(3);
    expect(distanceFromLiveEdge(video(9, [[0, 10], [12, 15]]))).toBe(6);
  });

  it('seeks HD to the SD live-edge distance and clamps within its latest range', () => {
    const hd = video(0.5, [[0, 2], [4, 8]]);
    expect(timeAtLiveEdgeDistance(hd, 2)).toBe(6);
    expect(timeAtLiveEdgeDistance(hd, 20)).toBe(4);
    expect(timeAtLiveEdgeDistance(hd, 0)).toBe(8);
  });
});
