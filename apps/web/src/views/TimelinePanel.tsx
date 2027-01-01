import { CoverageBar } from '../components/CoverageBar.tsx';
import { Icon } from '../components/Icon.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { DAY_MS, edgeForDay } from '../lib/window.ts';
import { nowMs } from '../lib/time.ts';

type Props = Pick<CameraPageModel, 'today' | 'shownDay' | 'end' | 'following' | 'setEnd' | 'goToday' | 'bounds' | 'intervals' | 'now' | 'timeZone' | 'archive' | 'positionMs' | 'play' | 'panBy' | 'markers' | 'coverageError'>;

/** Day picker, coverage bar and its hint. */
export function TimelinePanel({ today, shownDay, end, following, setEnd, goToday, bounds, intervals, now, timeZone, archive, positionMs, play, panBy, markers, coverageError }: Props) {
  const tr = useT();
  return (
    <section className="stack-2 rounded-card border border-line bg-panel p-2" aria-label={tr('camera.recordingsAria')}>
      <div className="flex flex-wrap items-center gap-1">
        <button type="button" className="btn hit btn-sm !px-2" onClick={() => setEnd(end - DAY_MS)} aria-label={tr('camera.earlierDay')} title={tr('camera.earlierDay')}>
          <Icon name="chevron-left" size={16} />
        </button>
        <input
          type="date"
          className="field hit !w-auto field-sm !px-1.5 text-sm"
          value={shownDay}
          max={today}
          aria-label={tr('camera.dayAria')}
          onChange={(e) => e.target.value && setEnd(edgeForDay(e.target.value, nowMs(), timeZone))}
        />
        <button type="button" className="btn hit btn-sm !px-2" onClick={() => setEnd(end + DAY_MS)} disabled={following} aria-label={tr('camera.laterDay')} title={tr('camera.laterDay')}>
          <Icon name="chevron-right" size={16} />
        </button>
        <button type="button" className="btn hit btn-sm !px-2 text-sm" onClick={goToday} disabled={following}>
          {tr('camera.today')}
        </button>
      </div>
      <CoverageBar
        intervals={intervals}
        fromMs={bounds.startMs}
        toMs={bounds.endMs}
        nowMs={now}
        timeZone={timeZone}
        positionMs={archive ? positionMs : following ? now : null}
        onPick={play}
        onPan={panBy}
        items={markers}
      />
      {coverageError && <p role="alert" className="text-danger">{coverageError}</p>}
      <p className="text-xs text-muted">{tr('camera.barHint')}</p>
    </section>
  );
}
