import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import type { Camera } from './api/types.ts';
import { PtzControl } from './components/PtzControl.tsx';
import { resetHls } from './test/hls-mock.ts';
import { ME, apiError, camera, json, liveSession, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const notYet = () => apiError(501, 'not_implemented', 'Not implemented yet.');

function ptzCamera(over: { ptz?: boolean; zoom?: boolean; presets?: boolean; actions?: string[] } = {}): Camera {
  const base = camera('cam02', 'Garage');
  return {
    ...base,
    capabilities: { ptz: over.ptz ?? true, zoom: over.zoom ?? true, presets: over.presets ?? true },
    actions: over.actions ?? ['view_live', 'view_archive', 'ptz'],
  } as unknown as Camera;
}

const accepted: Handler = ({ body }) => json(202, { command_id: (body as { command_id: string }).command_id, outcome: 'accepted' });
const PRESETS = { presets: [{ id: 'door', name: 'Front door' }, { id: 'gate', name: 'Gate' }] };

function hubFor(routes: Record<string, Handler> = {}) {
  return stubHub({
    'POST /cameras/cam02/ptz/control': () => json(201, { lease_id: 'f4ac52b9-e1c1-4eb3-b4c3-56a7b8000741', sequence: 1 }),
    'POST /cameras/cam02/ptz': accepted,
    'GET /cameras/cam02/presets': () => json(200, PRESETS),
    ...routes,
  });
}
const sent = (h: ReturnType<typeof stubHub>) => h.find('POST', '/cameras/cam02/ptz').map((c) => c.body as Record<string, unknown>);

function mountPad(cam: Camera = ptzCamera()) {
  return render(<PtzControl camera={cam} />);
}

beforeEach(() => {
  localStorage.clear();
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const tap = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const nap = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe('direction pad', () => {
  it('sends one move per click at the fixed speed and the short move time', async () => {
    const h = hubFor();
    mountPad();
    tap('Pan left');
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    expect(sent(h)[0]).toMatchObject({ action: 'move', pan: -0.25, tilt: 0, zoom: 0, duration_ms: 800 });
    expect(sent(h)[0]?.command_id).toMatch(/^[0-9a-f-]{36}$/);
  });

  it('sends nothing more after the move: the camera stops by itself, so there is no stop on release', async () => {
    const h = hubFor();
    mountPad();
    tap('Tilt up');
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    await nap(50);
    expect(sent(h).map((b) => b.action)).toEqual(['move']);
  });

  it('maps every control to its direction at the fixed speed', async () => {
    const h = hubFor();
    mountPad();
    const cases: [string, Record<string, number>][] = [
      ['Tilt up', { pan: 0, tilt: 0.25, zoom: 0 }],
      ['Tilt down', { pan: 0, tilt: -0.25, zoom: 0 }],
      ['Pan right', { pan: 0.25, tilt: 0, zoom: 0 }],
      ['Zoom in', { pan: 0, tilt: 0, zoom: 0.25 }],
      ['Zoom out', { pan: 0, tilt: 0, zoom: -0.25 }],
    ];
    for (const [name, v] of cases) {
      tap(name);
      await waitFor(() => expect(sent(h).filter((b) => b.action === 'move').length).toBeGreaterThan(cases.findIndex((c) => c[0] === name)));
      expect(sent(h).filter((b) => b.action === 'move').pop()).toMatchObject({ ...v, duration_ms: 800 });
    }
  });

  it('shows no speed slider: the speed is fixed for this camera', () => {
    hubFor();
    mountPad();
    expect(screen.queryByLabelText(/^Speed/)).not.toBeInTheDocument();
  });

  it('takes the control again when the lease lapsed, and the same press still moves the camera', async () => {
    let leases = 0;
    let moves = 0;
    const h = hubFor({
      'POST /cameras/cam02/ptz/control': () => json(201, {
        lease_id: leases++ === 0 ? 'f4ac52b9-e1c1-4eb3-b4c3-56a7b8000741' : 'a37f8e10-8cef-42ec-a98f-c1a82c763174',
        sequence: 1,
      }),
      'POST /cameras/cam02/ptz': ({ body }) => {
        if ((body as { action: string }).action === 'move' && moves++ === 0) return apiError(409, 'ptz_control_expired', 'expired');
        return json(202, { command_id: (body as { command_id: string }).command_id, outcome: 'accepted' });
      },
    });
    mountPad();
    tap('Pan left');
    await waitFor(() => expect(sent(h).filter((b) => b.action === 'move')).toHaveLength(2));
    expect(h.find('POST', '/cameras/cam02/ptz/control')).toHaveLength(2);
    expect(sent(h).at(-1)?.lease_id).toBe('a37f8e10-8cef-42ec-a98f-c1a82c763174');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('says when another user holds the camera and for how long', async () => {
    hubFor({
      'POST /cameras/cam02/ptz/control': () =>
        new Response(JSON.stringify({ code: 'ptz_control_held', message: 'held', request_id: 'r' }), {
          status: 409,
          headers: { 'Content-Type': 'application/json', 'Retry-After': '9' },
        }),
    });
    mountPad();
    tap('Pan left');
    expect(await screen.findByRole('alert')).toHaveTextContent('Another user is moving this camera. Try again in 9 s.');
  });

  it('starts a press on pointer down, and the click that follows sends nothing more', async () => {
    const h = hubFor();
    mountPad();
    const button = screen.getByRole('button', { name: 'Pan right' });
    fireEvent.pointerDown(button, { button: 0 });
    fireEvent.click(button, { detail: 1 });
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    await nap(30);
    expect(sent(h)).toHaveLength(1);
  });

  it('ends a move on its own: the camera stops when the time is up, so repeating a stop is never needed', async () => {
    const h = hubFor();
    mountPad();
    tap('Pan right');
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    await nap(1100);
    expect(sent(h)).toHaveLength(1);
  });

  it('ignores plain arrows, arrows typed into a field and arrows another handler used', async () => {
    const h = hubFor();
    render(
      <>
        <input aria-label="note" />
        <PtzControl camera={ptzCamera()} />
      </>,
    );
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    fireEvent.keyDown(screen.getByLabelText('note'), { key: 'ArrowLeft', shiftKey: true });
    const used = new KeyboardEvent('keydown', { key: 'ArrowLeft', shiftKey: true, cancelable: true, bubbles: true });
    used.preventDefault();
    window.dispatchEvent(used);
    await nap(20);
    expect(sent(h)).toHaveLength(0);
  });

  it('Shift with the arrows pans and tilts, Shift with the Page keys zooms: one move per key press', async () => {
    const h = hubFor();
    mountPad();
    fireEvent.keyDown(window, { key: 'ArrowLeft', shiftKey: true });
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    expect(sent(h)[0]).toMatchObject({ action: 'move', pan: -0.25, duration_ms: 800 });
    fireEvent.keyDown(window, { key: 'PageUp', shiftKey: true });
    await waitFor(() => expect(sent(h)).toHaveLength(2));
    expect(sent(h)[1]).toMatchObject({ action: 'move', zoom: 0.25 });
    fireEvent.keyUp(window, { key: 'PageUp', shiftKey: true });
    await nap(20);
    expect(sent(h)).toHaveLength(2);
  });

  it('has a Stop button that always sends a stop', async () => {
    const h = hubFor();
    mountPad();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    expect(sent(h)[0]).toMatchObject({ action: 'stop' });
  });

  it('shows zoom only for a camera that reports it', () => {
    hubFor();
    const { unmount } = mountPad(ptzCamera({ zoom: false }));
    expect(screen.queryByRole('button', { name: 'Zoom in' })).not.toBeInTheDocument();
    unmount();
    mountPad();
    expect(screen.getByRole('button', { name: 'Zoom in' })).toBeInTheDocument();
  });
});

describe('floating pad', () => {
  const pointer = (el: Element, type: string, x: number, y: number) =>
    fireEvent(el, Object.assign(new Event(type, { bubbles: true }), { clientX: x, clientY: y, pointerId: 1, button: 0 }));

  it('floats by default in the middle of the bottom, docks on request and remembers it, with no size slider', async () => {
    const user = userEvent.setup();
    hubFor();
    mountPad();
    const region = () => screen.getByRole('region', { name: 'Camera movement' });
    expect(region()).toHaveClass('fixed');
    expect(region().style.left).toBe(`${(window.innerWidth - 180) / 2}px`);
    expect(region().style.top).toBe(`${window.innerHeight - 160 - 16}px`);
    expect(screen.queryByRole('slider')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Dock' }));
    expect(region()).not.toHaveClass('fixed');
    expect(JSON.parse(localStorage.getItem('picket.ptz.view') ?? '{}').floating).toBe(false);
    await user.click(screen.getByRole('button', { name: 'Float' }));
    expect(region()).toHaveClass('fixed');
  });

  it('is docked on a phone whatever was chosen, and offers no float toggle there', () => {
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: true, box: null, pinned: false }));
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q === '(max-width: 767px)', media: q, addEventListener() {}, removeEventListener() {} }));
    hubFor();
    mountPad();
    expect(screen.getByRole('region', { name: 'Camera movement' })).not.toHaveClass('fixed');
    expect(screen.queryByRole('button', { name: 'Float' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Dock' })).not.toBeInTheDocument();
  });

  it('docked on a phone, the toggle moves the pad right, centre, left and remembers the place', async () => {
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: false, box: null, pinned: false }));
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: q === '(max-width: 767px)', media: q, addEventListener() {}, removeEventListener() {} }));
    hubFor();
    const user = userEvent.setup();
    const { unmount } = mountPad();
    const row = () => document.querySelector('.ptz-row') as HTMLElement;
    expect(row()).toHaveAttribute('data-side', 'right');
    await user.click(screen.getByRole('button', { name: 'Move the pad to the centre' }));
    expect(row()).toHaveAttribute('data-side', 'centre');
    await user.click(screen.getByRole('button', { name: 'Move the pad to the left' }));
    expect(row()).toHaveAttribute('data-side', 'left');
    await user.click(screen.getByRole('button', { name: 'Move the pad to the right' }));
    expect(row()).toHaveAttribute('data-side', 'right');
    await user.click(screen.getByRole('button', { name: 'Move the pad to the centre' }));
    expect(localStorage.getItem('picket.ptz.dock.')).toBe('"centre"');
    unmount();
    mountPad();
    expect(row()).toHaveAttribute('data-side', 'centre');
  });

  it('moves freely by its header and keeps the place where it was dropped', async () => {
    hubFor();
    mountPad();
    const region = screen.getByRole('region', { name: 'Camera movement' });
    vi.spyOn(region, 'getBoundingClientRect').mockReturnValue({ left: 800, top: 500, width: 180, height: 160, right: 980, bottom: 660, x: 800, y: 500, toJSON() {} });
    const handle = screen.getByRole('heading', { name: 'PTZ' }).parentElement?.parentElement as HTMLElement;
    pointer(handle, 'pointerdown', 810, 510);
    pointer(handle, 'pointermove', 510, 310);
    pointer(handle, 'pointerup', 510, 310);
    expect(region.style.left).toBe('500px');
    expect(region.style.top).toBe('300px');
    expect(JSON.parse(localStorage.getItem('picket.ptz.view') ?? '{}').box).toEqual({ x: 500, y: 300, w: 180 });
  });

  it('resizes from its sides between a smallest and a largest width, and the pad follows', async () => {
    hubFor();
    mountPad();
    const region = screen.getByRole('region', { name: 'Camera movement' });
    vi.spyOn(region, 'getBoundingClientRect').mockReturnValue({ left: 600, top: 300, width: 180, height: 160, right: 780, bottom: 460, x: 600, y: 300, toJSON() {} });
    const right = region.querySelector('.cursor-ew-resize.-right-1') as HTMLElement;
    pointer(right, 'pointerdown', 780, 380);
    pointer(right, 'pointermove', 840, 380);
    pointer(right, 'pointerup', 840, 380);
    expect(region.style.width).toBe('240px');
    expect(screen.getByRole('button', { name: 'Pan left' })).toHaveClass('aspect-square', 'w-full');   // the buttons follow the width
  });
});

