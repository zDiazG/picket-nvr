/**
 * Whether the camera page's side panel (Clips, PTZ, Details) is open. The choice stays in this
 * browser, one entry per user, like the side menu choice: the hub's per-user settings have no field
 * for it. With no choice yet the panel opens only where the picture keeps its width: from 1280 px.
 * A stored choice always wins.
 */
const key = (userId: string) => `picket.camera.side.${userId}`;

/** The narrowest window that opens the panel without a choice; below it the picture takes the width. */
export const SIDE_PANEL_OPEN_MIN_PX = 1280;

export function readSidePanel(userId: string): boolean {
  try {
    const stored = localStorage.getItem(key(userId));
    if (stored === 'open') return true;
    if (stored === 'closed') return false;
  } catch {
    // Storage is blocked: the width decides, as it does with no stored choice.
  }
  return typeof window === 'undefined' || !window.matchMedia ? true : window.matchMedia(`(min-width: ${SIDE_PANEL_OPEN_MIN_PX}px)`).matches;
}

export function writeSidePanel(userId: string, open: boolean): void {
  try {
    localStorage.setItem(key(userId), open ? 'open' : 'closed');
  } catch {
    // Storage is blocked: the panel keeps this page's choice until it reloads.
  }
}
