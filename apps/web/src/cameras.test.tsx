import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, SESSION, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const SECRET = 'not-a-real-secret-9f3';

function mount(hash: string) {
  window.location.hash = hash;
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const nodes = () =>
  json(200, {
    nodes: [
      { node_id: 'storage-1', role: 'storage', enabled: true, state: 'reachable' },
      { node_id: 'vision-1', role: 'vision', enabled: true, state: 'reachable' },
    ],
  });

const probeResult = {
  probed_by_node_id: 'storage-1',
  device: { manufacturer: 'Example', model: 'Cam-1' },
  profiles: [
    { token: 'p1', name: 'Main', codec: 'h264', width: 1920, height: 1080, frame_rate: 15 },
    { token: 'p2', name: 'Sub', codec: 'h264', width: 640, height: 360, frame_rate: 10 },
  ],
  capabilities: { ptz: false, zoom: false, presets: false, audio: true },
  suggested: { main: 'p1', sub: 'p2' },
};
const testOk = { node_id: 'storage-1', ok: true, codec: 'h264', width: 640, height: 360, frame_rate: 10, duration_ms: 2100 };

function hub(roles: string[], routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: [camera('cam01', 'Front door'), camera('cam02', 'Garage')], next_cursor: null }),
    'GET /nodes': nodes,
    ...routes,
  });
}

type U = ReturnType<typeof userEvent.setup>;

async function fillCamera(u: U) {
  await u.type(await screen.findByLabelText('Name'), 'Back Garden');
  await u.type(screen.getByLabelText(/Address/), '192.0.2.10:554');
  await u.click(screen.getByRole('button', { name: 'Next' }));
}
async function fillLogin(u: U) {
  await u.type(screen.getByLabelText('User name'), 'viewer');
  await u.type(screen.getByLabelText('Password'), SECRET);
  await u.click(screen.getByRole('button', { name: 'Next' }));
}

