/**
 * Where a docked pad sits on a narrow screen: at the right edge, in the centre, or at the left edge. The choice
 * stays in this browser, one entry per user, like the side panel. With no choice the pad starts at the right
 * edge, or in the centre when the space it has is too narrow for the pad and the slot beside it.
 */
export const DOCK_SIDES = ['right', 'centre', 'left'] as const;
export type DockSide = (typeof DOCK_SIDES)[number];

/**
 * The free width below which a docked pad starts in the centre. Measured under the pad's box: 300 px at a 360 px
 * screen, 315 px at 375 and 330 px at 390. 310 starts 360 px screens in the centre and 375 px and wider on the right.
 */
export const DOCK_NARROW_PX = 310;

const key = (userId: string) => `picket.ptz.dock.${userId}`;

export function isDockSide(value: unknown): value is DockSide {
  return value === 'right' || value === 'centre' || value === 'left';
}

/** The next position when the toggle is pressed: right, then centre, then left, then right again. */
export function nextDockSide(side: DockSide): DockSide {
  if (side === 'right') return 'centre';
  if (side === 'centre') return 'left';
  return 'right';
}

/** The position with no stored choice. */
export function defaultDockSide(narrow: boolean): DockSide {
  return narrow ? 'centre' : 'right';
}

/** The position in force: the stored choice, or the default for the width. */
export function effectiveDockSide(stored: DockSide | null, narrow: boolean): DockSide {
  return stored ?? defaultDockSide(narrow);
}

/** The stored choice of this user, or null when there is none, it is not a position, or storage is blocked. */
export function readDockSide(userId: string, storage: Storage | null = safeStorage()): DockSide | null {
  try {
    const raw = storage?.getItem(key(userId));
    if (raw === null || raw === undefined) return null;
    const value: unknown = JSON.parse(raw);
    return isDockSide(value) ? value : null;
  } catch {
    return null;
  }
}

/** Stored as JSON, like the other preferences in this browser. */
export function writeDockSide(userId: string, side: DockSide, storage: Storage | null = safeStorage()): void {
  try {
    storage?.setItem(key(userId), JSON.stringify(side));
  } catch {
    // Storage is blocked: the pad keeps this page's position until it reloads.
  }
}

function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
