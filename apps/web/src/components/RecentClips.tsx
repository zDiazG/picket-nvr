import { useState } from 'react';
import { Link } from 'react-router-dom';
import { clipDetail, clipHeading, useClips, type ClipItem, type ClipKind } from '../lib/clips.ts';
import { MiniSelect } from './MiniSelect.tsx';
import { Thumb } from './Thumb.tsx';
import { Unavailable } from './ResourceView.tsx';

const SHOWN = 6;

function ClipRow({ clip, cameraName, timeZone, onPlay, open, onToggle }: {
  clip: ClipItem; cameraName: string; timeZone: string; onPlay: (ms: number) => void; open: boolean; onToggle: () => void;
}) {
  const heading = clipHeading(clip, cameraName, timeZone);
  return (
    <li className="border-t border-line first:border-t-0">
      <div className="flex items-center gap-3 px-3 py-2">
        {clip.playUrl ? (
          <Thumb url={clip.playUrl} className="h-[4.5rem] w-32 shrink-0 rounded">
            {clip.endMs !== null && (
              <span className="pointer-events-none absolute bottom-1 right-1 rounded bg-black/60 px-1 text-[10px] tabular-nums text-white">
                {Math.max(1, Math.round((clip.endMs - clip.startMs) / 1000))}s
              </span>
            )}
          </Thumb>
        ) : (
          <div className="grid h-[4.5rem] w-32 shrink-0 place-items-center rounded bg-[#070a0c] text-[11px] text-white/60">Expired</div>
        )}
        <div className="min-w-0 flex-1">
          <p className="truncate font-medium" title={heading}>{heading}</p>
          <p className="truncate text-xs text-muted">{clipDetail(clip)}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {clip.footageAvailable && (clip.playUrl ? (
            <button type="button" className="btn !min-h-8" onClick={onToggle} aria-expanded={open} aria-label={`${open ? 'Close' : 'Play'} ${heading}`}>
              {open ? 'Close' : 'Play'}
            </button>
          ) : (
            <button type="button" className="btn !min-h-8" onClick={() => onPlay(clip.startMs)} aria-label={`Play ${heading}`}>
              Play
            </button>
          ))}
          {clip.downloadUrl && (
            <a className="btn !min-h-8" href={clip.downloadUrl} download aria-label={`Download ${heading}`}>
              Download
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
 * place. The Media page lists them across cameras with filters.
 */
export function RecentClips({ cameraId, cameraName, timeZone, onPlay }: { cameraId: string; cameraName: string; timeZone: string; onPlay: (ms: number) => void }) {
  const clips = useClips(cameraId, null, 60_000);
  const [kind, setKind] = useState<'all' | ClipKind>('all');
  const [openId, setOpenId] = useState<string | null>(null);

  let body;
  switch (clips.status) {
    case 'loading':
      body = <p className="text-muted">Loading</p>;
      break;
    case 'unavailable':
      body = <Unavailable title="clips and events" what="list the latest manual, scheduled and motion clips of this camera." />;
      break;
    case 'forbidden':
      body = <p className="text-muted">Your account may not see the clips of this camera.</p>;
      break;
    case 'error':
      body = <p role="alert" className="text-danger">{clips.message}</p>;
      break;
    case 'ready': {
      const all = clips.data;
      const list = all.filter((c) => kind === 'all' || c.kind === kind);
      body =
        all.length === 0 ? (
          <p className="text-muted">No clips or events yet.</p>
        ) : (
          <>
            <ul className="overflow-hidden rounded-lg border border-line" aria-label="Clips">
              {list.slice(0, SHOWN).map((c) => (
                <ClipRow key={c.id} clip={c} cameraName={cameraName} timeZone={timeZone} onPlay={onPlay} open={openId === c.id} onToggle={() => setOpenId(openId === c.id ? null : c.id)} />
              ))}
            </ul>
            {list.length === 0 && <p className="mt-2 text-muted">None of this kind.</p>}
            {list.length > SHOWN && <p className="mt-2 text-xs text-muted">Showing the newest {SHOWN} of {list.length}.</p>}
          </>
        );
      break;
    }
  }

  return (
    <section className="space-y-2 rounded-lg border border-line bg-panel p-3" aria-label="Recent clips">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-auto text-xs font-semibold uppercase tracking-wide text-muted">Recent clips</h2>
        <Link to={`/media?camera=${encodeURIComponent(cameraId)}`} className="text-accent hover:underline">All media</Link>
        {clips.status === 'ready' && clips.data.length > 0 && (
          <label className="flex items-center gap-1 text-muted">
            Show
            <MiniSelect value={kind} onChange={(e) => setKind(e.target.value as 'all' | ClipKind)}>
              <option value="all">All</option>
              <option value="manual">Manual</option>
              <option value="motion">Motion</option>
              <option value="scheduled">Scheduled</option>
            </MiniSelect>
          </label>
        )}
      </div>
      {body}
    </section>
  );
}
