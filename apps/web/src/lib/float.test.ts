import { describe, expect, it } from 'vitest';
import { FLOAT, MIN_PICTURE_H, anchors, canFloatOver, clampBox, defaultBox, edgeOf, floatHeightCap, nearestAnchor, resizeSide, snapBox, type Area } from './float.ts';

const H = 200;
const W = 180;
/** A 1200 x 800 window with a 190 px side menu and a 48 px top bar. */
const A: Area = { left: 190, top: 48, vw: 1200, vh: 800 };
const m = FLOAT.margin;
const point = (id: string) => {
  const p = anchors(W, H, A).find((a) => a.id === id);
  if (!p) throw new Error(`no ${id}`);
  return p;
};

describe('clampBox', () => {
  it('keeps the box inside the window and its width inside the range', () => {
    expect(clampBox({ x: -50, y: -9, w: 180 }, H, A)).toEqual({ x: 0, y: 0, w: 180 });
    expect(clampBox({ x: 5000, y: 5000, w: 180 }, H, A)).toEqual({ x: A.vw - 180, y: A.vh - H, w: 180 });
    expect(clampBox({ x: 0, y: 0, w: 10 }, H, A).w).toBe(FLOAT.minW);
    expect(clampBox({ x: 0, y: 0, w: 9999 }, H, A).w).toBe(FLOAT.maxW);
  });
});

describe('snap points', () => {
  it('sit in the corners, the bottom middle and the side middles of the page area, beside the menu and under the bar', () => {
    expect(point('bottom-center')).toMatchObject({ x: 190 + (1200 - 190 - W) / 2, y: 800 - H - m });
    expect(point('bottom-left')).toMatchObject({ x: 190 + m, y: 800 - H - m });
    expect(point('top-left')).toMatchObject({ x: 190 + m, y: 48 + m });
    expect(point('top-right')).toMatchObject({ x: 1200 - W - m, y: 48 + m });
    expect(point('middle-left')).toMatchObject({ x: 190 + m, y: 48 + (800 - 48 - H) / 2 });
    expect(point('middle-right').x).toBe(1200 - W - m);
  });

  it('keep the window corner and the window left middle', () => {
    expect(point('window-bottom-left')).toMatchObject({ x: m, y: 800 - H - m });
    expect(point('window-middle-left')).toMatchObject({ x: m, y: (800 - H) / 2 });
  });

  it('list a place once when the side menu is closed and two points meet', () => {
    const ids = anchors(W, H, { ...A, left: 0 }).map((a) => a.id);
    expect(ids).toContain('bottom-left');
    expect(ids).not.toContain('window-bottom-left');
  });

  it('snap a box released close to one, and leave a far box where it is', () => {
    const c = point('bottom-center');
    expect(nearestAnchor({ w: W, x: c.x + 20, y: c.y - 15 }, H, A)?.id).toBe('bottom-center');
    expect(snapBox({ w: W, x: c.x + 20, y: c.y - 15 }, H, A)).toEqual({ w: W, x: c.x, y: c.y });
    const free = { w: W, x: 420, y: 250 };
    expect(nearestAnchor(free, H, A)).toBeNull();
    expect(snapBox(free, H, A)).toEqual(free);
  });

  it('start a panel that was never moved in the bottom middle of the page area', () => {
    const c = point('bottom-center');
    expect(defaultBox(H, A)).toEqual({ w: FLOAT.defaultW, x: c.x, y: c.y });
  });

  it('start a panel that was never moved inside the top right of the picture, clear of its controls', () => {
    const frame = { left: 300, top: 110, right: 1100, bottom: 690 };
    const b = defaultBox(H, { ...A, frame });
    expect(b).toEqual({ w: FLOAT.defaultW, x: frame.right - FLOAT.defaultW - m, y: frame.top + m });
    // The panel sits wholly inside the picture's horizontal span, so the transport row below is never covered.
    expect(b.x).toBeGreaterThanOrEqual(frame.left);
    expect(b.x + b.w).toBeLessThanOrEqual(frame.right);
  });

  it('keeps a picture-anchored default inside the window when the window narrows', () => {
    const narrow: Area = { left: 0, top: 48, vw: 390, vh: 740, frame: { left: 0, top: 110, right: 390, bottom: 400 } };
    const b = defaultBox(H, narrow);
    expect(b.x + b.w).toBeLessThanOrEqual(narrow.vw);
    expect(b.x).toBeGreaterThanOrEqual(0);
  });
});

describe('floating pad and picture', () => {
  it('opens floating only over a picture tall enough to hold it, and over no picture at all', () => {
    expect(canFloatOver(null)).toBe(true);
    expect(canFloatOver({ left: 0, top: 0, right: 600, bottom: MIN_PICTURE_H })).toBe(true);
    expect(canFloatOver({ left: 0, top: 0, right: 600, bottom: MIN_PICTURE_H - 1 })).toBe(false);
  });

  it('caps the pad inside the picture, clear of the controls below it', () => {
    const frame = { left: 300, top: 110, right: 1100, bottom: 437 };
    const cap = floatHeightCap(frame);
    expect(cap).toBe(frame.bottom - frame.top - 2 * FLOAT.margin);
    // Placed at the default top margin, the capped pad ends above the picture's bottom edge.
    expect(frame.top + FLOAT.margin + (cap ?? 0)).toBeLessThanOrEqual(frame.bottom - FLOAT.margin);
    expect(floatHeightCap(null)).toBeUndefined();
  });
});

describe('edgeOf', () => {
  it('puts the tab of a hidden panel on the bottom for the bottom points', () => {
    for (const id of ['bottom-center', 'bottom-left', 'bottom-right', 'window-bottom-left']) {
      expect(edgeOf({ w: W, ...point(id) }, H, A)).toBe('bottom');
    }
  });

  it('on the side for the side points and at the top for the top corners', () => {
    expect(edgeOf({ w: W, ...point('middle-left') }, H, A)).toBe('left');
    expect(edgeOf({ w: W, ...point('window-middle-left') }, H, A)).toBe('left');
    expect(edgeOf({ w: W, ...point('middle-right') }, H, A)).toBe('right');
    expect(edgeOf({ w: W, ...point('top-left') }, H, A)).toBe('top');
    expect(edgeOf({ w: W, ...point('top-right') }, H, A)).toBe('top');
  });
});

describe('resizeSide', () => {
  it('grows from the right side and keeps the left edge', () => {
    expect(resizeSide({ x: 100, y: 50, w: 200 }, 'right', 40)).toEqual({ x: 100, y: 50, w: 240 });
  });

  it('grows from the left side and keeps the right edge', () => {
    expect(resizeSide({ x: 100, y: 50, w: 200 }, 'left', -40)).toEqual({ x: 60, y: 50, w: 240 });
  });

  it('stops at the smallest and the largest width, and the opposite edge does not move', () => {
    expect(resizeSide({ x: 100, y: 50, w: 200 }, 'right', -500).w).toBe(FLOAT.minW);
    const left = resizeSide({ x: 100, y: 50, w: 200 }, 'left', 500);
    expect(left.w).toBe(FLOAT.minW);
    expect(left.x + left.w).toBe(300);
    expect(resizeSide({ x: 100, y: 50, w: 200 }, 'right', 900).w).toBe(FLOAT.maxW);
  });
});
