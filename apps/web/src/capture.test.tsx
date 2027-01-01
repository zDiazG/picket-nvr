import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setCsrfToken } from './api/client.ts';
import { CaptureControl } from './components/CaptureControl.tsx';
import { CSRF, apiError, json, stubHub } from './test/hub.ts';

const ACTIVE = {
  session_id: '5f1d2c3b-4a59-4e7f-8a6b-1c2d3e4f5a6b', camera_id: 'cam01', request_id: '9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b',
  state: 'recording', started_at: new Date().toISOString(), deadline: new Date(Date.now() + 600_000).toISOString(),
  part_seconds: 900, requested_profile: 'main', actual_profile: 'main', fallback_reason: null, stop_reason: null, parts: [],
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  setCsrfToken(null);
});

describe('CaptureControl', () => {
  it('offers a start when no session is active and sends the menu length with a fresh request ID', async () => {
    setCsrfToken(CSRF);
    const hub = stubHub({
      'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
      'POST /cameras/cam01/capture': () => json(201, ACTIVE),
    });
    render(<CaptureControl cameraId="cam01" />);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText('Length'), '5m');
    await user.click(screen.getByRole('button', { name: 'Record' }));
    await waitFor(() => expect(screen.getByText('Recording')).toBeInTheDocument());
    const post = hub.find('POST', '/cameras/cam01/capture')[0];
    expect(post?.body).toMatchObject({ duration_seconds: 300 });
    expect((post?.body as { request_id: string }).request_id).toMatch(/^[0-9a-f-]{36}$/);
  });

  it('shows an active session with its time left and stops it on request', async () => {
    setCsrfToken(CSRF);
    const hub = stubHub({
      'GET /cameras/cam01/capture': () => json(200, ACTIVE),
      'DELETE /cameras/cam01/capture': () => json(200, { ...ACTIVE, state: 'completed', stop_reason: 'user' }),
    });
    render(<CaptureControl cameraId="cam01" />);
    expect(await screen.findByText('Recording')).toBeInTheDocument();
    expect(screen.getByTestId('capture-remaining').textContent).toMatch(/^-\d+:\d\d$/);
    fireEvent.click(screen.getByRole('button', { name: 'Stop recording' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Record' })).toBeInTheDocument());
    expect(hub.find('DELETE', '/cameras/cam01/capture')).toHaveLength(1);
  });

  it('tells the page when a recording runs, so the picture can show the REC dot', async () => {
    setCsrfToken(CSRF);
    stubHub({
      'GET /cameras/cam01/capture': () => json(200, ACTIVE),
      'DELETE /cameras/cam01/capture': () => json(200, { ...ACTIVE, state: 'completed', stop_reason: 'user' }),
    });
    const onActive = vi.fn();
    render(<CaptureControl cameraId="cam01" onActive={onActive} />);
    await waitFor(() => expect(onActive).toHaveBeenLastCalledWith(true));
    fireEvent.click(screen.getByRole('button', { name: 'Stop recording' }));
    await waitFor(() => expect(onActive).toHaveBeenLastCalledWith(false));
  });

  it('asks once when it opens and does not poll while no capture runs', async () => {
    vi.useFakeTimers();
    const hub = stubHub({ 'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none') });
    render(<CaptureControl cameraId="cam01" />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(hub.find('GET', '/cameras/cam01/capture')).toHaveLength(1);
  });

  it('polls the state of a running capture every ten seconds', async () => {
    vi.useFakeTimers();
    const hub = stubHub({ 'GET /cameras/cam01/capture': () => json(200, ACTIVE) });
    render(<CaptureControl cameraId="cam01" />);
    // The first answer starts the poll; the effects run inside this step, before the clock moves on.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    // The first check on open, then one each ten seconds while the recording runs: at 10, 20 and 30 s.
    expect(hub.find('GET', '/cameras/cam01/capture')).toHaveLength(4);
  });

  it('says what the hub refused without showing a code', async () => {
    setCsrfToken(CSRF);
    stubHub({
      'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
      'POST /cameras/cam01/capture': () => apiError(503, 'capture_source_unavailable', 'main is down'),
    });
    render(<CaptureControl cameraId="cam01" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Record' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/main stream of this camera is not available/);
    expect(screen.queryByText('capture_source_unavailable')).toBeNull();
  });

  it('shows a failed request in the standard corner when the control is not drawn yet, not at the top left', async () => {
    setCsrfToken(CSRF);
    stubHub({
      'GET /cameras/cam01/capture': () => apiError(500, 'internal', 'boom'),
    });
    render(<CaptureControl cameraId="cam01" />);
    // A failed status check is information; only a request the user made (start, stop) is an alert.
    const note = await screen.findByRole('status');
    expect(note).toHaveTextContent('The recording request failed.');
    expect(note.style.left).toBe('');
    expect(note.style.top).toBe('');
    expect(note).toHaveClass('right-4');
  });

  it('opens a note beside the control, and above the control when there is no room below', async () => {
    setCsrfToken(CSRF);
    stubHub({
      'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
      'POST /cameras/cam01/capture': () => apiError(500, 'internal', 'boom'),
    });
    render(<CaptureControl cameraId="cam01" />);
    const button = await screen.findByRole('button', { name: 'Record' });
    const group = screen.getByRole('group', { name: 'Manual recording' });
    const place = (top: number) =>
      vi.spyOn(group, 'getBoundingClientRect').mockReturnValue({ left: 300, top, bottom: top + 40, right: 500, width: 200, height: 40, x: 300, y: top, toJSON() {} });
    place(40);
    fireEvent.click(button);
    const below = await screen.findByRole('alert');
    expect(below.style.left).toBe('300px');
    expect(below.style.top).toBe('86px');
    expect(below.style.transform).toBe('');
    place(window.innerHeight - 60);
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole('alert').style.transform).toBe('translateY(-100%)'));
    expect(screen.getByRole('alert').style.top).toBe(`${window.innerHeight - 66}px`);
  });

  it('keeps a failed request as an alert past the note time, and moves it with the control on resize', async () => {
    setCsrfToken(CSRF);
    stubHub({
      'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none'),
      'POST /cameras/cam01/capture': () => apiError(500, 'internal', 'boom'),
    });
    render(<CaptureControl cameraId="cam01" />);
    const button = await screen.findByRole('button', { name: 'Record' });
    const group = screen.getByRole('group', { name: 'Manual recording' });
    let top = 40;
    vi.spyOn(group, 'getBoundingClientRect').mockImplementation(() => ({ left: 300, top, bottom: top + 40, right: 500, width: 200, height: 40, x: 300, y: top, toJSON() {} }));
    fireEvent.click(button);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The recording request failed.');
    // Past the time an information note stays (12 s): the alert is still there.
    vi.useFakeTimers();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(screen.getByRole('alert')).toHaveTextContent('The recording request failed.');
    top = 200;
    act(() => {
      window.dispatchEvent(new Event('resize'));
    });
    expect(screen.getByRole('alert').style.top).toBe('246px');
    vi.useRealTimers();
  });

  it('keeps the start disabled for an invalid custom length', async () => {
    setCsrfToken(CSRF);
    stubHub({ 'GET /cameras/cam01/capture': () => apiError(404, 'capture_not_active', 'none') });
    render(<CaptureControl cameraId="cam01" />);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText('Length'), 'custom');
    const amount = screen.getByLabelText('Amount');
    await user.clear(amount);
    await user.type(amount, '900');
    expect(screen.getByRole('button', { name: 'Record' })).toBeDisabled();
    expect(screen.getByText(/From 5 seconds to 8 hours/)).toBeInTheDocument();
  });
});
