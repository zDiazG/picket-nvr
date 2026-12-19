import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { createPortal } from 'react-dom';
import { putMyAvatar } from '../api/client.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { useModal } from '../hooks/useModal.ts';
import { useT } from '../i18n/index.ts';
import { markAvatarChanged } from '../lib/avatar-picture.ts';
import { MAX_ZOOM, MIN_ZOOM, VIEW, panCrop, sourceSquare, startCrop, viewRect, zoomCrop, type Crop, type Picture } from '../lib/avatar-crop.ts';

/** The saved picture: a square of this many pixels, encoded as WebP (JPEG when the browser cannot write WebP). */
export const OUT = 256;
/** The hub refuses a picture above this size. */
export const MAX_BYTES = 256 * 1024;
const ENCODINGS: readonly [string, number][] = [
  ['image/webp', 0.9],
  ['image/webp', 0.75],
  ['image/jpeg', 0.9],
  ['image/jpeg', 0.75],
];

const dist = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.hypot(a.x - b.x, a.y - b.y);

/** Draws the square the crop selects and encodes it. Throws when no encoding fits the hub's size limit. */
export async function encodePicture(source: ImageBitmap, crop: Crop): Promise<Blob> {
  const canvas = document.createElement('canvas');
  canvas.width = OUT;
  canvas.height = OUT;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('no 2d context');
  const picture: Picture = { w: source.width, h: source.height };
  const sq = sourceSquare(picture, crop);
  ctx.drawImage(source, sq.left, sq.top, sq.side, sq.side, 0, 0, OUT, OUT);
  for (const [type, quality] of ENCODINGS) {
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, quality));
    // A browser that cannot write the type returns another one (PNG): that is not used.
    if (blob && blob.type === type && blob.size <= MAX_BYTES) return blob;
  }
  throw new Error('the picture does not fit in 256 KB');
}

/**
 * Crops an uploaded picture to the square the avatar shows. The picture is decoded and cropped in this browser:
 * only the cropped square is sent. Drag (or pinch) to move and zoom; the arrow keys move the picture, and + and -
 * zoom it; the slider zooms too.
 */
export function AvatarCrop({ source, onClose }: { source: ImageBitmap; onClose: () => void }) {
  const t = useT();
  const { storeUserSettings } = useAppearance();
  const picture = useMemo<Picture>(() => ({ w: source.width, h: source.height }), [source]);
  const [crop, setCrop] = useState<Crop>(startCrop);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const titleId = useId();
  const canvas = useRef<HTMLCanvasElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ dist: number; zoom: number } | null>(null);
  const onKeyDown = useModal(panel, canvas, onClose);

  // The view is drawn again whenever the crop moves.
  useEffect(() => {
    const ctx = canvas.current?.getContext('2d');
    if (!ctx) return;
    const r = viewRect(picture, crop);
    ctx.fillStyle = '#111';
    ctx.fillRect(0, 0, VIEW, VIEW);
    ctx.drawImage(source, r.x, r.y, r.w, r.h);
  }, [source, picture, crop]);

  function onPointerDown(e: ReactPointerEvent<HTMLCanvasElement>) {
    e.currentTarget.setPointerCapture(e.pointerId);
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const [a, b] = [...pointers.current.values()];
    if (pointers.current.size === 2 && a && b) pinch.current = { dist: dist(a, b), zoom: crop.zoom };
  }

  function onPointerMove(e: ReactPointerEvent<HTMLCanvasElement>) {
    const prev = pointers.current.get(e.pointerId);
    if (!prev) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const p = pinch.current;
    if (pointers.current.size >= 2 && p) {
      const [a, b] = [...pointers.current.values()];
      if (!a || !b || p.dist <= 0) return;
      const zoom = p.zoom * (dist(a, b) / p.dist);
      setCrop((c) => zoomCrop(c, picture, zoom));
    } else if (pointers.current.size === 1) {
      setCrop((c) => panCrop(c, picture, e.clientX - prev.x, e.clientY - prev.y));
    }
  }

  function onPointerEnd(e: ReactPointerEvent<HTMLCanvasElement>) {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size < 2) pinch.current = null;
  }

  function onCanvasKey(e: ReactKeyboardEvent<HTMLCanvasElement>) {
    const step = e.shiftKey ? 16 : 4;
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
    };
    const move = moves[e.key];
    if (move) {
      e.preventDefault();
      setCrop((c) => panCrop(c, picture, move[0], move[1]));
    } else if (e.key === '+' || e.key === '=') {
      e.preventDefault();
      setCrop((c) => zoomCrop(c, picture, c.zoom + 0.25));
    } else if (e.key === '-') {
      e.preventDefault();
      setCrop((c) => zoomCrop(c, picture, c.zoom - 0.25));
    }
  }

  async function save() {
    setBusy(true);
    setFailed(null);
    try {
      const blob = await encodePicture(source, crop);
      const doc = await putMyAvatar(blob);
      storeUserSettings(doc);
      markAvatarChanged();
      onClose();
    } catch {
      setBusy(false);
      setFailed(t('avatar.saveFailed'));
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/50 sm:items-center sm:p-4" onKeyDown={onKeyDown}>
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="stack-3 max-h-[100dvh] w-full overflow-y-auto rounded-t-card border-t border-line bg-panel p-4 pb-[calc(1rem+env(safe-area-inset-bottom))] shadow-overlay sm:max-w-md sm:rounded-card sm:border"
      >
        <h2 id={titleId} className="text-base font-semibold">{t('avatar.cropTitle')}</h2>
        <p className="text-sm text-muted">{t('avatar.cropHint')}</p>
        <div className="flex justify-center">
          <canvas
            ref={canvas}
            width={VIEW}
            height={VIEW}
            tabIndex={0}
            role="img"
            aria-label={t('avatar.cropArea')}
            className="aspect-square w-[min(16rem,70vw)] touch-none cursor-move rounded-full border border-line bg-black outline-none focus-visible:ring-2 focus-visible:ring-accent"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerEnd}
            onPointerCancel={onPointerEnd}
            onKeyDown={onCanvasKey}
          />
        </div>
        <label className="flex items-center gap-3 text-sm">
          <span className="shrink-0">{t('avatar.zoom')}</span>
          <input
            type="range"
            className="h-11 w-full"
            min={MIN_ZOOM}
            max={MAX_ZOOM}
            step={0.01}
            value={crop.zoom}
            onChange={(e) => {
              const zoom = Number(e.target.value);
              setCrop((c) => zoomCrop(c, picture, zoom));
            }}
          />
        </label>
        {failed && <p role="alert" className="text-xs text-danger">{failed}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn min-h-11 sm:min-h-0" onClick={onClose} disabled={busy}>
            {t('avatar.cancel')}
          </button>
          <button type="button" className="btn btn-primary min-h-11 sm:min-h-0" onClick={() => void save()} disabled={busy}>
            {busy ? t('avatar.saving') : t('avatar.save')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
