import { useEffect, useState } from 'react';
import { FloatingBox } from './FloatingBox.tsx';
import { Unavailable } from './ResourceView.tsx';
import { useSignedInUserId } from '../auth.tsx';
import { useT, type MessageKey } from '../i18n/index.ts';
import { LABEL, type Dir, type PtzModel } from '../hooks/usePtz.ts';
import { DOCK_NARROW_PX, effectiveDockSide, nextDockSide, readDockSide, writeDockSide, type DockSide } from '../lib/ptz-dock.ts';
import { Icon, type IconName } from './Icon.tsx';

/**
 * The speed slider is off: some cameras move at one fixed speed per press. Turn it on
 * for a camera model that needs a chosen speed; the speed state in the hook already exists for it.
 */
const SPEED_CONTROL = false;

const ARROW: Record<Dir, IconName> = { up: 'arrow-up', down: 'arrow-down', left: 'arrow-left', right: 'arrow-right', in: 'zoom-in', out: 'zoom-out' };

/** The name of the position the toggle moves the docked pad to. */
const MOVE_TO: Record<DockSide, MessageKey> = { right: 'ptz.dockMoveRight', centre: 'ptz.dockMoveCentre', left: 'ptz.dockMoveLeft' };

/** The free width of a docked pad, measured by its box; true when it is narrower than DOCK_NARROW_PX. */
function useNarrow(el: HTMLElement | null): boolean {
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    if (!el || typeof ResizeObserver === 'undefined') return;
    // The observer reports the size once it starts, so nothing is set synchronously in this effect.
    const observer = new ResizeObserver(() => {
      const style = getComputedStyle(el);
      const free = el.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0);
      setNarrow(free < DOCK_NARROW_PX);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [el]);
  return narrow;
}

interface ViewProps {
  /** The tab that holds this pad is showing. */
  active?: boolean;
  /** The pad sits in a tab of the side panel, not in a tile or under the timeline. */
  inPanel?: boolean;
}