describe('floating pad hiding', () => {
  const shown = () => !screen.getByRole('region', { name: 'Camera movement', hidden: true }).hasAttribute('inert');
  const wait = (ms: number) => act(() => vi.advanceTimersByTime(ms));

  it('hides after a short while when it is not used and leaves a tab that brings it back', () => {
    vi.useFakeTimers();
    hubFor();
    mountPad();
    expect(shown()).toBe(true);
    wait(11_000);
    expect(shown()).toBe(true);
    wait(1_500);
    expect(shown()).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Show camera movement' }));
    expect(shown()).toBe(true);
    expect(screen.queryByRole('button', { name: 'Show camera movement' })).not.toBeInTheDocument();
  });

  it('stays longer after a press, waits while the pointer is on it, and never hides when kept open', () => {
    vi.useFakeTimers();
    hubFor();
    mountPad();
    tap('Pan left');
    wait(20_000);
    expect(shown()).toBe(true);
    wait(6_000);
    expect(shown()).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Show camera movement' }));
    const region = screen.getByRole('region', { name: 'Camera movement' });
    fireEvent.pointerEnter(region);
    wait(60_000);
    expect(shown()).toBe(true);
    fireEvent.pointerLeave(region);
    fireEvent.click(screen.getByRole('button', { name: 'Keep open' }));
    wait(120_000);
    expect(shown()).toBe(true);
    expect(JSON.parse(localStorage.getItem('picket.ptz.view') ?? '{}').pinned).toBe(true);
  });

  it('can be hidden at once and a Shift+arrow brings it back with the move', async () => {
    const h = hubFor();
    mountPad();
    fireEvent.click(screen.getByRole('button', { name: 'Hide' }));
    expect(shown()).toBe(false);
    fireEvent.keyDown(window, { key: 'ArrowUp', shiftKey: true });
    expect(shown()).toBe(true);
    await waitFor(() => expect(sent(h)).toHaveLength(1));
  });
});

