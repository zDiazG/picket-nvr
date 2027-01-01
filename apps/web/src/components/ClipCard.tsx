import { Link } from 'react-router-dom';
import { clipDetail, clipHeading, clipTitle, type ClipItem } from '../lib/clips.ts';
import { useT } from '../i18n/index.ts';
import { ClipIcon } from './ClipIcon.tsx';
import { Thumb } from './Thumb.tsx';
import { HlsPlayer } from './HlsPlayer.tsx';
import { Icon } from './Icon.tsx';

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
  const title = clipTitle(clip, cameraName, timeZone);
  const detail = clipDetail(clip);
  const continuous = clip.kind === 'continuous';
  const lengthText = continuous
    ? `${Math.max(1, Math.round((clip.coveredMs ?? 0) / 60_000))} min`
    : clip.endMs !== null ? `${Math.max(1, Math.round((clip.endMs - clip.startMs) / 1000))}s` : null;
  return (
    <article
      data-kind={clip.kind}
      className={`overflow-hidden rounded-card border bg-panel transition-colors hover:border-accent/60 ${continuous ? 'border-line border-l-4 border-l-cont' : 'border-line'}`}
    >
      <div className="relative aspect-video">
        {active && clip.playUrl && clip.playsAs === 'hls' ? (
          <HlsPlayer src={clip.playUrl} controls className="absolute inset-0 h-full w-full bg-black" />
        ) : active && clip.playUrl ? (
          <video className="absolute inset-0 h-full w-full bg-black" src={clip.playUrl} controls autoPlay playsInline preload="metadata" aria-label={heading} />
        ) : clip.playUrl ? (
          <Thumb url={clip.thumbUrl ?? clip.playUrl} className="absolute inset-0 h-full w-full">
            <button type="button" onClick={onToggle} className="group absolute inset-0 grid place-items-center text-white" aria-label={t('clip.playAria', { heading })}>
              <span className="grid h-12 w-12 place-items-center rounded-full bg-black/45 ring-1 ring-white/50 backdrop-blur-sm transition-transform duration-150 group-hover:scale-110 group-hover:bg-black/60">
                <Icon name="play" size={24} fill />
              </span>
            </button>
            {continuous && (
              <span className="pointer-events-none absolute left-2 top-2 inline-flex items-center gap-1 rounded-control bg-cont px-1.5 py-0.5 text-1 font-semibold text-on-status" data-testid="badge-247">
                <Icon name="dot" size={16} fill />
                {t('clip.continuousSd')}
              </span>
            )}
            {lengthText && (
              <span className="pointer-events-none absolute bottom-2 right-2 rounded-control bg-black/60 px-1.5 py-0.5 text-xs tabular-nums text-white">
                {lengthText}
              </span>
            )}
          </Thumb>
        ) : (
          <div className="absolute inset-0 grid place-items-center bg-panel2 px-3 text-center text-xs text-muted">{clip.footageAvailable ? <ClipIcon kind={clip.kind} label={clip.label} size={24} /> : t('clip.expired')}</div>
        )}
      </div>
      <div className="flex items-start gap-2 px-3 py-2">
        <ClipIcon kind={clip.kind} label={clip.label} size={16} />
        <div className="min-w-0 flex-1">
          <p className="font-medium" title={heading}>
            <span className="block truncate">{title.name}</span>
            <span className="block break-words">{title.when}</span>
          </p>
          <p className="truncate text-xs text-muted">{detail}</p>
        </div>
        {continuous && (
          <Link
            className="btn hit btn-sm !px-2 text-xs"
            to={`/camera/${encodeURIComponent(clip.cameraId)}?at=${encodeURIComponent(new Date(clip.startMs).toISOString())}`}
            aria-label={t('clip.timelineAria', { heading })}
          >
            {t('clip.timeline')}
          </Link>
        )}
        {clip.downloadUrl && (
          <a className="btn hit btn-sm !px-2 text-xs" href={clip.downloadUrl} download aria-label={t('clip.downloadAria', { heading })}>
            {t('clip.download')}
          </a>
        )}
      </div>
    </article>
  );
}
