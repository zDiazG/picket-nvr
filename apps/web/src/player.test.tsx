import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { loaded, resetHls } from './test/hls-mock.ts';
import { presentEnd, spanEnding } from './lib/window.ts';
import { ME, apiError, camera, exportJob, hubEvent, json, liveSession, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const NOW = '2026-11-14T18:00:00Z';
// The bar's span for NOW: two days before the day of its right edge, up to four hours ahead of now.
const SPAN = spanEnding(presentEnd(Date.parse(NOW)), 'UTC');
/** The x position on the bar (of 1000 px) of a moment, as the bar reads it. */
const xAt = (iso: string) => ((Date.parse(iso) - SPAN.startMs) / (SPAN.endMs - SPAN.startMs)) * 1000;
const notYet = () => apiError(501, 'not_implemented', 'Not implemented yet.');
const RECORDED = [{ start_utc: '2026-11-14T00:00:00Z', end_utc: '2026-11-14T18:00:00Z', state: 'recorded' }];

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/**
 * Opens the camera page at 18:00 UTC with a fully recorded day. `intervals` also fakes the timers
 * that poll (the clip markers refresh each minute while the bar follows the present).
 */
async function open(routes: Record<string, Handler> = {}, { hash = '#/camera/cam01', intervals = false } = {}) {
  vi.useFakeTimers({ toFake: intervals ? ['Date', 'setInterval', 'clearInterval'] : ['Date'] });
  vi.setSystemTime(new Date(NOW));
  window.location.hash = hash;
  const hub = stubHub({
    'GET /me': () => json(200, ME),
    'GET /cameras/cam01': () => json(200, camera('cam01', 'Front door')),
    'GET /cameras/cam01/coverage': () => json(200, { camera_id: 'cam01', intervals: RECORDED, next_cursor: null }),
    'GET /events': notYet,
    'GET /exports': notYet,
    'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
    'DELETE /live-sessions/x': () => new Response(null, { status: 204 }),
    ...routes,
  });
  render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
  const bar = await screen.findByTestId('coverage-bar');
  await waitFor(() => expect(hub.find('GET', '/cameras/cam01/coverage').length).toBeGreaterThan(0));
  vi.spyOn(bar, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 1000, top: 0, height: 27, right: 1000, bottom: 27, x: 0, y: 0, toJSON: () => ({}) });
  return { hub, bar, user: userEvent.setup({ advanceTimers: () => {} }) };
}

/** Starts playing the recording at a UTC hour of the shown day. */
async function playAt(bar: HTMLElement, hourUtc: number) {
  fireEvent.pointerUp(bar, { clientX: xAt(`2026-11-14T${String(hourUtc).padStart(2, '0')}:00:00Z`) });
  await waitFor(() => expect(screen.getByText('PLAYBACK')).toBeInTheDocument());
}

const position = () => screen.getByTestId('position-label');
const lastLoaded = () => decodeURIComponent(loaded[loaded.length - 1] ?? '');

