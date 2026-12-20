import { useEffect, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from 'react';
import { t } from '../i18n/index.ts';
import { anchors, clampBox, defaultBox, edgeOf, floatHeightCap, nearestAnchor, resizeSide, snapBox, type Area, type Box, type Edge, type Frame } from '../lib/float.ts';
import { Icon, type IconName } from './Icon.tsx';

interface Props {
  /** Where the panel was left. Null: the middle of the bottom of the page at the default width. */
  box: Box | null;
  onCommit: (box: Box) => void;
  /** The drag handle, drawn at the top of the panel. Buttons inside it keep working. */
  header: ReactNode;
  children: ReactNode;
  label: string;
  /** False hides the panel and leaves a small tab on the window edge it sat closest to. */
  open: boolean;
  onOpen: () => void;
  /** The pointer is over the panel or focus is inside it; a caller that hides the panel waits. */
  onHold?: (held: boolean) => void;
  /** Short text on the tab of a closed panel. */
  tab: string;
}

type Drag = { kind: 'move' | 'left' | 'right'; startX: number; startY: number; from: Box };

const sameFrame = (a: Frame | null | undefined, b: Frame | null | undefined) =>
  a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.right === b.right && a.bottom === b.bottom);

/**
 * The page area beside the side menu and under the top bar. It follows the window, the menu and the
 * picture of the camera page (the element marked `data-video-frame`), so a default position stays on it.
 */
function useArea(): Area {
  const read = (): Area => {
    const r = document.querySelector('[data-video-frame]')?.getBoundingClientRect();
    return {
      left: Math.max(0, document.querySelector('main')?.getBoundingClientRect().left ?? 0),
      top: Math.max(0, document.querySelector('header')?.getBoundingClientRect().bottom ?? 0),
      vw: window.innerWidth,
      vh: window.innerHeight,
      frame: r && r.width > 0 ? { left: r.left, top: r.top, right: r.right, bottom: r.bottom } : null,
    };
  };
  const [area, setArea] = useState(read);
  useEffect(() => {
    const update = () =>
      setArea((old) => {
        const next = read();
        return next.left === old.left && next.top === old.top && next.vw === old.vw && next.vh === old.vh && sameFrame(next.frame, old.frame) ? old : next;
      });
    window.addEventListener('resize', update);
    const watched = [document.querySelector('main'), document.querySelector('[data-video-frame]')].filter((el): el is Element => el !== null);
    const watch = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(update) : null;
    for (const el of watched) watch?.observe(el);
    return () => {
      window.removeEventListener('resize', update);
      watch?.disconnect();
    };
  }, []);
  return area;
}

const AWAY: Record<Edge, string> = { bottom: 'translate-y-3', top: '-translate-y-3', left: '-translate-x-3', right: 'translate-x-3' };
const CHEVRON: Record<Edge, IconName> = { bottom: 'chevron-up', top: 'chevron-down', left: 'chevron-right', right: 'chevron-left' };

/**
 * A panel that floats over the page. It moves freely by its header and drops on a snap point
 * when released close to one. Its left and right sides resize it between a smallest and a
 * largest width, and what is inside follows the width. Closed, it fades toward its nearest
 * window edge and a tab on that edge brings it back. Nothing listens while it is not dragged.
 */
