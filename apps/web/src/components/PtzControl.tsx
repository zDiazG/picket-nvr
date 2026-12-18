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
 */
export function PtzControl({ camera }: { camera: Camera }) {
  return <PtzView {...usePtz(camera)} />;
}
