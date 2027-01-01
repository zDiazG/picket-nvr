import { RecentClips } from '../components/RecentClips.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';

type Props = Pick<CameraPageModel, 'id' | 'recentClips' | 'camera' | 'timeZone' | 'play'>;

/** Recent clips of the week. */
export function ClipsPanel({ id, recentClips, camera, timeZone, play }: Props) {
  return <RecentClips cameraId={id} clips={recentClips} cameraName={camera?.name ?? id} timeZone={timeZone} onPlay={play} />;
}
