import { ClipPlayer } from '../components/ClipPlayer.tsx';
import { HlsPlayer, type PlayerFailure } from '../components/HlsPlayer.tsx';
import { LiveView } from '../components/LiveView.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { t, useT } from '../i18n/index.ts';

export function failureText(f: PlayerFailure): string {
  if (f.stalled) return t('playback.stalled');
  if (f.httpStatus === 410) return t('playback.expired');
  if (f.httpStatus === 404) return t('playback.notFound');
  if (f.httpStatus === 403 || f.httpStatus === 401) return t('playback.forbidden');
  return t('playback.failed');
}

type Props = Pick<CameraPageModel, 'id' | 'clip' | 'archive' | 'src' | 'opening' | 'recording' | 'setVideo' | 'showPosition' | 'play' | 'setPlayError' | 'setLivePlaying' | 'offlineShown'>;

/** The picture: clip file, recording, or live, with the recording dot. */
export function CameraVideoPanel({ id, clip, archive, src, opening, recording, setVideo, showPosition, play, setPlayError, setLivePlaying, offlineShown }: Props) {
  const tr = useT();
  return (
    <div className="relative" data-video-frame>
      {clip ? (
        <ClipPlayer
          key={`${clip.url}@${clip.at}`}
          src={clip.url}
          start={clip.start}
          at={clip.at}
          mediaRef={setVideo}
          className="aspect-video w-full"
          onTime={showPosition}
          onFailure={() => setPlayError(t('playback.clipFailed'))}
        />
      ) : archive && src ? (
        <HlsPlayer
          key={src}
          src={src}
          audioId={id}
          controls={false}
          mediaRef={setVideo}
          className="aspect-video w-full"
          // The requested instant: the playlist starts at the segment that holds it, so the player seeks there.
          seekAt={archive.fromMs}
          // Wall clock from the playlist when it has it; otherwise playlist time, which skips gaps.
          onTime={(sec, wall) => showPosition(wall ?? archive.fromMs + sec * 1000)}
          onFailure={(f) => setPlayError(failureText(f))}
          // The run ended: the next audio run starts at its own playlist, from where this one stopped.
          onRunEnd={play}
        />
      ) : opening ? (
        <div className="aspect-video w-full bg-black" aria-hidden="true" />
      ) : (
        // While the offline overlay shows, the player's own message is hidden: one message, not two.
        <LiveView key={id} cameraId={id} className={offlineShown ? 'aspect-video w-full invisible' : 'aspect-video w-full'} mediaRef={setVideo} onPlaying={setLivePlaying} />
      )}
      {offlineShown && (
        <div role="status" className="absolute inset-0 z-10 flex items-center justify-center bg-black/75 px-4 text-center text-sm text-white">
          <p>{tr('camera.offlineOverlay')}</p>
        </div>
      )}
      {recording && <span className="rec-dot pointer-events-none absolute right-3 top-3" role="img" aria-label={tr('camera.recordingAria')} />}
    </div>
  );
}
