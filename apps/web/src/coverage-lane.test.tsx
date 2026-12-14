import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { CoverageBar } from './components/CoverageBar.tsx';
import type { Interval } from './api/types.ts';

const H = 3_600_000;
const from = Date.parse('2026-12-12T00:00:00Z');
const to = from + 6 * H;

/** Recorded hours 00-02 with audio, 02-04 without (short audio), 04-06 with audio. */
const intervals = [
  {
    start_utc: '2026-12-12T00:00:00Z',
    end_utc: '2026-12-12T06:00:00Z',
    state: 'recorded',
    segments: [
      { media_id: 'a', start_utc: '2026-12-12T00:00:00Z', duration_ms: 2 * H, audio_complete: true },
      { media_id: 'b', start_utc: '2026-12-12T02:00:00Z', duration_ms: 2 * H, audio_complete: false },
      { media_id: 'c', start_utc: '2026-12-12T04:00:00Z', duration_ms: 2 * H, audio_complete: null },
    ],
  },
] as Interval[];

function bar(list: Interval[]) {
  return render(
    <CoverageBar intervals={list} fromMs={from} toMs={to} nowMs={to + H} timeZone="UTC" positionMs={null} onPick={vi.fn()} />,
  );
}

describe('coverage lane for stretches without audio', () => {
  it('draws one lane piece per silent stretch, under the bar', () => {
    bar(intervals);
    const lane = screen.getByTestId('no-audio-lane');
    // Two silent stretches: 02-04 (short audio) and 04-06 (no audio track) merge into one run, 02-06.
    const pieces = lane.querySelectorAll('i');
    expect(pieces).toHaveLength(1);
    expect(pieces[0]).toHaveStyle({ left: '33.33333333333333%', width: '66.66666666666667%' });
    expect(pieces[0]).toHaveClass('bg-muted');
  });

  it('keeps the recording colour on the bar and marks the silent segments, with no hatch', () => {
    bar(intervals);
    const bars = screen.getByTestId('coverage-bar').querySelectorAll('[data-state]');
    const silent = [...bars].filter((b) => b.getAttribute('data-silent') === 'true');
    // The two silent spans are adjacent, so the bar draws them as one segment.
    expect(silent).toHaveLength(1);
    for (const b of bars) {
      expect(b).toHaveClass('bg-rec');
      expect(b.className).not.toMatch(/coverage-no-audio/);
    }
  });

  it('draws no lane when every stretch has audio', () => {
    bar([
      {
        start_utc: '2026-12-12T00:00:00Z',
        end_utc: '2026-12-12T06:00:00Z',
        state: 'recorded',
        segments: [{ media_id: 'a', start_utc: '2026-12-12T00:00:00Z', duration_ms: 6 * H, audio_complete: true }],
      },
    ] as Interval[]);
    expect(screen.getByTestId('no-audio-lane').querySelectorAll('i')).toHaveLength(0);
  });

  it('keeps the legend entry with the same lane swatch', () => {
    bar(intervals);
    const legend = screen.getByText('No audio').closest('span');
    expect(legend).not.toBeNull();
    expect(within(legend!).getByText('No audio')).toBeInTheDocument();
    expect(legend!.querySelector('i')).toHaveClass('bg-muted');
  });
});