/** The pad, presets and notes of one camera. Floating or docked; the hook decides the state. */
export function PtzView({ active = false, inPanel = false, ...m }: PtzModel & ViewProps) {
  const tr = useT();
  const { camera, view, changeView, floating, canFloat, speed, setSpeed, unavailable, error, note, open, setOpen, setHeld, setUses, presetName, setPresetName, presetBusy, presets, canManage, press, halt, recall, savePreset, removePreset } = m;
  const onOpen = () => { setHeld(false); setUses(0); setOpen(true); };

  // The docked pad's position on narrow screens: the user's choice, else the default for the width.
  const userId = useSignedInUserId();
  const [section, setSection] = useState<HTMLElement | null>(null);
  const narrow = useNarrow(section);
  const [chosen, setChosen] = useState<{ userId: string; side: DockSide } | null>(null);
  const stored = chosen && chosen.userId === userId ? chosen.side : readDockSide(userId);
  const dockSide = effectiveDockSide(stored, narrow);
  const cycleDock = () => {
    const next = nextDockSide(dockSide);
    writeDockSide(userId, next);
    setChosen({ userId, side: next });
  };

  // Choosing the tab of a floating pad shows the pad again: a hidden pad would leave the tab empty.
  useEffect(() => {
    if (active && floating) {
      setHeld(false);
      setUses(0);
      setOpen(true);
    }
  }, [active, floating, setHeld, setUses, setOpen]);

  if (unavailable) return <Unavailable title={tr('ptz.title')} what={tr('ptz.unavailableWhat')} />;

  // A press starts on pointer down, which is a click's worth sooner than the click; Enter and Space still click.
  // A key is a square in the pad; the zoom keys are bars of the same height, so the two groups match.
  const pad = (d: Dir, bar = false) => (
    <button
      type="button"
      className={`btn hit w-full !p-0 ${bar ? 'h-11' : 'aspect-square btn-square'}`}
      aria-label={tr(LABEL[d])}
      title={tr('ptz.padTitle', { label: tr(LABEL[d]), key: d === 'in' ? 'Page Up' : d === 'out' ? 'Page Down' : tr('ptz.arrowKey') })}
      onPointerDown={(e) => e.button === 0 && press(d)}
      onClick={(e) => e.detail === 0 && press(d)}
    >
      <Icon name={ARROW[d]} size={20} />
    </button>
  );

  const tool = 'btn hit btn-xs !px-1.5 text-xs';
  const header = (
    <div className="flex items-center gap-1">
      <h2 className="mr-auto text-xs font-semibold uppercase tracking-wide text-muted">PTZ</h2>
      {!floating && (
        <button
          type="button"
          className="btn hit ptz-dock-toggle min-h-11 min-w-11 !px-0"
          aria-label={tr(MOVE_TO[nextDockSide(dockSide)])}
          title={tr(MOVE_TO[nextDockSide(dockSide)])}
          onClick={cycleDock}
        >
          <Icon name={nextDockSide(dockSide) === 'right' ? 'arrow-right' : 'arrow-left'} size={16} />
        </button>
      )}
      {floating && (
        <button
          type="button"
          className={`${tool} ${view.pinned ? '!text-accent' : ''}`}
          aria-pressed={view.pinned}
          aria-label={tr('ptz.keepOpen')}
          title={view.pinned ? tr('ptz.keptOpen') : tr('ptz.keepOpen')}
          onClick={() => changeView({ ...view, pinned: !view.pinned })}
        >
          <Icon name="pin" size={16} fill={view.pinned} />
        </button>
      )}
      {canFloat && (
        <button
          type="button"
          className={tool}
          aria-pressed={!floating}
          title={floating ? tr('ptz.dockTitle') : tr('ptz.floatTitle')}
          onClick={() => {
            changeView({ ...view, floating: !floating });
            setOpen(true);
          }}
        >
          {floating ? tr('ptz.dock') : tr('ptz.float')}
        </button>
      )}
      {floating && (
        <button type="button" className={tool} aria-label={tr('ptz.hide')} title={tr('ptz.hide')} onClick={() => { setOpen(false); setHeld(false); }}>
          <Icon name="minus" size={16} />
        </button>
      )}
    </div>
  );

  const body = (
    <>
      <div className={floating ? 'stack-2' : 'ptz-row flex flex-wrap items-start gap-4'} data-side={floating ? undefined : dockSide}>
        <div className={`stack-1 ${floating ? '' : 'ptz-pad w-36 shrink-0'}`}>
          <div className="grid grid-cols-3 gap-1" role="group" aria-label={tr('ptz.padGroup')}>
            <span />
            {pad('up')}
            <span />
            {pad('left')}
            <button type="button" className="btn hit aspect-square btn-square w-full !p-0" aria-label={tr('ptz.stop')} title={tr('ptz.stop')} onClick={halt}>
              <span aria-hidden="true" className="h-[22%] w-[22%] rounded-sm bg-current" />
            </button>
            {pad('right')}
            <span />
            {pad('down')}
            <span />
          </div>
          {camera.capabilities.zoom && (
            <div className="grid grid-cols-2 gap-1" role="group" aria-label={tr('ptz.zoom')}>
              {pad('out', true)}
              {pad('in', true)}
            </div>
          )}
        </div>

        {SPEED_CONTROL && (
          <div className="min-w-32 stack-1">
            <label className="block text-xs text-muted" htmlFor={`ptz-speed-${camera.id}`}>{tr('ptz.speed', { percent: Math.round(speed * 100) })}</label>
            <input
              id={`ptz-speed-${camera.id}`}
              type="range"
              min={0.1}
              max={1}
              step={0.1}
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
              className="w-full"
            />
          </div>
        )}

        {camera.capabilities.presets && (
          <div className={`stack-1 ${floating ? '' : 'ptz-presets min-w-0 flex-1'}`}>
            {presets.status === 'loading' && <p className="text-xs text-muted">{tr('ptz.presetsLoading')}</p>}
            {presets.status === 'unavailable' && <p className="text-xs text-muted" role="status">{tr('ptz.presetsUnavailable')}</p>}
            {presets.status === 'forbidden' && <p className="text-xs text-muted">{tr('ptz.presetsForbidden')}</p>}
            {presets.status === 'error' && <p role="alert" className="text-xs text-danger">{presets.message}</p>}
            {presets.status === 'ready' &&
              (presets.data.length === 0 ? (
                <p className="text-xs text-muted">{tr('ptz.noPresets')}</p>
              ) : (
                <ul className="flex max-h-32 flex-wrap gap-x-2 gap-y-1.5 overflow-y-auto" aria-label={tr('ptz.presetsAria')}>
                  {presets.data.map((p) => (
                    <li key={p.id} className="flex items-center gap-0.5">
                      <button type="button" className="btn hit btn-sm !px-2 text-xs" onClick={() => void recall(p)}>{p.name || p.id}</button>
                      {canManage && (
                        <button
                          type="button"
                          className="btn hit btn-sm !px-1.5 text-xs"
                          aria-label={tr('ptz.deletePresetNamed', { name: p.name || p.id })}
                          title={tr('ptz.deletePreset')}
                          disabled={presetBusy}
                          onClick={() => void removePreset(p)}
                        >
                          {tr('common.delete')}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              ))}
            {canManage && (
              <form className="flex max-w-sm flex-wrap items-center gap-1.5" aria-label={tr('ptz.savePosition')} onSubmit={(e) => void savePreset(e)}>
                <label className="sr-only" htmlFor={`ptz-preset-name-${camera.id}`}>{tr('ptz.presetName')}</label>
                <input
                  id={`ptz-preset-name-${camera.id}`}
                  className="field hit field-sm min-w-0 flex-1 !py-0.5 text-xs"
                  value={presetName}
                  maxLength={100}
                  placeholder={tr('ptz.presetName')}
                  autoComplete="off"
                  onChange={(e) => setPresetName(e.target.value)}
                />
                <button type="submit" className="btn hit btn-sm !px-2 text-xs" disabled={presetBusy || presetName.trim() === ''}>
                  {tr('ptz.savePosition')}
                </button>
              </form>
            )}
          </div>
        )}
      </div>

      <div aria-live="polite" className={floating ? '' : 'text-center'}>
        {note && <p className="text-xs text-muted">{note}</p>}
        {error && <p role="alert" className="text-xs text-danger">{error}</p>}
      </div>
    </>
  );

  if (floating) {
    return (
      <>
        {inPanel && (
          <div className="stack-2 text-sm text-muted">
            <p>{tr('ptz.floatingHere')}</p>
            <div className="flex flex-wrap gap-2">
              {!open && (
                <button type="button" className="btn btn-sm" onClick={onOpen}>
                  {tr('ptz.showPad')}
                </button>
              )}
              <button type="button" className="btn btn-sm" title={tr('ptz.dockTitle')} onClick={() => changeView({ ...view, floating: false })}>
                {tr('ptz.dock')}
              </button>
            </div>
          </div>
        )}
        <FloatingBox
          label={tr('ptz.title')}
          tab="PTZ"
          box={view.box}
          onCommit={(box) => changeView({ ...view, box })}
          header={header}
          open={open}
          onOpen={onOpen}
          onHold={setHeld}
        >
          {body}
        </FloatingBox>
      </>
    );
  }
  return (
    <section ref={setSection} className="stack-2 rounded-card border border-line bg-panel p-2" aria-label={tr('ptz.title')}>
      {header}
      {body}
    </section>
  );
}