export function FloatingBox({ box, onCommit, header, children, label, open, onOpen, onHold, tab }: Props) {
  const ref = useRef<HTMLElement>(null);
  const drag = useRef<Drag | null>(null);
  const [live, setLive] = useState<Box | null>(null);
  const [mode, setMode] = useState<Drag['kind'] | null>(null);
  const area = useArea();
  const [h, setH] = useState(160);   // measured below; the panel's height follows its width

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const watch = new ResizeObserver(() => setH(el.offsetHeight));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);

  const shown = live ?? (box ? clampBox(box, h, area) : defaultBox(h, area));
  // A pad that was never moved starts inside the picture: it is capped there, and scrolls past that. A moved pad keeps its size.
  const cap = box ? undefined : floatHeightCap(area.frame);
  const defaultCap: CSSProperties = cap === undefined ? {} : { maxHeight: cap, overflowY: 'auto' };

  const begin = (e: PointerEvent<HTMLElement>, kind: Drag['kind']) => {
    if (e.button !== 0 || (kind === 'move' && (e.target as HTMLElement).closest('button, input, select, a'))) return;
    const rect = ref.current?.getBoundingClientRect();
    if (!rect) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    drag.current = { kind, startX: e.clientX, startY: e.clientY, from: { x: rect.left, y: rect.top, w: rect.width } };
    setLive(drag.current.from);
    setMode(kind);
  };

  const move = (e: PointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.startX;
    const dy = e.clientY - d.startY;
    const next = d.kind === 'move' ? { ...d.from, x: d.from.x + dx, y: d.from.y + dy } : resizeSide(d.from, d.kind, dx);
    setLive(clampBox(next, h, area));
  };

  const end = () => {
    const d = drag.current;
    drag.current = null;
    setMode(null);
    if (!d || !live) return setLive(null);
    const final = d.kind === 'move' ? snapBox(live, h, area) : live;
    setLive(null);
    onCommit(clampBox(final, h, area));
  };

  const dragging = live !== null;
  const near = live && mode === 'move' ? nearestAnchor(live, h, area) : null;
  const edge = edgeOf(shown, h, area);
  const side = 'absolute inset-y-0 z-10 w-2 touch-none cursor-ew-resize';
  const cx = shown.x + shown.w / 2;
  const cy = shown.y + h / 2;
  const tabPlace: CSSProperties =
    edge === 'bottom' ? { left: cx, bottom: 0, transform: 'translateX(-50%)' }
      : edge === 'top' ? { left: cx, top: area.top, transform: 'translateX(-50%)' }
        : edge === 'left' ? { left: 0, top: cy, transform: 'translateY(-50%)' }
          : { right: 0, top: cy, transform: 'translateY(-50%)' };
  const tabShape = { bottom: 'rounded-t-lg border-b-0', top: 'rounded-b-lg border-t-0', left: 'rounded-r-lg border-l-0', right: 'rounded-l-lg border-r-0' }[edge];

  return (
    <>
      {live && mode === 'move' && (
        <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-30">
          {anchors(live.w, h, area).map((p) => (
            <div
              key={p.id}
              className={`absolute rounded-card border border-dashed transition-colors duration-150 ${near?.id === p.id ? 'border-accent bg-accent/15' : 'border-white/30'}`}
              style={{ left: p.x, top: p.y, width: live.w, height: h }}
            />
          ))}
        </div>
      )}
      <section
        ref={ref}
        aria-label={label}
        data-floating
        inert={!open}
        style={{ left: shown.x, top: shown.y, width: shown.w, ...defaultCap }}
        onPointerEnter={() => onHold?.(true)}
        onPointerLeave={() => onHold?.(false)}
        onFocus={() => onHold?.(true)}
        onBlur={(e) => !e.currentTarget.contains(e.relatedTarget as Node | null) && onHold?.(false)}
        className={`fixed z-40 select-none stack-2 rounded-card border border-line bg-panel p-2 shadow-overlay ${
          dragging ? '' : 'transition-[left,top,width,opacity,translate] duration-200'
        } ${open ? 'opacity-100' : `pointer-events-none opacity-0 ${AWAY[edge]}`}`}
      >
        <span aria-hidden="true" className={`${side} -left-1`} onPointerDown={(e) => begin(e, 'left')} onPointerMove={move} onPointerUp={end} onPointerCancel={end} />
        <span aria-hidden="true" className={`${side} -right-1`} onPointerDown={(e) => begin(e, 'right')} onPointerMove={move} onPointerUp={end} onPointerCancel={end} />
        <div className="cursor-move touch-none" onPointerDown={(e) => begin(e, 'move')} onPointerMove={move} onPointerUp={end} onPointerCancel={end}>
          {header}
        </div>
        {children}
      </section>
      {!open && (
        <div className="fixed z-40" style={tabPlace}>
          <button
            type="button"
            className={`reveal flex items-center gap-1 border border-line bg-panel/90 px-2 py-1 text-xs font-semibold text-muted shadow-pop backdrop-blur hover:text-fg ${tabShape} ${
              edge === 'left' || edge === 'right' ? 'flex-col' : ''
            }`}
            onClick={onOpen}
            aria-label={t('floating.show', { label: label.toLowerCase() })}
            title={t('floating.show', { label: label.toLowerCase() })}
          >
            <Icon name={CHEVRON[edge]} size={16} />
            <span className={edge === 'left' || edge === 'right' ? '[writing-mode:vertical-rl]' : ''}>{tab}</span>
          </button>
        </div>
      )}
    </>
  );
}
