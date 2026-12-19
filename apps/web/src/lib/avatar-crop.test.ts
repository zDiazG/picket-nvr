import { describe, expect, it } from 'vitest';
import { MAX_ZOOM, MIN_ZOOM, VIEW, clampCrop, panCrop, sourceSquare, startCrop, viewRect, zoomCrop, type Picture } from './avatar-crop.ts';

const LANDSCAPE: Picture = { w: 1600, h: 900 };
const PORTRAIT: Picture = { w: 720, h: 1280 };
const EPS = 1e-6;

/** The saved square lies inside the picture, at any zoom and any position. */
function expectInside(p: Picture, sq: { left: number; top: number; side: number }) {
  expect(sq.left).toBeGreaterThanOrEqual(-EPS);
  expect(sq.top).toBeGreaterThanOrEqual(-EPS);
  expect(sq.left + sq.side).toBeLessThanOrEqual(p.w + EPS);
  expect(sq.top + sq.side).toBeLessThanOrEqual(p.h + EPS);
}

describe('crop geometry', () => {
  it('starts with the whole square covered and centred', () => {
    for (const p of [LANDSCAPE, PORTRAIT]) {
      const c = startCrop();
      const r = viewRect(p, c);
      expect(r.x).toBeLessThanOrEqual(EPS);
      expect(r.y).toBeLessThanOrEqual(EPS);
      expect(r.x + r.w).toBeGreaterThanOrEqual(VIEW - EPS);
      expect(r.y + r.h).toBeGreaterThanOrEqual(VIEW - EPS);
      expectInside(p, sourceSquare(p, c));
    }
  });

  it('keeps the saved square inside the picture when panned far past an edge', () => {
    for (const p of [LANDSCAPE, PORTRAIT]) {
      let c = startCrop();
      const moves: [number, number][] = [[-5000, 0], [5000, 5000], [0, -5000], [-20, 900]];
      for (const [dx, dy] of moves) {
        c = panCrop(c, p, dx, dy);
        expectInside(p, sourceSquare(p, c));
        const r = viewRect(p, c);
        expect(r.x).toBeLessThanOrEqual(EPS);
        expect(r.y).toBeLessThanOrEqual(EPS);
        expect(r.x + r.w).toBeGreaterThanOrEqual(VIEW - EPS);
        expect(r.y + r.h).toBeGreaterThanOrEqual(VIEW - EPS);
      }
    }
  });

  it('keeps the centre when zooming', () => {
    const c = panCrop(startCrop(), LANDSCAPE, -40, 0);
    const z = zoomCrop(c, LANDSCAPE, 2.5);
    expect(z.fx).toBeCloseTo(c.fx, 9);
    expect(z.fy).toBeCloseTo(c.fy, 9);
    expect(z.zoom).toBe(2.5);
  });

  it('limits the zoom to the allowed range', () => {
    expect(clampCrop({ zoom: 0.2, fx: 0.5, fy: 0.5 }, LANDSCAPE).zoom).toBe(MIN_ZOOM);
    expect(clampCrop({ zoom: 99, fx: 0.5, fy: 0.5 }, LANDSCAPE).zoom).toBe(MAX_ZOOM);
  });

  it('saves a square that shrinks as the zoom grows', () => {
    const wide = sourceSquare(LANDSCAPE, startCrop()).side;
    const close = sourceSquare(LANDSCAPE, zoomCrop(startCrop(), LANDSCAPE, 4)).side;
    expect(close).toBeLessThan(wide);
    expect(close).toBeCloseTo(wide / 4, 6);
  });
});