describe('add camera wizard', () => {
  it('suggests an ID from the name and blocks Next until name, ID and a plain host are valid', async () => {
    const u = userEvent.setup();
    hub(['admin']);
    mount('#/cameras/new');
    const next = await screen.findByRole('button', { name: 'Next' });
    expect(next).toBeDisabled();
    await u.type(screen.getByLabelText('Name'), 'Back Garden');
    expect(screen.getByLabelText(/^ID/)).toHaveValue('back-garden');
    await u.type(screen.getByLabelText(/Address/), 'rtsp://192.0.2.10/stream');
    expect(screen.getByRole('alert')).toHaveTextContent(/No scheme or path/);
    expect(next).toBeDisabled();
    await u.clear(screen.getByLabelText(/Address/));
    await u.type(screen.getByLabelText(/Address/), '192.0.2.10:554');
    expect(next).toBeEnabled();
    await u.clear(screen.getByLabelText(/^ID/));
    await u.type(screen.getByLabelText(/^ID/), 'Bad ID');
    expect(next).toBeDisabled();
  });

  it('says what is missing while Next is disabled, and drops the reason once it can be pressed', async () => {
    const u = userEvent.setup();
    hub(['admin']);
    mount('#/cameras/new');
    const next = await screen.findByRole('button', { name: 'Next' });
    expect(next).toHaveAccessibleDescription('Enter a name, an ID and an address to continue.');
    await u.type(screen.getByLabelText('Name'), 'Back Garden');
    await u.type(screen.getByLabelText(/Address/), '192.0.2.10:554');
    expect(next).toBeEnabled();
    expect(next).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByText('Enter a name, an ID and an address to continue.')).toBeNull();
  });

  it('probes, tests the sub profile by default, then saves with the login sent once and cleared', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () =>
        json(201, {
          status: 'complete',
          camera: camera('back-garden', 'Back Garden'),
          nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }],
        }),
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);

    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    expect(await screen.findByText(/2 streams/)).toBeInTheDocument();
    expect(screen.getByText(/Main: h264, 1920x1080/)).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Sub, the low profile/ })).toBeChecked();
    expect(h.find('POST', '/cameras/probe')[0]?.body).toEqual({
      connection: { address: '192.0.2.10:554', username: 'viewer', password: SECRET },
    });

    await u.click(screen.getByRole('button', { name: 'Test this stream' }));
    expect(await screen.findByRole('status')).toHaveTextContent(/The sub stream on storage-1 works: h264 640x360/);
    expect(h.find('POST', '/cameras/test')[0]?.body).toEqual({
      node_id: 'storage-1',
      connection: { address: '192.0.2.10:554', username: 'viewer', password: SECRET },
      profile: 'sub',
    });

    // Changing the profile drops the test result's standing.
    await u.click(screen.getByRole('radio', { name: /Main, the full profile/ }));
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    await u.click(screen.getByRole('radio', { name: /Sub, the low profile/ }));
    await u.click(screen.getByRole('button', { name: 'Next' }));

    expect(document.body.textContent).not.toContain(SECRET);
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    expect(await screen.findByText(/Camera added: every node accepted/)).toBeInTheDocument();
    expect(h.find('POST', '/cameras')[0]?.body).toEqual({
      id: 'back-garden',
      name: 'Back Garden',
      connection: { address: '192.0.2.10:554', username: 'viewer', password: SECRET },
      storage: { node_id: 'storage-1', profile: 'sub' },
    });
    expect(document.body.textContent).not.toContain(SECRET);
    expect(screen.getByRole('link', { name: 'Open camera' })).toHaveAttribute('href', '#/cameras/back-garden');
  });

  it('sends use_login_of and no secret when another camera supplies the login', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], { 'POST /cameras/probe': () => json(200, probeResult) });
    mount('#/cameras/new');
    await fillCamera(u);
    await u.click(screen.getByRole('radio', { name: 'Use the login of another camera' }));
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    const select = (await screen.findByRole('option', { name: 'Garage' })).parentElement as HTMLSelectElement;
    await u.selectOptions(select, 'cam02');
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await screen.findByText(/2 streams/);
    expect(h.find('POST', '/cameras/probe')[0]?.body).toEqual({ connection: { address: '192.0.2.10:554', use_login_of: 'cam02' } });
  });

  it('shows a failed stream test with the node message and keeps Next disabled', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () =>
        json(200, { node_id: 'storage-1', ok: false, duration_ms: 5000, failure: { code: 'stream_unreadable', message: 'No video arrived.' } }),
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await u.click(await screen.findByRole('button', { name: 'Test this stream' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The sub stream failed on storage-1: No video arrived. [stream_unreadable]');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('a failed main test does not block saving with the sub profile, and says which profile is untested', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': ({ body }) => {
        const profile = (body as { profile: string }).profile;
        return profile === 'main'
          ? json(200, { node_id: 'storage-1', ok: false, mode: 'restreamer', duration_ms: 900,
              failure: { code: 'stream_unreadable', message: 'the stream could not be read', request_id: 'r1' } })
          : json(200, testOk);
      },
      'POST /cameras': () =>
        json(201, {
          status: 'complete',
          camera: camera('back-garden', 'Back Garden'),
          nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }],
        }),
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await u.click(await screen.findByRole('radio', { name: /Main, the full profile/ }));
    await u.click(screen.getByRole('button', { name: 'Test this stream' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The main stream failed on storage-1');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();

    await u.click(screen.getByRole('radio', { name: /Sub, the low profile/ }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Test the sub stream before continuing.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();

    await u.click(screen.getByRole('button', { name: 'Test this stream' }));
    expect(await screen.findByRole('status')).toHaveTextContent('The sub stream on storage-1 works');
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    expect(await screen.findByText(/Camera added: every node accepted/)).toBeInTheDocument();
    expect(h.find('POST', '/cameras')[0]?.body).toMatchObject({ storage: { profile: 'sub' } });
  });

  it('says so when the probe is refused', async () => {
    const u = userEvent.setup();
    hub(['admin'], { 'POST /cameras/probe': () => apiError(503, 'node_unreachable', 'raw') });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The storage node cannot be reached right now. Nothing was changed.');
  });

  it('reports a 207 partial result per node and does not call it success', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () =>
        json(207, {
          status: 'partial',
          camera: camera('back-garden', 'Back Garden'),
          nodes: [
            { node_id: 'storage-1', role: 'storage', outcome: 'accepted' },
            { node_id: 'vision-1', role: 'vision', outcome: 'refused', code: 'not_supported', message: 'this hub does not manage vision nodes yet' },
          ],
        }),
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await u.click(await screen.findByRole('button', { name: 'Test this stream' }));
    await screen.findByText(/works:/);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Camera not fully added: only some nodes accepted. The ones that did were not rolled back.');
    const items = within(screen.getByRole('list', { name: 'Node results' })).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('storage-1 (storage): Accepted');
    expect(items[1]).toHaveTextContent('vision-1 (vision): Refused [not_supported]');
    expect(items[1]).toHaveTextContent('this hub does not manage vision nodes yet');
    expect(screen.queryByText(/Camera added/)).not.toBeInTheDocument();
  });

  it('clears the login when the save is refused and asks for it again', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () => apiError(409, 'camera_exists', 'raw'),
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await u.click(await screen.findByRole('button', { name: 'Test this stream' }));
    await screen.findByText(/works:/);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('A camera with this ID already exists. Choose another ID.');
    expect(screen.getByRole('button', { name: 'Save camera' })).toBeDisabled();
    expect(screen.getByText(/The login was cleared/)).toBeInTheDocument();
    await u.click(screen.getByRole('button', { name: 'Back' }));
    await u.click(screen.getByRole('button', { name: 'Back' }));
    expect(screen.getByLabelText('Password')).toHaveValue('');
  });

  it('asks for the password once when the hub wants a recent sign-in, then repeats the request', async () => {
    const u = userEvent.setup();
    let recent = false;
    const h = hub(['admin'], {
      'POST /cameras/probe': () => (recent ? json(200, probeResult) : apiError(403, 'recent_sign_in_required')),
      'POST /session/reauth': () => {
        recent = true;
        return json(200, SESSION);
      },
    });
    mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    const dialog = await screen.findByRole('dialog', { name: 'Confirm your password' });
    await u.type(within(dialog).getByLabelText('Password'), 'account password');
    await u.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByText(/2 streams/)).toBeInTheDocument();
    expect(h.find('POST', '/cameras/probe')).toHaveLength(2);
  });

  it('is closed to an operator', async () => {
    hub(['operator']);
    mount('#/cameras/new');
    expect(await screen.findByText('Not found')).toBeInTheDocument();
  });
});

