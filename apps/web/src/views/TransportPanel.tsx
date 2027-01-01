import { useNavigate } from 'react-router-dom';
import { CaptureControl } from '../components/CaptureControl.tsx';
import { Transport } from '../components/Transport.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { formatClock, formatUtc, nowMs, ymdOf } from '../lib/time.ts';

type Props = Pick<CameraPageModel, 'video' | 'camera' | 'archive' | 'positionMs' | 'playError' | 'timeZone' | 'stepSeconds' | 'setStepSeconds' | 'doJump' | 'goTo' | 'speed' | 'setSpeed' | 'goLive' | 'setRecording' | 'offlineShown'>;

/** Transport controls and the playback status line, under the picture. */
export function TransportPanel({ video, camera, archive, positionMs, playError, timeZone, stepSeconds, setStepSeconds, doJump, goTo, speed, setSpeed, goLive, setRecording, offlineShown }: Props) {
  const tr = useT();
  const navigate = useNavigate();
  return (
    <div className="border-t border-line" data-player-controls>
      <Transport
        video={video}
        live={!archive}
        // Offline with no frames: the live badge and the live-only controls do not claim a live picture.
        liveUnavailable={offlineShown}
        badge={
          offlineShown ? (
            <span data-testid="offline-badge" className="rounded-control bg-panel2 px-1.5 py-0.5 text-xs font-semibold text-danger">
              {tr('state.offline')}
            </span>
          ) : (
            <span data-testid={archive ? 'playback-badge' : 'live-badge'} className={`rounded-control px-1.5 py-0.5 text-xs font-semibold ${archive ? 'bg-panel2 text-muted' : 'bg-danger text-on-status'}`}>
              {archive ? tr('camera.playback') : tr('camera.live')}
            </span>
          )
        }
        stepSeconds={stepSeconds}
        onStepSeconds={setStepSeconds}
        onStep={(d) => doJump(d * stepSeconds)}
        onGoTo={goTo}
        speed={speed}
        onSpeed={setSpeed}
        onLive={goLive}
        extra={camera && (
          <>
            <CaptureControl cameraId={camera.id} onActive={setRecording} startDisabled={offlineShown} />
            {camera.actions.includes('review') && (
              <button type="button" className="btn btn-sm ml-2" title={tr('events.markTitle')}
                onClick={() => void navigate(`/events?camera=${encodeURIComponent(camera.id)}&at=${formatUtc(positionMs ?? archive?.fromMs ?? nowMs())}`)}>
                {tr('events.mark')}
              </button>
            )}
          </>
        )}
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
