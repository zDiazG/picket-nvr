import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { DEFAULT_MOTION } from './lib/motion.ts';
import { captureDefault, setCaptureDefault } from './lib/capture.ts';
import { browserTimeZone, displayTimeZone, setInstanceTimeZone } from './lib/time.ts';
import { ME, json, stubHub, type Handler } from './test/hub.ts';

const CAPTURE = { default_part_seconds: 900, default_duration_seconds: 1800 };

function appearance(change: Record<string, unknown> = {}) {
  return { default_theme: 'graphite', default_scale: 100, accent: null, locked: false, palettes: [], motion: DEFAULT_MOTION,
    time_zone: 'Asia/Tokyo', capture: CAPTURE, ...change };
}

function hub(roles: string[], routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, appearance()),
    'GET /me/settings': () => json(200, { theme: null, scale: null, camera_layout: { group_id: null, columns: null }, motion: null }),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    ...routes,
  });
}

function mount() {
  window.location.hash = '#/settings/general';
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

beforeEach(() => setCsrfToken(null));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setInstanceTimeZone(null);
  setCaptureDefault(null);
});

describe('instance time', () => {
  it('shows times in the instance zone and starts recordings on the instance length once loaded', async () => {
    hub(['admin'], { 'GET /settings/appearance': () => json(200, appearance({ capture: { default_part_seconds: 600, default_duration_seconds: 3600 } })) });
    mount();
    await waitFor(() => expect(displayTimeZone()).toBe('Asia/Tokyo'));
    expect(captureDefault()).toBe(3600);
  });

  it('lets an admin pick a typed zone and the recording defaults, and saves only those', async () => {
    const user = userEvent.setup();
    const stub = hub(['admin'], { 'PUT /settings/appearance': ({ body }) => json(200, { ...appearance(), ...(body as object) }) });
    mount();
    const zone = await screen.findByRole('combobox', { name: 'Time zone' });
    await waitFor(() => expect(zone).toHaveValue('Asia/Tokyo'));
    await user.selectOptions(zone, 'other');
    const typed = screen.getByRole('textbox', { name: 'IANA name' });
    await user.type(typed, 'Mars/Olympus_Mons');
    expect(screen.getByText(/does not know that zone/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    await user.clear(typed);
    await user.type(typed, 'Europe/Madrid');
    await user.clear(screen.getByRole('textbox', { name: 'Recording length' }));
    await user.type(screen.getByRole('textbox', { name: 'Recording length' }), '20');
    await user.clear(screen.getByRole('textbox', { name: 'Part length in minutes' }));
    await user.type(screen.getByRole('textbox', { name: 'Part length in minutes' }), '10');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(stub.find('PUT', '/settings/appearance')).toHaveLength(1));
    const body = stub.find('PUT', '/settings/appearance')[0]?.body as Record<string, unknown>;
    expect(body.time_zone).toBe('Europe/Madrid');
    expect(body.capture).toEqual({ default_part_seconds: 600, default_duration_seconds: 1200 });
    expect(body).not.toHaveProperty('motion');
    expect(await screen.findByRole('status')).toHaveTextContent('Saved.');
    await waitFor(() => expect(displayTimeZone()).toBe('Europe/Madrid'));
  });

  it('shows an operator the zone in use without the form', async () => {
    hub(['operator']);
    mount();
    expect(await screen.findByText(/Times on this hub are shown in Asia\/Tokyo/)).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Time zone' })).not.toBeInTheDocument();
  });

  it('falls back to the browser zone when the hub has none', async () => {
    hub(['viewer'], { 'GET /settings/appearance': () => json(200, appearance({ time_zone: undefined })) });
    mount();
    await waitFor(() => expect(displayTimeZone()).toBe(browserTimeZone()));
  });
});
