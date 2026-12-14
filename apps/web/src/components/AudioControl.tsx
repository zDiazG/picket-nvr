import { useT } from '../i18n/index.ts';
import { Icon } from './Icon.tsx';
interface Props {
  /** Sound is audible on this player. The slider shows only then. */
  on: boolean;
  /** The browser refused sound until a user gesture. The icon stays visible and offers to enable it. */
  blocked?: boolean;
  /** The pointer moved over the player a moment ago. */
  awake: boolean;
  /** This stretch has no audio: the control is shown, but cannot switch sound on. */
  silent?: boolean;
  volume: number;
  onToggle: () => void;
  onVolume: (volume: number) => void;
}


/**
 * Sound icon for a video player, drawn straight on the picture: a white outline with a faint
 * dark fill, no box. Muted, it stays dimly visible; on, it fades out when the pointer is idle
 * and comes back on hover. The button is a toggle (`aria-pressed` is the sound state). The
 * volume slider, with its percentage, exists only while sound is on.
 */
export function AudioControl({ on, blocked = false, awake, silent = false, volume, onToggle, onVolume }: Props) {
  const tr = useT();
  const title = silent ? tr('audio.none') : blocked ? tr('audio.blocked') : on ? tr('audio.on') : tr('audio.off');
  const shown = awake || blocked;
  const active = on && !silent;
  const opacity = shown ? 'opacity-100' : on ? 'opacity-0' : 'opacity-60';
  return (
    <div className={`flex items-center gap-1.5 text-white transition-opacity duration-300 hover:opacity-100 focus-within:opacity-100 ${opacity}`}>
      <button
        type="button"
        aria-label={tr('audio.sound')}
        aria-pressed={active}
        aria-disabled={silent || undefined}
        disabled={silent}
        title={title}
        onClick={onToggle}
        className="hit flex h-6 w-6 items-center justify-center rounded-control transition-transform duration-150 hover:scale-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
      >
        <Icon name={active ? 'speaker-on' : 'speaker-off'} size={20} className="drop-shadow-[0_0_2px_rgba(0,0,0,0.8)]" />
      </button>
      {active && (
        <span className="reveal flex items-center gap-1.5">
          <input
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={volume}
            aria-label={tr('audio.volume')}
            onChange={(e) => onVolume(Number(e.target.value))}
            className="h-1 w-20 cursor-pointer accent-white drop-shadow-[0_0_2px_rgba(0,0,0,0.8)]"
          />
          <output aria-hidden="true" className="w-8 text-right text-xs tabular-nums drop-shadow-[0_0_2px_rgba(0,0,0,0.9)]">
            {Math.round(volume * 100)}%
          </output>
        </span>
      )}
    </div>
  );
}
