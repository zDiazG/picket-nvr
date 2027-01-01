import { useT } from '../i18n/index.ts';
interface Props {
  /** The clip file, the main stream (full HD). */
  src: string;
  /** Where the clip starts in wall-clock time, and the moment to start playing from. */
  start: number;
  at: number;
  mediaRef: (el: HTMLVideoElement | null) => void;
  /** Wall-clock position as the clip plays. */
  onTime: (ms: number) => void;
  onFailure: () => void;
  className?: string;
}

/**
 * Plays one clip file in place of the recording, with the browser's own controls (volume,
 * playback, full screen). A timeline marker or a recent clip plays the clip itself, so a
 * full-HD clip with its sound is never replaced by the sub-stream archive of the same minute.
 */
export function ClipPlayer({ src, start, at, mediaRef, onTime, onFailure, className }: Props) {
  const tr = useT();
  return (
    <video
      ref={mediaRef}
      src={src}
      className={`bg-black ${className ?? ''}`}
      controls
      autoPlay
      playsInline
      preload="auto"
      aria-label={tr('clip.label')}
      onLoadedMetadata={(e) => {
        e.currentTarget.currentTime = Math.max(0, (at - start) / 1000);
      }}
      onTimeUpdate={(e) => onTime(start + e.currentTarget.currentTime * 1000)}
      onError={onFailure}
    />
  );
}
