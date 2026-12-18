/**
 * Whether the camera page's side panel (Clips, PTZ, Details) is open. The choice stays in this
 * browser, one entry per user, like the side menu choice: the hub's per-user settings have no field
 * for it. Open is the default; only a stored "closed" collapses the panel.
 */
const key = (userId: string) => `picket.camera.side.${userId}`;

export function readSidePanel(userId: string): boolean {
  try {
    return localStorage.getItem(key(userId)) !== 'closed';
  } catch {
    return true;
  }
}

export function writeSidePanel(userId: string, open: boolean): void {
  try {
    localStorage.setItem(key(userId), open ? 'open' : 'closed');
  } catch {
    // Storage is blocked: the panel keeps this page's choice until it reloads.
  }
}
