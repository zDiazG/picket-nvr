import type { Camera } from '../api/types.ts';
import { usePtz } from '../hooks/usePtz.ts';
import { PtzView } from './PtzView.tsx';

export { canMove, describePtzError } from '../hooks/usePtz.ts';

/**
 * Pan, tilt and zoom for one camera. A press moves the camera for a short fixed time and the
 * camera stops by itself. By default the pad floats over the page and hides when left alone
 * (sooner when it was not used), leaving a tab on the nearest window edge; it can be kept open
 * or docked under the timeline. These choices stay on this device. Keys: Shift with the arrow
 * keys pans and tilts, Shift with Page Up and Page Down zooms; a key press also shows the pad.
 *
 * `inPanel` marks a tab that holds the pad (the workspace side panel): `active` says whether that
 * tab is showing. Choosing the tab brings a floating pad back, and a floating pad leaves a note
 * and a Dock button in the tab, so the tab is never empty.
 */
export function PtzControl({ camera, active = false, inPanel = false }: { camera: Camera; active?: boolean; inPanel?: boolean }) {
  return <PtzView {...usePtz(camera)} active={active} inPanel={inPanel} />;
}
