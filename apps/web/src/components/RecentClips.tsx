import { useState } from 'react';
import { Link } from 'react-router-dom';
import { clipDetail, clipHeading, clipTitle, compactStamp, type ClipItem, type ClipKind } from '../lib/clips.ts';
import type { Resource } from '../lib/resource.ts';
import { useT } from '../i18n/index.ts';
import { MiniSelect } from './MiniSelect.tsx';
import { ClipIcon } from './ClipIcon.tsx';
import { Thumb } from './Thumb.tsx';
import { Unavailable } from './ResourceView.tsx';

const SHOWN = 6;

function ClipRow({ clip, cameraName, timeZone, onPlay, open, onToggle }: {
  clip: ClipItem; cameraName: string; timeZone: string; onPlay: (ms: number) => void; open: boolean; onToggle: () => void;
}) {
  const t = useT();
  const heading = clipHeading(clip, cameraName, timeZone);
  const title = clipTitle(clip, cameraName, timeZone);
  return (
    <li className="border-t border-line first:border-t-0">
      <div className="flex items-center gap-3 px-3 py-2">
        {clip.playUrl ? (
          <Thumb url={clip.playUrl} className="h-[4.5rem] w-32 shrink-0 rounded-control">
            {clip.endMs !== null && (
              <span className="pointer-events-none absolute bottom-1 right-1 rounded-control bg-black/60 px-1 text-1 tabular-nums text-white">
                {Math.max(1, Math.round((clip.endMs - clip.startMs) / 1000))}s
              </span>
            )}
          </Thumb>
        ) : (
          <div className="grid h-[4.5rem] w-32 shrink-0 place-items-center rounded-control bg-panel2 px-2 text-center text-1 text-muted">{clip.footageAvailable ? <ClipIcon kind={clip.kind} label={clip.label} size={24} /> : t('clip.expired')}</div>
        )}
        <div className="min-w-0 flex-1">
          <p className="font-medium" title={heading}>
            <span className="block truncate">{title.name}</span>
            <span className="block whitespace-nowrap text-sm tabular-nums">{compactStamp(clip.startMs, timeZone)}</span>
          </p>
          <p className="truncate text-xs text-muted">{clipDetail(clip)}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {clip.footageAvailable && (clip.playUrl ? (
            <button type="button" className="btn hit" onClick={onToggle} aria-expanded={open} aria-label={t(open ? 'recentClips.closeAria' : 'clip.playAria', { heading })}>
              {open ? t('recentClips.close') : t('recentClips.play')}
            </button>
          ) : (
            <button type="button" className="btn hit" onClick={() => onPlay(clip.startMs)} aria-label={t('clip.playAria', { heading })}>
              {t('recentClips.play')}
            </button>
          ))}
          {clip.downloadUrl && (
            <a className="btn hit" href={clip.downloadUrl} download aria-label={t('clip.downloadAria', { heading })}>
              {t('clip.download')}
            </a>
          )}
        </div>
      </div>
      {open && clip.playUrl && (
        <video className="reveal aspect-video w-full max-w-2xl bg-black" src={clip.playUrl} controls autoPlay playsInline preload="metadata" aria-label={heading} />
      )}
    </li>
  );
}

/**
 * The latest clips of one camera from the last week: manual clips (including exports),
 * scheduled clips and motion detections, with the clip files of the storage node playing in
 * place. The page loads them once for its timeline and passes them in. The Media page lists
 * them across cameras with filters.
 */
export function RecentClips({ cameraId, clips, cameraName, timeZone, onPlay }: {
  cameraId: string; clips: Resource<ClipItem[]>; cameraName: string; timeZone: string; onPlay: (ms: number) => void;
}) {
  const t = useT();
  const [kind, setKind] = useState<'all' | ClipKind>('all');
  const [openId, setOpenId] = useState<string | null>(null);

  let body;
  switch (clips.status) {
    case 'loading':
      body = <p className="text-muted">{t('common.loading')}</p>;
      break;
    case 'unavailable':
      body = <Unavailable title={t('recentClips.unavailableTitle')} what={t('recentClips.unavailableWhat')} />;
      break;
    case 'forbidden':
      body = <p className="text-muted">{t('recentClips.forbidden')}</p>;
      break;
    case 'error':
      body = <p role="alert" className="text-danger">{clips.message}</p>;
      break;
    case 'ready': {
      const all = clips.data;
      const list = all.filter((c) => kind === 'all' || c.kind === kind);
      body =
        all.length === 0 ? (
          <p className="text-muted">{t('recentClips.empty')}</p>
        ) : (
          <>
            <ul className="overflow-hidden rounded-card border border-line" aria-label={t('recentClips.listAria')}>
              {list.slice(0, SHOWN).map((c) => (
                <ClipRow key={c.id} clip={c} cameraName={cameraName} timeZone={timeZone} onPlay={onPlay} open={openId === c.id} onToggle={() => setOpenId(openId === c.id ? null : c.id)} />
              ))}
            </ul>
            {list.length === 0 && <p className="mt-2 text-muted">{t('recentClips.noneOfKind')}</p>}
            {list.length > SHOWN && <p className="mt-2 text-xs text-muted">{t('recentClips.showing', { shown: SHOWN, total: list.length })}</p>}
          </>
        );
      break;
    }
  }

  return (
    <section className="stack-2 rounded-card border border-line bg-panel p-3" aria-label={t('recentClips.sectionAria')}>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-auto text-xs font-semibold uppercase tracking-wide text-muted">{t('recentClips.title')}</h2>
        <Link to={`/media?camera=${encodeURIComponent(cameraId)}`} className="text-accent hover:underline">{t('recentClips.allMedia')}</Link>
        {clips.status === 'ready' && clips.data.length > 0 && (
          <label className="flex items-center gap-1 text-muted">
            {t('recentClips.show')}
            <MiniSelect value={kind} onChange={(e) => setKind(e.target.value as 'all' | ClipKind)}>
              <option value="all">{t('recentClips.kind.all')}</option>
              <option value="manual">{t('recentClips.kind.manual')}</option>
              <option value="motion">{t('recentClips.kind.motion')}</option>
              <option value="scheduled">{t('recentClips.kind.scheduled')}</option>
            </MiniSelect>
          </label>
        )}
      </div>
      {body}
    </section>
  );
}
