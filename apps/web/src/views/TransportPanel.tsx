import { CaptureControl } from '../components/CaptureControl.tsx';
import { Transport } from '../components/Transport.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { formatClock, ymdOf } from '../lib/time.ts';

type Props = Pick<CameraPageModel, 'video' | 'camera' | 'archive' | 'positionMs' | 'playError' | 'timeZone' | 'stepSeconds' | 'setStepSeconds' | 'doJump' | 'goTo' | 'speed' | 'setSpeed' | 'goLive' | 'setRecording'>;

/** Transport controls and the playback status line, under the picture. */
export function TransportPanel({ video, camera, archive, positionMs, playError, timeZone, stepSeconds, setStepSeconds, doJump, goTo, speed, setSpeed, goLive, setRecording }: Props) {
  const tr = useT();
  return (
    <div className="border-t border-line" data-player-controls>
      <Transport
        video={video}
        live={!archive}
        badge={
          <span className={`rounded-control px-1.5 py-0.5 text-xs font-semibold ${archive ? 'bg-panel2 text-muted' : 'bg-danger text-on-status'}`}>
            {archive ? tr('camera.playback') : tr('camera.live')}
          </span>
        }
        stepSeconds={stepSeconds}
        onStepSeconds={setStepSeconds}
        onStep={(d) => doJump(d * stepSeconds)}
        onGoTo={goTo}
        speed={speed}
        onSpeed={setSpeed}
        onLive={goLive}
        extra={camera && <CaptureControl cameraId={camera.id} onActive={setRecording} />}
      />
      {((archive && positionMs !== null) || playError) && (
        <div className="flex flex-wrap items-center gap-2 px-3 pb-2 text-sm">
          {archive && positionMs !== null && (
            <span className="tabular-nums" data-testid="position-label">
              {ymdOf(positionMs, timeZone)} {formatClock(positionMs, timeZone)}
            </span>
          )}
          {playError && <span role="alert" className="text-danger">{playError}</span>}
        </div>
      )}
    </div>
  );
}
