/**
 * The crop of an uploaded picture: a square window that always lies inside the picture. The centre is kept as
 * fractions of the picture's width and height, so zooming keeps the centre in place. Sizes are in CSS pixels
 * of the square view, or in pixels of the picture where noted.
 */

/** The side of the square view, and of the picture that is saved. */
export const VIEW = 256;
export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;

export interface Picture {
  w: number;
  h: number;
}

export interface Crop {
  zoom: number;
  /** The centre of the view, as a fraction of the picture's width. */
  fx: number;
  /** The centre of the view, as a fraction of the picture's height. */
  fy: number;
}

const clamp = (v: number, low: number, high: number) => Math.min(high, Math.max(low, v));

/** The picture's scale in view pixels per picture pixel: the smallest that covers the view, times the zoom. */
export function scaleOf(p: Picture, zoom: number): number {
  return Math.max(VIEW / p.w, VIEW / p.h) * zoom;
}

/** A crop at the start: the whole picture covered, centred. */
export function startCrop(): Crop {
  return { zoom: MIN_ZOOM, fx: 0.5, fy: 0.5 };
}

/** The crop moved back inside the picture and its zoom inside the allowed range. */
export function clampCrop(c: Crop, p: Picture): Crop {
  const zoom = clamp(c.zoom, MIN_ZOOM, MAX_ZOOM);
  const s = scaleOf(p, zoom);
  const halfW = VIEW / 2 / (p.w * s);
  const halfH = VIEW / 2 / (p.h * s);
  return { zoom, fx: clamp(c.fx, halfW, 1 - halfW), fy: clamp(c.fy, halfH, 1 - halfH) };
}

/** The picture drawn in the view: its left, top, width and height in view pixels. */
export function viewRect(p: Picture, c: Crop): { x: number; y: number; w: number; h: number } {
  const s = scaleOf(p, c.zoom);
  const w = p.w * s;
  const h = p.h * s;
  return { x: VIEW / 2 - c.fx * w, y: VIEW / 2 - c.fy * h, w, h };
}

/** The square of the picture that is saved, in picture pixels: left, top and side. */
export function sourceSquare(p: Picture, c: Crop): { left: number; top: number; side: number } {
  const s = scaleOf(p, c.zoom);
  const side = VIEW / s;
  return { left: c.fx * p.w - side / 2, top: c.fy * p.h - side / 2, side };
}

/** Moves the picture by a distance in view pixels, then keeps the crop inside it. */
export function panCrop(c: Crop, p: Picture, dx: number, dy: number): Crop {
  const r = viewRect(p, c);
  return clampCrop({ ...c, fx: c.fx - dx / r.w, fy: c.fy - dy / r.h }, p);
}

/** Changes the zoom around the centre of the view. */
export function zoomCrop(c: Crop, p: Picture, zoom: number): Crop {
  return clampCrop({ ...c, zoom }, p);
}
