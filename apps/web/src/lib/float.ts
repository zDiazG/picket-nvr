/** Geometry of a floating panel: free placement, snap points, side resizing and where it hides. All in CSS pixels. */
export interface Box {
  x: number;
  y: number;
  w: number;
}

/** A rectangle in viewport pixels. */
export interface Frame {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** The page area beside the side menu and under the top bar, inside the viewport. */
export interface Area {
  left: number;
  top: number;
  vw: number;
  vh: number;
  /** The picture of the camera page, when there is one. A panel that was never moved starts inside it. */
  frame?: Frame | null;
}

export const FLOAT = { minW: 140, maxW: 360, defaultW: 180, margin: 16, snap: 36 } as const;

/**
 * The shortest picture a floating pad can start in. A shorter picture cannot hold the pad beside its
 * controls, so the pad opens docked instead.
 */
export const MIN_PICTURE_H = 360;

/** True when a floating pad can start inside this picture: no picture (a tile, a list) or a tall enough one. */
export function canFloatOver(frame: Frame | null | undefined): boolean {
  return !frame || frame.bottom - frame.top >= MIN_PICTURE_H;
}

/**
 * The tallest a floating pad may be, so that it stays inside the picture and never reaches the controls
 * below it. Content taller than this scrolls inside the pad.
 */
export function floatHeightCap(frame: Frame | null | undefined): number | undefined {
  return frame ? Math.max(0, frame.bottom - frame.top - 2 * FLOAT.margin) : undefined;
}

export type Edge = 'top' | 'bottom' | 'left' | 'right';
export interface Anchor {
  id: string;
  x: number;
  y: number;
}

const clamp = (v: number, low: number, high: number) => Math.min(high, Math.max(low, v));

/** The box kept inside the viewport, with its width inside the allowed range. */
export function clampBox(box: Box, height: number, a: Area): Box {
  const w = clamp(box.w, FLOAT.minW, Math.max(FLOAT.minW, Math.min(FLOAT.maxW, a.vw)));
  return { w, x: clamp(box.x, 0, Math.max(0, a.vw - w)), y: clamp(box.y, 0, Math.max(0, a.vh - height)) };
}

/**
 * Snap points for a panel of this size: the corners, the middle of the bottom and the middle
 * of each side of the page area, plus the bottom corners and the left middle of the whole
 * window. Points that fall on the same place are listed once.
 */
export function anchors(w: number, h: number, a: Area): Anchor[] {
  const m = FLOAT.margin;
  const left = a.left + m;
  const right = a.vw - w - m;
  const top = a.top + m;
  const bottom = a.vh - h - m;
  const middle = a.top + (a.vh - a.top - h) / 2;
  const list: Anchor[] = [
    { id: 'bottom-center', x: a.left + (a.vw - a.left - w) / 2, y: bottom },
    { id: 'bottom-right', x: right, y: bottom },
    { id: 'bottom-left', x: left, y: bottom },
    { id: 'middle-left', x: left, y: middle },
    { id: 'middle-right', x: right, y: middle },
    { id: 'top-left', x: left, y: top },
    { id: 'top-right', x: right, y: top },
    { id: 'window-bottom-left', x: m, y: bottom },
    { id: 'window-middle-left', x: m, y: (a.vh - h) / 2 },
  ];
  return list.filter((p, i) => list.findIndex((q) => Math.hypot(p.x - q.x, p.y - q.y) < 1) === i);
}

/**
 * Where the panel goes when it has never been moved: inside the top right corner of the picture, so it
 * covers the picture and not the controls under it. Without a picture, the middle of the bottom of the page area.
 */
export function defaultBox(h: number, a: Area): Box {
  if (a.frame) {
    const f = a.frame;
    return clampBox({ x: f.right - FLOAT.defaultW - FLOAT.margin, y: f.top + FLOAT.margin, w: FLOAT.defaultW }, h, a);
  }
  const p = anchors(FLOAT.defaultW, h, a)[0] ?? { x: 0, y: 0 };
  return clampBox({ x: p.x, y: p.y, w: FLOAT.defaultW }, h, a);
}

/** The snap point the box is close enough to, or null. */
export function nearestAnchor(box: Box, h: number, a: Area): Anchor | null {
  let best: Anchor | null = null;
  let bestDistance = Infinity;
  for (const p of anchors(box.w, h, a)) {
    const d = Math.hypot(p.x - box.x, p.y - box.y);
    if (d <= FLOAT.snap && d < bestDistance) {
      best = p;
      bestDistance = d;
    }
  }
  return best;
}

/** Drops the box on a snap point when it is near one; otherwise it stays where it was left. */
export function snapBox(box: Box, h: number, a: Area): Box {
  const p = nearestAnchor(box, h, a);
  return p ? { w: box.w, x: p.x, y: p.y } : box;
}

/** Resizing from the left or right side: the opposite side stays where it is. */
export function resizeSide(start: Box, side: 'left' | 'right', dx: number): Box {
  const w = clamp(side === 'right' ? start.w + dx : start.w - dx, FLOAT.minW, FLOAT.maxW);
  return { w, x: side === 'right' ? start.x : start.x + start.w - w, y: start.y };
}

/**
 * The window edge the panel sits closest to. A hidden panel leaves its open tab on that edge:
 * the bottom points keep it at the bottom, the side points on their side, the top corners at the top.
 */
export function edgeOf(box: Box, h: number, a: Area): Edge {
  const gaps: [Edge, number][] = [
    ['bottom', a.vh - (box.y + h)],
    ['top', box.y - a.top],
    ['left', box.x],
    ['right', a.vw - (box.x + box.w)],
  ];
  return gaps.reduce((best, g) => (g[1] < best[1] ? g : best))[0];
}