describe('camera settings', () => {
  const detail = (extra: Record<string, unknown> = {}) => ({
    ...camera('cam01', 'Front door'),
    storage_profile: 'sub',
    nodes: { vision_node_id: null, storage_node_id: 'storage-1' },
    ...extra,
  });

  it('sends only what changed: the name and the profile', async () => {
    const u = userEvent.setup();
    let current = detail();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, current),
      'PATCH /cameras/cam01': ({ body }) => {
        current = detail({ name: (body as { name?: string }).name ?? current.name, storage_profile: 'main' });
        return json(200, current);
      },
    });
    mount('#/cameras/cam01');
    const name = await screen.findByLabelText('Name');
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
    expect(screen.getByRole('radio', { name: /Sub, the low profile/ })).toBeChecked();
    await u.clear(name);
    await u.type(name, 'Front gate');
    await u.click(screen.getByRole('radio', { name: /Main, the full profile/ }));
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(h.find('PATCH', '/cameras/cam01')[0]?.body).toEqual({ name: 'Front gate', storage_profile: 'main' });
    await waitFor(() => expect(screen.getByRole('radio', { name: /Main, the full profile/ })).toBeChecked());
  });

  it('sends a PTZ behavior only when one is chosen, and clears the choice after saving', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PATCH /cameras/cam01': () => json(200, detail()),
    });
    mount('#/cameras/cam01');
    const select = await screen.findByRole('combobox', { name: /PTZ behavior/ });
    expect(select).toHaveValue('');
    await u.selectOptions(select, 'timed-step-ptz');
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(h.find('PATCH', '/cameras/cam01')[0]?.body).toEqual({ ptz_profile: 'timed-step-ptz' });
    expect(select).toHaveValue('');
  });

  it('shows the stored PTZ behavior and sends nothing until a different one is chosen', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail({ ptz_profile: 'timed-step-ptz' })),
      'PATCH /cameras/cam01': () => json(200, detail({ ptz_profile: 'timed-step-ptz' })),
    });
    mount('#/cameras/cam01');
    const select = await screen.findByRole('combobox', { name: /PTZ behavior/ });
    expect(select).toHaveValue('timed-step-ptz');
    expect(screen.queryByRole('option', { name: 'No change' })).toBeNull();
    await u.selectOptions(select, 'standard');
    await u.selectOptions(select, 'timed-step-ptz');
    expect(select).toHaveValue('timed-step-ptz');
    // Nothing differs from the stored behavior, so the form has nothing to save.
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
    expect(h.find('PATCH', '/cameras/cam01')).toHaveLength(0);
  });

  it('shows the node refusal of a profile change in plain words', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PATCH /cameras/cam01': () => apiError(422, 'stream_unreadable', 'The camera did not send video on the main profile.'),
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('radio', { name: /Main, the full profile/ }));
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The camera did not send video on the main profile.');
  });

  it('replaces the login, clears the fields and reports a partial result', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PUT /cameras/cam01/credentials': () =>
        json(200, {
          status: 'partial',
          camera: null,
          nodes: [
            { node_id: 'storage-1', role: 'storage', outcome: 'accepted' },
            { node_id: 'vision-1', role: 'vision', outcome: 'unreachable', code: 'node_unreachable', message: 'cannot be reached' },
          ],
        }),
    });
    mount('#/cameras/cam01');
    await u.type(await screen.findByLabelText('New user name'), 'admin');
    await u.type(screen.getByLabelText('New password'), SECRET);
    await u.click(screen.getByRole('button', { name: 'Change login' }));
    expect(await screen.findByText(/Login changed: only some nodes accepted/)).toBeInTheDocument();
    expect(h.find('PUT', '/cameras/cam01/credentials')[0]?.body).toEqual({ username: 'admin', password: SECRET });
    expect(screen.getByLabelText('New password')).toHaveValue('');
    expect(screen.getByLabelText('New user name')).toHaveValue('');
    expect(document.body.textContent).not.toContain(SECRET);
    expect(screen.getByRole('list', { name: 'Node results' })).toHaveTextContent('vision-1 (vision): Not reachable [node_unreachable]');
  });

  it('can take the login of another camera', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PUT /cameras/cam01/credentials': () =>
        json(200, { status: 'complete', camera: detail(), nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }] }),
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('radio', { name: 'Use the login of another camera' }));
    const select = (await screen.findByRole('option', { name: 'Garage' })).parentElement as HTMLSelectElement;
    expect(within(select).queryByRole('option', { name: 'Front door' })).not.toBeInTheDocument();
    await u.selectOptions(select, 'cam02');
    await u.click(screen.getByRole('button', { name: 'Change login' }));
    expect(await screen.findByText('Login changed: every node accepted.')).toBeInTheDocument();
    expect(h.find('PUT', '/cameras/cam01/credentials')[0]?.body).toEqual({ use_login_of: 'cam02' });
  });

  // The hub never returns the address. It refuses a host change without a login (422 login_required) and writes nothing.
  const hostRefusal = ({ body }: { body: unknown }) => {
    const b = body as Record<string, unknown>;
    if (b.address === 'nvr.local:554' && !('username' in b) && !('use_login_of' in b)) {
      return apiError(422, 'login_required', 'The address changes the host: give a login.');
    }
    return json(200, detail());
  };
  /** The details form, the one that holds the address field and its Save button. */
  const detailsForm = () => screen.getByRole('button', { name: 'Save changes' }).closest('form') as HTMLElement;

  it('asks for a login when the hub refuses a host change, and sends it with the address', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PATCH /cameras/cam01': hostRefusal,
    });
    mount('#/cameras/cam01');
    await u.type(await screen.findByLabelText('Address (host or host:port)'), 'nvr.local:554');
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The address now points to another host.');
    const form = detailsForm();
    expect(within(form).getByLabelText('New user name')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
    await u.type(within(form).getByLabelText('New user name'), 'admin');
    await u.type(within(form).getByLabelText('New password'), SECRET);
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled();
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(h.find('PATCH', '/cameras/cam01').map((c) => c.body)).toEqual([
      { address: 'nvr.local:554' },
      { address: 'nvr.local:554', username: 'admin', password: SECRET },
    ]);
    expect(within(detailsForm()).queryByLabelText('New password')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('takes the login of another camera for a host change', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PATCH /cameras/cam01': hostRefusal,
    });
    mount('#/cameras/cam01');
    await u.type(await screen.findByLabelText('Address (host or host:port)'), 'nvr.local:554');
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    await screen.findByRole('alert');
    const form = detailsForm();
    await u.click(within(form).getByRole('radio', { name: 'Use the login of another camera' }));
    await u.selectOptions(within(form).getByRole('combobox', { name: 'Camera' }), 'cam02');
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(h.find('PATCH', '/cameras/cam01').map((c) => c.body)).toEqual([
      { address: 'nvr.local:554' },
      { address: 'nvr.local:554', use_login_of: 'cam02' },
    ]);
  });

  it('needs no login fields for a port change the hub accepts on the same host', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'PATCH /cameras/cam01': () => json(200, detail()),
    });
    mount('#/cameras/cam01');
    await u.type(await screen.findByLabelText('Address (host or host:port)'), 'nvr.local:8554');
    await u.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(h.find('PATCH', '/cameras/cam01')[0]?.body).toEqual({ address: 'nvr.local:8554' });
    expect(within(detailsForm()).queryByLabelText('New user name')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('is not offered to an operator', async () => {
    hub(['operator'], { 'GET /cameras/cam01': () => json(200, detail()) });
    mount('#/cameras/cam01');
    await screen.findByRole('heading', { name: 'Front door' });
    expect(screen.queryByRole('button', { name: 'Change login' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save changes' })).not.toBeInTheDocument();
  });
});

describe('removing a camera', () => {
  const detail = () => ({ ...camera('cam01', 'Front door'), storage_profile: 'sub', nodes: { vision_node_id: null, storage_node_id: 'storage-1' } });
  const node = (outcome: string, extra: object = {}) => ({ node_id: 'storage-1', role: 'storage', outcome, ...extra });

  it('says what happens to the footage before it removes anything, and sends keep_footage=true', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'DELETE /cameras/cam01': () => json(200, { status: 'complete', camera: null, nodes: [node('accepted')] }),
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    const box = screen.getByRole('group', { name: 'Remove Front door?' });
    expect(box).toHaveTextContent('Footage stays.');
    expect(box).toHaveTextContent('until retention removes them');
    expect(h.find('DELETE', '/cameras/cam01')).toHaveLength(0);

    await u.click(within(box).getByRole('button', { name: 'Remove camera' }));
    expect(await screen.findByRole('heading', { name: 'Camera removed' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Its footage stays under retention.');
    const del = h.calls.find((c) => c.method === 'DELETE' && c.path === '/cameras/cam01');
    expect(del).toBeDefined();
    expect(h.calls.filter((c) => c.method === 'DELETE')).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Back to cameras' })).toHaveAttribute('href', '#/cameras');
  });

  it('puts keep_footage=true in the query', async () => {
    const u = userEvent.setup();
    const urls: string[] = [];
    hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'DELETE /cameras/cam01': ({ url }) => {
        urls.push(url.search);
        return json(200, { status: 'complete', camera: null, nodes: [node('accepted')] });
      },
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    await u.click(screen.getByRole('button', { name: 'Remove camera' }));
    await screen.findByRole('heading', { name: 'Camera removed' });
    expect(urls).toEqual(['?keep_footage=true']);
  });

  it('can be cancelled and returns focus to the button that asked', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], { 'GET /cameras/cam01': () => json(200, detail()) });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    await u.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remove camera...' })).toHaveFocus());
    expect(h.calls.filter((c) => c.method === 'DELETE')).toHaveLength(0);
  });

  it('shows a 207 per node, says the camera is unchanged, and lets the admin try again', async () => {
    const u = userEvent.setup();
    let answers = 0;
    const h = hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'DELETE /cameras/cam01': () => {
        answers++;
        return answers === 1
          ? json(207, { status: 'failed', camera: detail(), nodes: [node('unreachable', { code: 'node_unreachable', message: 'storage did not answer' })] })
          : json(200, { status: 'complete', camera: null, nodes: [node('accepted')] });
      },
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    await u.click(screen.getByRole('button', { name: 'Remove camera' }));
    const list = await screen.findByRole('list', { name: 'Node results' });
    expect(list).toHaveTextContent('storage-1 (storage): Not reachable [node_unreachable]');
    expect(screen.getByText('The camera is unchanged. You can try again.')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Camera removed' })).not.toBeInTheDocument();
    await u.click(screen.getByRole('button', { name: 'Remove camera' }));
    expect(await screen.findByRole('heading', { name: 'Camera removed' })).toBeInTheDocument();
    expect(h.calls.filter((c) => c.method === 'DELETE')).toHaveLength(2);
  });

  it('explains a camera that a configuration file defines', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'DELETE /cameras/cam01': () => apiError(409, 'defined_by_operator', 'pinned'),
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    await u.click(screen.getByRole('button', { name: 'Remove camera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('A configuration file defines this camera');
    expect(screen.queryByRole('heading', { name: 'Camera removed' })).not.toBeInTheDocument();
  });

  it('asks for the password again when the hub wants a recent sign-in, then repeats the request', async () => {
    const u = userEvent.setup();
    let tries = 0;
    hub(['admin'], {
      'GET /cameras/cam01': () => json(200, detail()),
      'POST /session/reauth': () => json(200, SESSION),
      'DELETE /cameras/cam01': () => {
        tries++;
        return tries === 1 ? apiError(403, 'recent_sign_in_required', 'confirm') : json(200, { status: 'complete', camera: null, nodes: [node('accepted')] });
      },
    });
    mount('#/cameras/cam01');
    await u.click(await screen.findByRole('button', { name: 'Remove camera...' }));
    await u.click(screen.getByRole('button', { name: 'Remove camera' }));
    await u.type(await screen.findByLabelText(/Password/), 'a-password-123');
    await u.click(screen.getByRole('button', { name: /Confirm/ }));
    expect(await screen.findByRole('heading', { name: 'Camera removed' })).toBeInTheDocument();
    expect(tries).toBe(2);
  });

  it('is not offered to an operator', async () => {
    hub(['operator'], { 'GET /cameras/cam01': () => json(200, detail()) });
    mount('#/cameras/cam01');
    await screen.findByRole('heading', { name: 'Front door' });
    expect(screen.queryByRole('button', { name: 'Remove camera...' })).not.toBeInTheDocument();
  });
});

describe('port discovery in the add-camera wizard', () => {
  const found = {
    address: '192.0.2.10',
    onvif_port: 5000,
    ports: [
      { port: 554, protocol: 'rtsp', function: 'RTSP stream control', detail: 'RTSP/1.0 200 OK' },
      { port: 5000, protocol: 'onvif', function: 'ONVIF device service', detail: '' },
    ],
  };

  async function typeBareAddress(u: U) {
    await u.type(await screen.findByLabelText('Name'), 'Back Garden');
    await u.type(screen.getByLabelText(/Address/), '192.0.2.10');
  }

  it('a probe of a host typed without a port adopts the ONVIF port it found for the stream test and the save', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'POST /cameras/probe': () => json(200, { ...probeResult, discovery: { address: '192.0.2.10:5000', onvif_port: 5000, ports: found.ports } }),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () => json(201, { status: 'complete', camera: camera('back-garden', 'Back Garden'), nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }] }),
    });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    expect(await screen.findByText(/Probed by/)).toBeInTheDocument();
    expect(screen.getByText('Address: 192.0.2.10:5000')).toBeInTheDocument();
    await u.click(screen.getByRole('button', { name: 'Test this stream' }));
    await screen.findByText(/works:/);
    expect(h.find('POST', '/cameras/test')[0]?.body).toMatchObject({ connection: { address: '192.0.2.10:5000' } });
  });

  it('lists the open ports of a host typed without a port', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], { 'POST /cameras/discover': () => json(200, found) });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Find ports' }));
    const items = within(await screen.findByRole('list', { name: 'Open ports' })).getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('554 rtsp, RTSP stream control (RTSP/1.0 200 OK)');
    expect(items[1]).toHaveTextContent('5000 onvif, ONVIF device service');
    expect(h.find('POST', '/cameras/discover')[0]?.body).toEqual({ address: '192.0.2.10' });
  });

  it('fills the address with host:port when an ONVIF port answers', async () => {
    const u = userEvent.setup();
    hub(['admin'], { 'POST /cameras/discover': () => json(200, found) });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Find ports' }));
    expect(await screen.findByRole('status')).toHaveTextContent('ONVIF answers on port 5000. The address now holds 192.0.2.10:5000.');
    expect(screen.getByLabelText(/Address/)).toHaveValue('192.0.2.10:5000');
    expect(screen.queryByRole('button', { name: 'Find ports' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('leaves the address alone when no ONVIF port answers', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'POST /cameras/discover': () => json(200, { address: '192.0.2.10', onvif_port: null, ports: [] }),
    });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Find ports' }));
    expect(await screen.findByText(/No known camera port answered on 192.0.2.10/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Address/)).toHaveValue('192.0.2.10');
  });

  it('offers no Find ports action for an address that already has a port', async () => {
    const u = userEvent.setup();
    hub(['admin']);
    mount('#/cameras/new');
    await u.type(await screen.findByLabelText('Name'), 'Back Garden');
    await u.type(screen.getByLabelText(/Address/), '192.0.2.10:554');
    expect(screen.queryByRole('button', { name: 'Find ports' })).not.toBeInTheDocument();
  });

  it('shows a discovery failure in plain words', async () => {
    const u = userEvent.setup();
    hub(['admin'], { 'POST /cameras/discover': () => apiError(503, 'node_unreachable', 'raw') });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Find ports' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The storage node cannot be reached right now. Nothing was changed.');
  });

  it('explains port_required from a save in plain words and keeps the wizard open', async () => {
    const u = userEvent.setup();
    const h = hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () =>
        json(207, {
          status: 'failed',
          camera: null,
          nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'refused', code: 'port_required', message: 'give host:port' }],
        }),
    });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await u.click(await screen.findByRole('button', { name: 'Test this stream' }));
    await screen.findByText(/works:/);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The address needs a port. Add the port the camera listens on, or use Find ports to look for it.',
    );
    expect(h.find('POST', '/cameras')[0]?.body).toMatchObject({ connection: { address: '192.0.2.10' } });
    expect(screen.queryByRole('link', { name: 'Back to cameras' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Back' })).toBeEnabled();
  });

  it('explains onvif_port_not_found from a probe in plain words', async () => {
    const u = userEvent.setup();
    hub(['admin'], { 'POST /cameras/probe': () => apiError(422, 'onvif_port_not_found', 'raw') });
    mount('#/cameras/new');
    await typeBareAddress(u);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'No ONVIF port answered on this address. Check the address and the camera, then try again.',
    );
  });
});

