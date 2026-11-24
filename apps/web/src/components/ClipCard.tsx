import { clipDetail, clipHeading, type ClipItem } from '../lib/clips.ts';
import { useT } from '../i18n/index.ts';
import { ClipIcon } from './ClipIcon.tsx';
import { Thumb } from './Thumb.tsx';

interface Props {
  clip: ClipItem;
  cameraName: string;
  timeZone: string;
  /** Plays in the card; only one card at a time is active, which the page decides. */
  active: boolean;
  onToggle: () => void;
}

/**
 * One clip file as a card: its still picture with a play mark, the heading in the project's
 * format and the detail line. The picture is taken when the card scrolls into view; the player
 * opens only on Play, so a page of cards makes no video requests beyond the pictures.
 */
export function ClipCard({ clip, cameraName, timeZone, active, onToggle }: Props) {
  const t = useT();
  const heading = clipHeading(clip, cameraName, timeZone);
  const detail = clipDetail(clip);
  return (
    <article className="overflow-hidden rounded-lg border border-line bg-panel transition-colors hover:border-accent/60">
      <div className="relative aspect-video">
        {active && clip.playUrl ? (
          <video className="absolute inset-0 h-full w-full bg-black" src={clip.playUrl} controls autoPlay playsInline preload="metadata" aria-label={heading} />
        ) : clip.playUrl ? (
          <Thumb url={clip.playUrl} className="absolute inset-0 h-full w-full">
            <button type="button" onClick={onToggle} className="group absolute inset-0 grid place-items-center text-white" aria-label={t('clip.playAria', { heading })}>
              <span className="grid h-12 w-12 place-items-center rounded-full bg-black/45 ring-1 ring-white/50 backdrop-blur-sm transition-transform duration-150 group-hover:scale-110 group-hover:bg-black/60">
                <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="currentColor"><path d="M8 5l11 7-11 7z" /></svg>
              </span>
            </button>
            {clip.endMs !== null && (
              <span className="pointer-events-none absolute bottom-2 right-2 rounded bg-black/60 px-1.5 py-0.5 text-xs tabular-nums text-white">
                {Math.max(1, Math.round((clip.endMs - clip.startMs) / 1000))}s
              </span>
            )}
          </Thumb>
        ) : (
          <div className="absolute inset-0 grid place-items-center bg-[#070a0c] text-xs text-white/60">{t('clip.expired')}</div>
        )}
      </div>
      <div className="flex items-start gap-2 px-3 py-2">
        <ClipIcon kind={clip.kind} label={clip.label} size={16} />
        <div className="min-w-0 flex-1">
          <p className="line-clamp-2 break-words font-medium" title={heading}>{heading}</p>
          <p className="truncate text-xs text-muted">{detail}</p>
        </div>
        {clip.downloadUrl && (
          <a className="btn !min-h-7 !px-2 text-xs" href={clip.downloadUrl} download aria-label={t('clip.downloadAria', { heading })}>
            {t('clip.download')}
          </a>
        )}
      </div>
    </article>
  );
}