describe('transport', () => {
  it('offers a few controls instead of the row of six jump buttons', async () => {
    await open();
    const group = screen.getByRole('group', { name: 'Playback controls' });
    // The Record control loads its state on its own; wait for it so the list is the settled one.
    await waitFor(() => expect(within(group).getByRole('button', { name: 'Record' })).toBeInTheDocument());
    const names = within(group).getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent);
    expect(names).toEqual(['Back 1min', 'Play', 'Forward 1min', 'Go', 'Record', 'Go live']);
    for (const old of ['-1 h', '-10 min', '-1 min', '+1 min', '+10 min', '+1 h']) {
      expect(screen.queryByRole('button', { name: old })).not.toBeInTheDocument();
    }
    const steps = within(screen.getByLabelText('Step')).getAllByRole('option').map((o) => o.textContent);
    expect(steps).toEqual(['10s', '1min', '10min', '1h', 'Custom...']);
  });

  it('steps back and forward by the chosen preset, and the buttons say by how much', async () => {
    const { bar, user } = await open();
    await playAt(bar, 12);
    await user.click(screen.getByRole('button', { name: 'Back 1min' }));
    await waitFor(() => expect(position()).toHaveTextContent('11:59:00'));
    await user.selectOptions(screen.getByLabelText('Step'), '3600');
    await user.click(screen.getByRole('button', { name: 'Forward 1h' }));
    await waitFor(() => expect(position()).toHaveTextContent('12:59:00'));
    expect(lastLoaded()).toContain('from=2026-11-14T12:59:00Z');
  });

  it('takes a custom step typed as 90s, 5m or 2h and refuses nonsense', async () => {
    const { bar, user } = await open();
    await playAt(bar, 12);
    await user.selectOptions(screen.getByLabelText('Step'), 'custom');
    const field = screen.getByLabelText('Custom step');
    await user.clear(field);
    await user.type(field, '90s{Enter}');
    await user.click(screen.getByRole('button', { name: 'Forward 90s' }));
    await waitFor(() => expect(position()).toHaveTextContent('12:01:30'));

    await user.clear(field);
    await user.type(field, 'soon{Enter}');
    expect(await screen.findByRole('alert')).toHaveTextContent('1 s to 24 h');
    // The step in force does not change.
    expect(screen.getByRole('button', { name: 'Back 90s' })).toBeInTheDocument();
  });

  it('cannot step forward from the live picture, and stepping into the present returns to it', async () => {
    const { bar, user } = await open();
    expect(screen.getByRole('button', { name: 'Forward 1min' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Go live' })).toBeDisabled();
    expect(screen.getByLabelText('Speed')).toBeDisabled();
    fireEvent.pointerUp(bar, { clientX: xAt('2026-11-14T17:59:26Z') }); // half a minute before now
    await waitFor(() => expect(screen.getByText('PLAYBACK')).toBeInTheDocument());
    await user.click(screen.getByRole('button', { name: 'Forward 1min' }));
    await waitFor(() => expect(screen.getByText('LIVE')).toBeInTheDocument());
  });

  it('jumps to a typed time and explains a time that is invalid or still to come', async () => {
    const { user } = await open();
    const input = screen.getByLabelText('Go to');
    const go = screen.getByRole('button', { name: 'Go' });
    expect(go).toBeDisabled();
    fireEvent.change(input, { target: { value: '09:30:15' } });
    await user.click(go);
    await waitFor(() => expect(position()).toHaveTextContent('2026-11-14 09:30:15'));
    expect(lastLoaded()).toContain('from=2026-11-14T09:30:15Z');

    fireEvent.change(input, { target: { value: '23:00:00' } });
    await user.click(go);
    expect(await screen.findByRole('alert')).toHaveTextContent('has not happened yet');
  });

  it('plays a recording at the chosen speed and keeps it after the next step', async () => {
    const { bar, user } = await open();
    await playAt(bar, 12);
    await user.selectOptions(screen.getByLabelText('Speed'), '2');
    const video = document.querySelector('video') as HTMLVideoElement;
    expect(video.playbackRate).toBe(2);
    await user.click(screen.getByRole('button', { name: 'Forward 1min' }));
    await waitFor(() => expect(position()).toHaveTextContent('12:01:00'));
    expect((document.querySelector('video') as HTMLVideoElement).playbackRate).toBe(2);
    await user.click(screen.getByRole('button', { name: 'Go live' }));
    await waitFor(() => expect(screen.getByText('LIVE')).toBeInTheDocument());
    expect((document.querySelector('video') as HTMLVideoElement).playbackRate).toBe(1);
  });

  it('plays and pauses the video and shows which one the button will do', async () => {
    const { user } = await open();
    const video = document.querySelector('video') as HTMLVideoElement;
    await user.click(screen.getByRole('button', { name: 'Play' }));
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();
    Object.defineProperty(video, 'paused', { value: false, configurable: true });
    fireEvent(video, new Event('play'));
    await user.click(await screen.findByRole('button', { name: 'Pause' }));
    expect(HTMLMediaElement.prototype.pause).toHaveBeenCalled();
  });

  it('keeps the keyboard shortcuts: arrows by the step, J and L by 10 s, K and space to pause, G for live', async () => {
    const { bar, user } = await open();
    await playAt(bar, 12);
    await user.keyboard('{ArrowRight}');
    await waitFor(() => expect(position()).toHaveTextContent('12:01:00'));
    await user.keyboard('l');
    await waitFor(() => expect(position()).toHaveTextContent('12:01:10'));
    await user.keyboard('j');
    await waitFor(() => expect(position()).toHaveTextContent('12:01:00'));
    await user.keyboard('{ArrowLeft}');
    await waitFor(() => expect(position()).toHaveTextContent('12:00:00'));

    const play = vi.mocked(HTMLMediaElement.prototype.play);
    play.mockClear();
    await user.keyboard('k');
    await user.keyboard(' ');
    expect(play).toHaveBeenCalledTimes(2);

    await user.keyboard('g');
    await waitFor(() => expect(screen.getByText('LIVE')).toBeInTheDocument());
  });

  it('lists the shortcuts in a help popover', async () => {
    const { user } = await open();
    await user.click(screen.getByLabelText('Keyboard shortcuts'));
    const help = screen.getByText('Keys on this page').parentElement as HTMLElement;
    for (const k of ['Space or K', 'Left and Right', 'J and L', 'G', 'F']) expect(within(help).getByText(k)).toBeInTheDocument();
  });

  it('keeps the help open for clicks inside and closes it on an outside pointer', async () => {
    const { user } = await open();
    const details = screen.getByLabelText('Keyboard shortcuts').closest('details') as HTMLDetailsElement;
    details.open = true;

    await user.click(screen.getByText('Play or pause'));
    expect(details.open).toBe(true);

    await user.click(screen.getByRole('button', { name: 'Go live' }));
    expect(details.open).toBe(false);
  });

  it('closes the keyboard help with Escape', async () => {
    await open();
    const trigger = screen.getByLabelText('Keyboard shortcuts');
    const details = trigger.closest('details') as HTMLDetailsElement;
    details.open = true;
    fireEvent.keyDown(trigger, { key: 'Escape' });
    expect(details.open).toBe(false);
  });
});

describe('timeline', () => {
  it('a drag moves the span with the pointer, shows the day it reaches, and is not a click', async () => {
    const { bar } = await open();
    // The span is 58 hours over 1000 px: dragging 400 px to the right goes back about 23 hours,
    // from the 14th to the 13th.
    expect(screen.getByLabelText('Day')).toHaveValue('2026-11-14');
    fireEvent.pointerDown(bar, { button: 0, clientX: 500 });
    fireEvent.pointerMove(bar, { clientX: 700 });
    fireEvent.pointerMove(bar, { clientX: 900 });
    fireEvent.pointerUp(bar, { clientX: 900 });
    expect(screen.getByLabelText('Day')).toHaveValue('2026-11-13');
    expect(screen.queryByText('PLAYBACK')).not.toBeInTheDocument();
  });

  it('shows the hour of each marker under it, and the range of a group on hover', async () => {
    const events = [
      hubEvent('1', { start_utc: '2026-11-14T06:00:00Z', end_utc: '2026-11-14T06:00:30Z', label: 'person' }),
      hubEvent('2', { start_utc: '2026-11-14T06:02:00Z', end_utc: '2026-11-14T06:02:30Z', label: 'car' }),
    ];
    await open({ 'GET /events': () => json(200, { events, next_cursor: null }) });
    const lane = await screen.findByTestId('markers');
    const markers = within(lane).getAllByTestId('marker');
    expect(markers).toHaveLength(1);
    expect(screen.getByTestId('marker-count')).toHaveTextContent('2');
    expect(markers[0]).toHaveTextContent('06:00:00'.slice(0, 5));
    expect(within(markers[0] as HTMLElement).getByRole('tooltip')).toHaveTextContent('06:00–06:02');
  });

  it('reads out the time under the pointer', async () => {
    const { bar } = await open();
    fireEvent.pointerMove(bar, { clientX: xAt('2026-11-14T12:00:00Z') });
    expect(screen.getByTestId('readout')).toHaveTextContent('12:00:00');
    fireEvent.pointerLeave(bar);
    expect(screen.queryByTestId('readout')).not.toBeInTheDocument();
  });

  it('draws an hour scale with labels, finer ticks and both day boundaries', async () => {
    await open();
    const ticks = screen.getByTestId('ticks');
    const kinds = (k: string) => ticks.querySelectorAll(`[data-kind="${k}"]`).length;
    expect(kinds('hour')).toBeGreaterThan(40);   // two days and the hours of the third
    // At this span the finer ticks would sit closer than their minimum gap, so they are not drawn.
    expect(kinds('minor')).toBe(0);
    expect(kinds('day')).toBe(4);                 // the start, the two midnights, and the far edge
    expect(screen.getByText('12 Nov')).toBeInTheDocument();
    expect(screen.getByText('13 Nov')).toBeInTheDocument();
    expect(screen.getAllByText('14 Nov').length).toBeGreaterThan(0);
    expect(screen.getAllByText('12').length).toBeGreaterThan(0);
  });

  it('seeks from the keyboard: arrows move a minute, Shift ten, Page keys an hour, Enter plays', async () => {
    const { bar, user } = await open();
    expect(bar).toHaveAttribute('role', 'slider');
    act(() => bar.focus());
    // Focus starts at the newest playable second, one second before now.
    expect(bar).toHaveAttribute('aria-valuetext', '17:59:59');
    await user.keyboard('{ArrowLeft}');
    expect(bar).toHaveAttribute('aria-valuetext', '17:58:59');
    await user.keyboard('{Shift>}{ArrowLeft}{/Shift}');
    expect(bar).toHaveAttribute('aria-valuetext', '17:48:59');
    await user.keyboard('{PageDown}');
    expect(bar).toHaveAttribute('aria-valuetext', '16:48:59');
    expect(screen.getByTestId('readout')).toHaveTextContent('16:48:59');
    await user.keyboard('{ArrowRight}{ArrowRight}');
    expect(bar).toHaveAttribute('aria-valuetext', '16:50:59');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(position()).toHaveTextContent('16:50:59'));
    expect(lastLoaded()).toContain('from=2026-11-14T16:50:59Z');
  });

  it('never seeks past the present or before the start of the day', async () => {
    const { bar, user } = await open();
    act(() => bar.focus());
    await user.keyboard('{PageUp}{ArrowRight}');
    expect(bar).toHaveAttribute('aria-valuetext', '17:59:59');
    await user.keyboard('{Home}');
    expect(bar).toHaveAttribute('aria-valuetext', '00:00:00');
    await user.keyboard('{ArrowLeft}{PageDown}');
    expect(bar).toHaveAttribute('aria-valuetext', '00:00:00');
    await user.keyboard('{End}');
    expect(bar).toHaveAttribute('aria-valuetext', '17:59:59');
  });

  it('does not take the page shortcuts while the timeline has focus', async () => {
    const { bar, user } = await open();
    act(() => bar.focus());
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(loaded.every((u) => !u.includes('/playlist'))).toBe(true);
  });
});

describe('markers on the timeline', () => {
  const events = [
    // Six hours apart: at the bar's width these stay separate markers (a closer pair is one group, see clusterMarkers).
    hubEvent('1', { start_utc: '2026-11-14T02:00:00Z', end_utc: '2026-11-14T02:00:30Z', label: 'person' }),
    hubEvent('2', { start_utc: '2026-11-14T08:00:00Z', end_utc: '2026-11-14T08:00:30Z', label: 'car' }),
    hubEvent('3', { start_utc: '2026-11-14T14:00:00Z', end_utc: '2026-11-14T14:00:30Z', source: 'manual', label: 'person', description: 'Delivery' }),
    hubEvent('4', { start_utc: '2026-11-14T20:00:00Z', end_utc: '2026-11-14T20:00:30Z', source: 'motion', label: 'motion' }),
  ];

  it('draws one marker per clip and event, named with the kind, the category and the time', async () => {
    await open({ 'GET /events': () => json(200, { events, next_cursor: null }) });
    const lane = await screen.findByTestId('markers');
    const markers = within(lane).getAllByTestId('marker');
    expect(markers.map((m) => m.getAttribute('aria-label'))).toEqual([
      '30s · person, 02:00:00. Play from here.',
      '30s · car, 08:00:00. Play from here.',
      '30s · manual, 14:00:00. Play from here.',
      '30s · motion, 20:00:00. Play from here.',
    ]);
    expect(markers.map((m) => m.querySelector('svg')?.getAttribute('data-glyph'))).toEqual(['person', 'vehicle', 'manual', 'motion']);
  });

  it('asks the hub for the span the bar shows and the seven days of the recent list, for this camera only', async () => {
    let seen: URL | null = null;
    await open({
      'GET /events': ({ url }) => {
        seen = url;
        return json(200, { events: [], next_cursor: null });
      },
    });
    await waitFor(() => expect(seen).not.toBeNull());
    const url = seen as unknown as URL;
    expect(url.searchParams.get('camera_id')).toBe('cam01');
    // One load serves the markers and the recent list, so it starts at the earlier of the two.
    expect(url.searchParams.get('from')).toBe('2026-11-07T00:00:00Z');
    // While the bar follows the present, the request runs to the end of today (it changes once a day).
    expect(url.searchParams.get('to')).toBe('2026-11-15T00:00:00Z');
  });

  it('plays from a marker', async () => {
    const { user } = await open({ 'GET /events': () => json(200, { events, next_cursor: null }) });
    await user.click(await screen.findByRole('button', { name: /^30s · manual, 14:00:00/ }));
    await waitFor(() => expect(position()).toHaveTextContent('2026-11-14 14:00:00'));
  });

  it('draws nothing, and no error, while the hub answers 501', async () => {
    await open();
    await screen.findByText('Not available yet');
    expect(screen.queryByTestId('markers')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('draws nothing when the events call fails, and says so in the clip list instead', async () => {
    await open({ 'GET /events': () => apiError(500, 'internal', 'The hub failed.') });
    expect(await screen.findByRole('alert')).toHaveTextContent('The hub failed.');
    expect(screen.queryByTestId('markers')).not.toBeInTheDocument();
  });

  it('merges markers that would overlap into one with a count', async () => {
    const close = [0, 1, 2].map((i) => hubEvent(String(i + 1), { start_utc: `2026-11-14T10:0${i}:00Z`, label: 'person' }));
    await open({ 'GET /events': () => json(200, { events: close, next_cursor: null }) });
    const markers = await screen.findAllByTestId('marker');
    expect(markers).toHaveLength(1);
    expect(markers[0]).toHaveAttribute('aria-label', '3 clips and events from 10:00:00. Play from here.');
    expect(markers[0]).toHaveTextContent('3');
  });

  it('draws the markers of exports too, once, for this camera', async () => {
    await open({
      'GET /exports': () =>
        json(200, {
          jobs: [exportJob('9'), exportJob('8', { camera_id: 'cam02' }), exportJob('7', { state: 'expired' })],
          quota: { used_bytes: 1, max_bytes: 100 },
        }),
    });
    const markers = await screen.findAllByTestId('marker');
    expect(markers.map((m) => m.getAttribute('aria-label'))).toEqual(['5min · manual, 09:00:00. Play from here.']);
  });
});

describe('recent clips', () => {
  it('shows "Not available yet" while the hub answers 501 for events and exports', async () => {
    await open();
    const card = screen.getByRole('region', { name: 'Recent clips' });
    expect(await within(card).findByText('Not available yet')).toBeInTheDocument();
    expect(within(card).queryByRole('list')).not.toBeInTheDocument();
  });

  it('lists manual clips, exports and motion detections, newest first, with play and download', async () => {
    const { user } = await open({
      'GET /events': () =>
        json(200, {
          events: [
            hubEvent('1', { start_utc: '2026-11-14T15:00:00Z', end_utc: '2026-11-14T15:00:30Z', label: 'dog' }),
            hubEvent('2', { start_utc: '2026-11-14T08:00:00Z', source: 'manual', description: 'Gate left open' }),
            hubEvent('3', { start_utc: '2026-11-13T08:00:00Z', footage: { state: 'expired' } }),
          ],
          next_cursor: null,
        }),
      'GET /exports': () => json(200, { jobs: [exportJob('9'), exportJob('8', { state: 'running', byte_length: null, from_utc: '2026-11-14T11:00:00Z' })], quota: { used_bytes: 1, max_bytes: 100 } }),
    });
    const list = await screen.findByRole('list', { name: 'Clips' });
    const rows = within(list).getAllByRole('listitem');
    // Each row names its camera, the moment and the quality of a clip file; events carry no quality.
    expect(rows).toHaveLength(5);
    expect(rows.every((r) => r.querySelector('p span')?.textContent === 'Front door')).toBe(true);
    expect(rows[0]).toHaveTextContent('30s · dog');
    expect(rows[1]).toHaveTextContent('running');
    expect(within(list).getAllByRole('link', { name: /^Download/ })).toHaveLength(1);
    expect(within(list).getByRole('link', { name: /^Download/ })).toHaveAttribute('href', '/api/v1/exports/00000000-0000-4000-8000-000000000009/download');
    // Expired footage cannot be played.
    expect(rows[4]).toHaveTextContent('footage expired');
    expect(within(rows[4] as HTMLElement).queryByRole('button', { name: /Play/ })).not.toBeInTheDocument();

    await user.click(within(rows[3] as HTMLElement).getByRole('button', { name: /^Play Front door/ }));
    await waitFor(() => expect(position()).toHaveTextContent('2026-11-14 08:00:00'));
  });

  it('filters by kind and says when nothing is of that kind', async () => {
    const { user } = await open({
      'GET /events': () => json(200, { events: [hubEvent('1'), hubEvent('2', { source: 'manual', description: 'x' })], next_cursor: null }),
    });
    await screen.findByRole('list', { name: 'Clips' });
    await user.selectOptions(screen.getByLabelText('Show'), 'manual');
    expect(within(screen.getByRole('list', { name: 'Clips' })).getAllByRole('listitem')).toHaveLength(1);
    await user.selectOptions(screen.getByLabelText('Show'), 'scheduled');
    expect(screen.getByText('None of this kind.')).toBeInTheDocument();
  });

  it('keeps showing the exports when the hub has no events yet', async () => {
    await open({ 'GET /exports': () => json(200, { jobs: [exportJob('9')], quota: { used_bytes: 1, max_bytes: 100 } }) });
    const list = await screen.findByRole('list', { name: 'Clips' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
    expect(screen.queryByText('Not available yet')).not.toBeInTheDocument();
  });

  it('says there is nothing yet when the hub answers with empty lists', async () => {
    await open({
      'GET /events': () => json(200, { events: [], next_cursor: null }),
      'GET /exports': () => json(200, { jobs: [], quota: { used_bytes: 0, max_bytes: 100 } }),
    });
    expect(await screen.findByText('No clips or events yet.')).toBeInTheDocument();
  });
});

describe('opening at a moment (?at=)', () => {
  const AT = '2026-11-14T10:00:00.000Z';
  const NO_CLIPS = { 'GET /cameras/cam01/clips': () => json(200, { clips: [], next_cursor: null }) };
  /** Lets the answers of the fake hub reach the page. */
  const settle = () => act(() => new Promise<void>((done) => setTimeout(done, 0)));

  it('starts the recording at that moment once the clip markers are in, and does not start it again when they reload', async () => {
    const { hub, user } = await open(NO_CLIPS, { hash: `#/camera/cam01?at=${encodeURIComponent(AT)}`, intervals: true });
    await waitFor(() => expect(position()).toHaveTextContent('2026-11-14 10:00:00'));
    expect(lastLoaded()).toContain('/cameras/cam01/playlist?');
    expect(lastLoaded()).toContain('from=2026-11-14T10:00:00Z');

    // Move on by hand, then let the minute refresh of the clip markers run.
    fireEvent.change(screen.getByLabelText('Go to'), { target: { value: '11:00:00' } });
    await user.click(screen.getByRole('button', { name: 'Go' }));
    await waitFor(() => expect(position()).toHaveTextContent('2026-11-14 11:00:00'));
    const before = hub.find('GET', '/cameras/cam01/clips').length;
    act(() => void vi.advanceTimersByTime(60_000));
    await waitFor(() => expect(hub.find('GET', '/cameras/cam01/clips').length).toBeGreaterThan(before));
    await settle();
    expect(position()).toHaveTextContent('2026-11-14 11:00:00');
  });

  it('ignores a moment still to come and stays live', async () => {
    const future = new Date(Date.parse(NOW) + 3_600_000).toISOString();
    const { hub } = await open(NO_CLIPS, { hash: `#/camera/cam01?at=${encodeURIComponent(future)}` });
    await waitFor(() => expect(hub.find('GET', '/cameras/cam01/clips').length).toBeGreaterThan(0));
    await settle();
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(screen.queryByTestId('position-label')).toBeNull();
    expect(loaded.some((u) => u.includes('/cameras/cam01/playlist'))).toBe(false);
  });

  it('ignores a value that is not a time and stays live', async () => {
    const { hub } = await open(NO_CLIPS, { hash: '#/camera/cam01?at=garbage' });
    await waitFor(() => expect(hub.find('GET', '/cameras/cam01/clips').length).toBeGreaterThan(0));
    await settle();
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(screen.queryByTestId('position-label')).toBeNull();
    expect(loaded.some((u) => u.includes('/cameras/cam01/playlist'))).toBe(false);
  });
});