describe('recent addresses in the add-camera wizard', () => {
  beforeEach(() => localStorage.clear());

  it('lists an address after a successful save, and clicking it fills host and port', async () => {
    const u = userEvent.setup();
    hub(['admin'], {
      'POST /cameras/probe': () => json(200, probeResult),
      'POST /cameras/test': () => json(200, testOk),
      'POST /cameras': () =>
        json(201, {
          status: 'complete',
          camera: camera('back-garden', 'Back Garden'),
          nodes: [{ node_id: 'storage-1', role: 'storage', outcome: 'accepted' }],
        }),
    });
    const first = mount('#/cameras/new');
    await fillCamera(u);
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await screen.findByText(/2 streams/);
    await u.click(screen.getByRole('button', { name: 'Test this stream' }));
    await screen.findByText(/works:/);
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await u.click(screen.getByRole('button', { name: 'Save camera' }));
    await screen.findByText(/Camera added/);
    first.unmount();

    mount('#/cameras/new');
    await u.type(await screen.findByLabelText('Name'), 'Driveway');
    const recent = screen.getByRole('list', { name: 'Recent addresses' });
    await u.click(within(recent).getByRole('button', { name: '192.0.2.10:554' }));
    expect(screen.getByLabelText(/Address/)).toHaveValue('192.0.2.10:554');
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('shows stored entries newest first and fills host and port from the one clicked', async () => {
    const u = userEvent.setup();
    localStorage.setItem(
      'picket.cameraAddresses',
      JSON.stringify([
        { host: '192.0.2.21', port: 554, savedAt: 1 },
        { host: '192.0.2.20', port: 8000, savedAt: 2 },
      ]),
    );
    hub(['admin']);
    mount('#/cameras/new');
    const recent = await screen.findByRole('list', { name: 'Recent addresses' });
    expect(within(recent).getAllByRole('button').map((b) => b.textContent)).toEqual(['192.0.2.20:8000', '192.0.2.21:554']);
    await u.type(screen.getByLabelText('Name'), 'Gate');
    await u.click(within(recent).getByRole('button', { name: '192.0.2.21:554' }));
    expect(screen.getByLabelText(/Address/)).toHaveValue('192.0.2.21:554');
  });

  it('records nothing when a probe of a bare host resolves no port', async () => {
    const u = userEvent.setup();
    hub(['admin'], { 'POST /cameras/probe': () => json(200, probeResult) });
    mount('#/cameras/new');
    await u.type(await screen.findByLabelText('Name'), 'Gate');
    await u.type(screen.getByLabelText(/Address/), '198.51.100.9');
    await u.click(screen.getByRole('button', { name: 'Next' }));
    await fillLogin(u);
    await u.click(screen.getByRole('button', { name: 'Probe camera' }));
    await screen.findByText(/2 streams/);
    expect(localStorage.getItem('picket.cameraAddresses')).toBeNull();
    expect(screen.queryByRole('list', { name: 'Recent addresses' })).not.toBeInTheDocument();
  });
});