describe('PTZ refusals', () => {
  it('shows "Not available yet" when the hub answers 501 and drops the controls', async () => {
    hubFor({ 'POST /cameras/cam02/ptz': notYet });
    mountPad();
    tap('Pan left');
    expect(await screen.findByText('Not available yet')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Pan left' })).not.toBeInTheDocument();
  });

  it('explains an unreachable vision node and keeps the pad', async () => {
    const h = hubFor({ 'POST /cameras/cam02/ptz': ({ body }) => ((body as { action: string }).action === 'move' ? apiError(503, 'node_unreachable', 'down') : accepted({ body } as never)) });
    mountPad();
    tap('Pan left');
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot be reached');
    await nap(1200);
    expect(sent(h).filter((b) => b.action === 'move')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeInTheDocument();
  });

  it('says so when the account may not move the camera (403)', async () => {
    hubFor({ 'POST /cameras/cam02/ptz': () => apiError(403, 'forbidden', 'no') });
    mountPad();
    tap('Tilt down');
    expect(await screen.findByRole('alert')).toHaveTextContent('may not move this camera');
  });
});

describe('presets', () => {
  it('lists the presets of the camera and recalls one by its token', async () => {
    const h = hubFor();
    mountPad();
    const list = await screen.findByRole('list', { name: 'Presets' });
    await userEvent.setup().click(within(list).getByRole('button', { name: 'Gate' }));
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    expect(sent(h)[0]).toMatchObject({ action: 'recall_preset', preset_id: 'gate' });
    expect(await screen.findByText('Moving to Gate.')).toBeInTheDocument();
  });

  it('says presets are not available yet on 501 without hiding the pad', async () => {
    hubFor({ 'GET /cameras/cam02/presets': notYet });
    mountPad();
    expect(await screen.findByText('Presets are not available yet.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeInTheDocument();
  });

  it('does not ask for presets a camera does not have', async () => {
    const h = hubFor();
    mountPad(ptzCamera({ presets: false }));
    await new Promise((r) => setTimeout(r, 20));
    expect(h.find('GET', '/cameras/cam02/presets')).toHaveLength(0);
    expect(screen.queryByText('Presets')).not.toBeInTheDocument();
  });

  it('shows an empty list in words', async () => {
    hubFor({ 'GET /cameras/cam02/presets': () => json(200, { presets: [] }) });
    mountPad();
    expect(await screen.findByText('This camera has no presets.')).toBeInTheDocument();
  });
});

describe('saving and removing presets', () => {
  const typeName = (name: string) => userEvent.setup().type(screen.getByLabelText('Preset name'), name);

  it('saves the current position under the trimmed name, clears the field and lists the presets again', async () => {
    const user = userEvent.setup();
    const h = hubFor({
      'POST /cameras/cam02/presets': ({ body }) => json(201, { id: '4', name: (body as { name: string }).name }),
    });
    mountPad();
    await screen.findByRole('list', { name: 'Presets' });
    const save = screen.getByRole('button', { name: 'Save current position' });
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText('Preset name'), '  Driveway ');
    expect(save).toBeEnabled();
    await user.click(save);
    expect(await screen.findByText('Saved preset Driveway.')).toBeInTheDocument();
    expect((h.find('POST', '/cameras/cam02/presets')[0]?.body as unknown)).toEqual({ name: 'Driveway' });
    expect(screen.getByLabelText('Preset name')).toHaveValue('');
    await waitFor(() => expect(h.find('GET', '/cameras/cam02/presets')).toHaveLength(2));
  });

  it('removes a preset from the list and says which one went', async () => {
    const h = hubFor({ 'DELETE /cameras/cam02/presets/gate': () => new Response(null, { status: 204 }) });
    mountPad();
    await screen.findByRole('list', { name: 'Presets' });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Delete preset Gate' }));
    await waitFor(() => expect(h.find('DELETE', '/cameras/cam02/presets/gate')).toHaveLength(1));
    expect(await screen.findByText('Deleted preset Gate.')).toBeInTheDocument();
  });

  it('keeps the typed name and shows the refusal when the camera has no room for another preset', async () => {
    hubFor({ 'POST /cameras/cam02/presets': () => apiError(409, 'presets_full', 'the camera already holds 256 presets') });
    mountPad();
    await screen.findByRole('list', { name: 'Presets' });
    await typeName('Gate 2');
    await userEvent.setup().click(screen.getByRole('button', { name: 'Save current position' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This camera has no free preset slots. Delete a preset first.');
    expect(screen.getByLabelText('Preset name')).toHaveValue('Gate 2');
    expect(screen.getByRole('button', { name: 'Pan left' })).toBeInTheDocument();
  });

  it('shows the save and delete controls only to a user who may move the camera', async () => {
    hubFor();
    mountPad(ptzCamera({ actions: ['view_live', 'view_archive'] }));
    expect(await screen.findByRole('list', { name: 'Presets' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save current position' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Preset name')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Delete preset/ })).not.toBeInTheDocument();
  });
});

describe('where the pad appears', () => {
  function mountApp(hash: string, cam: Camera, routes: Record<string, Handler> = {}) {
    window.location.hash = hash;
    const h = stubHub({
      'GET /me': () => json(200, ME),
      'GET /cameras': () => json(200, { cameras: [cam, { ...camera('cam01', 'Front door') }], next_cursor: null }),
      'GET /cameras/cam02': () => json(200, cam),
      'GET /cameras/cam02/coverage': () => json(200, { camera_id: 'cam02', intervals: [], next_cursor: null }),
      'GET /events': notYet,
      'GET /exports': notYet,
      'POST /cameras/cam02/live': ({ body }) => json(201, liveSession('cam02', (body as { session_id: string }).session_id)),
      'POST /cameras/cam01/live': ({ body }) => json(201, liveSession('cam01', (body as { session_id: string }).session_id)),
      'POST /cameras/cam02/ptz/control': () => json(201, { lease_id: 'f4ac52b9-e1c1-4eb3-b4c3-56a7b8000741', sequence: 1 }),
      'POST /cameras/cam02/ptz': accepted,
      'GET /cameras/cam02/presets': () => json(200, PRESETS),
      ...routes,
    });
    render(
      <AuthProvider>
        <App />
      </AuthProvider>,
    );
    return h;
  }

  const workspace: Record<string, Handler> = {
    'GET /me/settings': () => json(200, { theme: null, scale: null, density: null, layout: 'workspace' }),
  };

  it('workspace: a floating pad that was hidden comes back when its PTZ tab is chosen', async () => {
    const user = userEvent.setup();
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: true, box: null, pinned: false }));
    mountApp('#/camera/cam02', ptzCamera(), workspace);
    await user.click(await screen.findByRole('tab', { name: 'PTZ' }));
    const region = screen.getByRole('region', { name: 'Camera movement' });
    expect(region).not.toHaveAttribute('inert');
    await user.click(within(region).getByRole('button', { name: 'Hide' }));
    expect(region).toHaveAttribute('inert');
    await user.click(screen.getByRole('tab', { name: 'Clips' }));
    await user.click(screen.getByRole('tab', { name: 'PTZ' }));
    expect(region).not.toHaveAttribute('inert');
    expect(screen.getByText('The pad floats over the page.')).toBeInTheDocument();
  });

  it('workspace: a docked pad is shown inside the PTZ tab, and a floating pad can be docked from there', async () => {
    const user = userEvent.setup();
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: false, box: null, pinned: false }));
    mountApp('#/camera/cam02', ptzCamera(), workspace);
    await user.click(await screen.findByRole('tab', { name: 'PTZ' }));
    const tabPanel = document.getElementById('cam-panel-ptz')!;
    expect(tabPanel.contains(screen.getByRole('region', { name: 'Camera movement' }))).toBe(true);
    expect(tabPanel).not.toHaveAttribute('hidden');
  });

  it('workspace: a floating pad leaves a Dock button in its tab, and Dock moves the pad into the tab', async () => {
    const user = userEvent.setup();
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: true, box: null, pinned: false }));
    mountApp('#/camera/cam02', ptzCamera(), workspace);
    await user.click(await screen.findByRole('tab', { name: 'PTZ' }));
    const note = screen.getByText('The pad floats over the page.').parentElement!;
    await user.click(within(note).getByRole('button', { name: 'Dock' }));
    const tabPanel = document.getElementById('cam-panel-ptz')!;
    expect(tabPanel.contains(screen.getByRole('region', { name: 'Camera movement' }))).toBe(true);
    expect(screen.queryByText('The pad floats over the page.')).not.toBeInTheDocument();
  });

  it('is under the video on the camera page for a camera with PTZ and the ptz action', async () => {
    mountApp('#/camera/cam02', ptzCamera());
    expect(await screen.findByRole('region', { name: 'Camera movement' })).toBeInTheDocument();
  });

  it('is hidden when the camera reports no PTZ', async () => {
    mountApp('#/camera/cam02', ptzCamera({ ptz: false }));
    await screen.findByRole('heading', { name: 'Garage' });
    await screen.findByText('Not available yet'); // the clip list has settled
    expect(screen.queryByRole('region', { name: 'Camera movement' })).not.toBeInTheDocument();
  });

  it('is hidden from a user without the ptz action', async () => {
    mountApp('#/camera/cam02', ptzCamera({ actions: ['view_live', 'view_archive'] }));
    await screen.findByRole('heading', { name: 'Garage' });
    await screen.findByText('Not available yet');
    expect(screen.queryByRole('region', { name: 'Camera movement' })).not.toBeInTheDocument();
  });

  it('opens from a tile on the live view, only for cameras that can move, one panel at a time', async () => {
    const user = userEvent.setup();
    mountApp('#/', ptzCamera());
    const grid = await screen.findByRole('list', { name: 'Cameras' });
    await waitFor(() => expect(within(grid).getAllByRole('listitem')).toHaveLength(2));
    const moveButtons = screen.getAllByRole('button', { name: /^Move camera/ });
    expect(moveButtons).toHaveLength(1);
    expect(moveButtons[0]).toHaveAttribute('aria-expanded', 'false');
    await user.click(moveButtons[0] as HTMLElement);
    expect(await screen.findByRole('region', { name: 'Camera movement' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Move camera/ })).toHaveAttribute('aria-expanded', 'true');
    await user.click(screen.getByRole('button', { name: /^Move camera/ }));
    expect(screen.queryByRole('region', { name: 'Camera movement' })).not.toBeInTheDocument();
  });

  it('leaving the camera page sends nothing more: a press has already ended by itself', async () => {
    const user = userEvent.setup();
    const h = mountApp('#/camera/cam02', ptzCamera());
    await screen.findByRole('region', { name: 'Camera movement' });
    tap('Pan left');
    await waitFor(() => expect(sent(h)).toHaveLength(1));
    await user.click(screen.getByRole('link', { name: 'Events' }));
    await nap(50);
    expect(sent(h).map((b) => b.action)).toEqual(['move']);
  });
});

