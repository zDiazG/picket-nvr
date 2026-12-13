import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { ME, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const SECRET = 'not-a-real-secret-import-77';

const nodes = () =>
  json(200, {
    nodes: [
      { node_id: 'storage-1', role: 'storage', enabled: true, state: 'reachable' },
      { node_id: 'vision-1', role: 'vision', enabled: true, state: 'reachable' },
    ],
  });
const accepted = { node_id: 'storage-1', role: 'storage', outcome: 'accepted' };
const created = () => json(201, { status: 'complete', camera: null, nodes: [accepted] });

function hub(routes: Record<string, Handler> = {}, roles = ['admin'], existing = [camera('cam01', 'Front door'), camera('cam02', 'Garage')]) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles }),
    'GET /cameras': () => json(200, { cameras: existing.map((c) => ({ ...c, storage_profile: 'sub' })), next_cursor: null }),
    'GET /nodes': nodes,
    ...routes,
  });
}

function mount() {
  window.location.hash = '#/cameras/import';
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

const paste = (text: string) => fireEvent.change(screen.getByLabelText(/Paste a whole configuration/), { target: { value: text } });
/** Everything the page shows except the box the user typed or pasted into. */
function pageText(): string {
  const copy = document.body.cloneNode(true) as HTMLElement;
  copy.querySelectorAll('textarea').forEach((t) => t.remove());
  return copy.textContent ?? '';
}
const textarea = () => screen.getByLabelText(/Paste a whole configuration/) as HTMLTextAreaElement;

const NEW_CAMS = `[[camera]]
id = "back-garden"
name = "Back garden"
onvif = "192.0.2.50:5000"
profile = "main"
username = "viewer"
password = "${SECRET}"

[[camera]]
id = "cam01"
name = "Front gate"
onvif = "192.0.2.21:5000"
`;

beforeEach(() => {
  resetHls();
  setCsrfToken(null);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('import configuration', () => {
  it('is reached from the cameras list and from the add-camera page, for admins only', async () => {
    const u = userEvent.setup();
    hub();
    window.location.hash = '#/cameras';
    const { unmount } = render(<AuthProvider><App /></AuthProvider>);
    await u.click(await screen.findByRole('link', { name: 'Import configuration' }));
    expect(await screen.findByRole('heading', { name: 'Import configuration' })).toBeInTheDocument();
    unmount();

    hub();
    window.location.hash = '#/cameras/new';
    const second = render(<AuthProvider><App /></AuthProvider>);
    expect(await screen.findByRole('link', { name: 'Import configuration' })).toHaveAttribute('href', '#/cameras/import');
    second.unmount();

    hub({}, ['operator']);
    mount();
    expect(await screen.findByText('Not found')).toBeInTheDocument();
  });

  it('shows a parsed preview, says it is not the node file, and keeps passwords out of the page', async () => {
    hub();
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste(NEW_CAMS);
    const table = await screen.findByRole('table', { name: /Cameras in the text/ });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Back garden');
    expect(rows[0]).toHaveTextContent('192.0.2.50:5000');
    expect(rows[0]).toHaveTextContent('main');
    expect(rows[0]).toHaveTextContent('Username and password in the text');
    expect(rows[0]).toHaveTextContent('Add');
    expect(rows[1]).toHaveTextContent('Update');
    expect(rows[1]).toHaveTextContent('name to "Front gate"');
    expect(screen.getByText(/not the file a node will hold/)).toBeInTheDocument();
    // The password sits in the text box the user filled, and nowhere else.
    expect(pageText()).not.toContain(SECRET);
    expect(textarea().value).toContain(SECRET);
    expect(screen.getByText('1 to add, 1 to update, 0 unchanged, 0 to remove.')).toBeInTheDocument();
  });

  it('reports a syntax error with its line and applies nothing', async () => {
    const h = hub();
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "a"\nname = "A\n');
    expect(await screen.findByRole('alert')).toHaveTextContent(/Not valid TOML at line 3/);
    expect(screen.queryByRole('button', { name: /^Apply/ })).not.toBeInTheDocument();
    expect(h.calls.filter((c) => c.method !== 'GET')).toHaveLength(0);
  });

  it('shows each error next to its camera and blocks Apply while any remains', async () => {
    const h = hub();
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "Bad Id"\nname = "A"\nonvif = "rtsp://192.0.2.1"\nuse_login_of = "cam01"\n\n[[camera]]\nid = "ok"\nname = "Fine"\nonvif = "192.0.2.2"\nuse_login_of = "cam01"\ncolour = "red"\n');
    const rows = (await screen.findAllByRole('row')).slice(1);
    expect(rows[0]).toHaveTextContent('Error: id must start');
    expect(rows[0]).toHaveTextContent('Error: address must be a host name');
    expect(rows[1]).toHaveTextContent('Warning: colour is not a known field');
    expect(screen.getByRole('button', { name: /^Apply/ })).toBeDisabled();
    expect(screen.getByText(/Nothing is sent while any camera has an error/)).toBeInTheDocument();
    expect(h.calls.filter((c) => c.method !== 'GET')).toHaveLength(0);
  });

  it('merges by default, hints that it is recommended, adds and updates through the camera routes, then clears the password', async () => {
    const u = userEvent.setup();
    const h = hub({
      'POST /cameras': created,
      'PATCH /cameras/cam01': () => json(200, {}),
    });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste(NEW_CAMS);
    const merge = await screen.findByRole('radio', { name: /Merge with the existing cameras/ });
    expect(merge).toBeChecked();
    expect(screen.getByText('Recommended')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Replace the existing cameras/ })).not.toBeChecked();

    await u.click(screen.getByRole('button', { name: 'Apply 2 changes' }));
    const results = await screen.findByRole('list', { name: 'Results' });
    expect(within(results).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'Back garden (Add): Done Added.',
      'Front gate (Update): Done Updated.',
    ]);
    expect(h.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}`)).toEqual(['POST /cameras', 'PATCH /cameras/cam01']);
    expect(h.find('POST', '/cameras')[0]?.body).toEqual({
      id: 'back-garden',
      name: 'Back garden',
      connection: { address: '192.0.2.50:5000', username: 'viewer', password: SECRET },
      storage: { node_id: 'storage-1', profile: 'main' },
    });
    expect(h.find('PATCH', '/cameras/cam01')[0]?.body).toEqual({ name: 'Front gate' });
    // Nothing keeps the password: not the text box, not the page.
    await waitFor(() => expect(screen.queryByLabelText(/Paste a whole configuration/)).toBeInTheDocument());
    expect(textarea().value).toBe('');
    expect(pageText()).not.toContain(SECRET);
    expect(screen.getByText(/passwords were sent and dropped/)).toBeInTheDocument();
  });

  it('shows 207 and node refusals per camera and keeps going with the next one', async () => {
    const u = userEvent.setup();
    let n = 0;
    hub({
      'POST /cameras': () => {
        n++;
        return n === 1
          ? json(207, { status: 'partial', camera: null, nodes: [accepted, { node_id: 'vision-1', role: 'vision', outcome: 'refused', code: 'stream_unreadable', message: 'no video' }] })
          : created();
      },
    }, ['admin'], []);
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\nuse_login_of = "z"\n\n[[camera]]\nid = "b"\nname = "B"\nonvif = "192.0.2.2"\nuse_login_of = "z"\n');
    await u.click(await screen.findByRole('button', { name: 'Apply 2 changes' }));
    const results = await screen.findByRole('list', { name: 'Results' });
    await waitFor(() => expect(results.children).toHaveLength(2));
    const [first, second] = Array.from(results.children);
    expect(first).toHaveTextContent('A (Add): Partly done');
    expect(first).toHaveTextContent('vision-1 (vision): Refused [stream_unreadable]');
    expect(first).toHaveTextContent('only some nodes accepted');
    expect(second).toHaveTextContent('B (Add): Done');
    expect(screen.getByText('1 of 2 applied.')).toBeInTheDocument();
  });

  it('asks for a login when new cameras have none, and sends the one entered, once', async () => {
    const u = userEvent.setup();
    const h = hub({ 'POST /cameras': created }, ['admin'], []);
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\n\n[[camera]]\nid = "b"\nname = "B"\nonvif = "192.0.2.2"\n');
    expect(await screen.findAllByText(/No login: add a username/)).toHaveLength(2);
    await u.click(screen.getByRole('radio', { name: 'Enter one login' }));
    await u.type(screen.getByLabelText('User name'), 'viewer');
    await u.type(screen.getByLabelText('Password'), SECRET);
    await u.click(await screen.findByRole('button', { name: 'Apply 2 changes' }));
    await screen.findByRole('list', { name: 'Results' });
    const bodies = h.find('POST', '/cameras').map((c) => c.body as { connection: unknown });
    expect(bodies.map((b) => b.connection)).toEqual([
      { address: '192.0.2.1', username: 'viewer', password: SECRET },
      { address: '192.0.2.2', username: 'viewer', password: SECRET },
    ]);
    await waitFor(() => expect((screen.queryByLabelText('Password') as HTMLInputElement | null)?.value ?? '').toBe(''));
    expect(pageText()).not.toContain(SECRET);
  });

  it('asks for a login when an address change is refused, then sends the address and the login in one more PATCH', async () => {
    const u = userEvent.setup();
    const h = hub({
      // The hub refuses a host change without a login and writes nothing.
      'PATCH /cameras/cam01': ({ body }) => ('username' in (body as object) ? json(200, {}) : apiError(422, 'login_required', 'give a login')),
    });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "cam01"\nname = "Front gate"\nonvif = "192.0.2.21:8000"\n');
    await u.click(await screen.findByLabelText(/Also update the address/));
    await u.click(screen.getByRole('button', { name: /^Apply/ }));
    const results = await screen.findByRole('list', { name: 'Results' });
    await waitFor(() => expect(results).toHaveTextContent('Front gate (Update): Needs a login'));
    const panel = screen.getByRole('group', { name: 'Front gate' });
    const apply = screen.getByRole('button', { name: 'Apply with these logins' });
    expect(apply).toBeDisabled();
    await u.type(within(panel).getByLabelText('New user name'), 'admin');
    await u.type(within(panel).getByLabelText('New password'), SECRET);
    expect(apply).toBeEnabled();
    await u.click(apply);
    await waitFor(() => expect(screen.getByRole('list', { name: 'Results' })).toHaveTextContent('Front gate (Update): Done Updated.'));
    expect(h.find('PATCH', '/cameras/cam01').map((c) => c.body)).toEqual([
      { name: 'Front gate', address: '192.0.2.21:8000' },
      { name: 'Front gate', address: '192.0.2.21:8000', username: 'admin', password: SECRET },
    ]);
    expect(screen.getByRole('list', { name: 'Results' }).querySelectorAll('li')).toHaveLength(1);
    expect(pageText()).not.toContain(SECRET);
  });

  it('keeps the camera on the list when the retry is refused again, and asks for its login again', async () => {
    const u = userEvent.setup();
    let refusals = 2;
    const h = hub({
      // The hub refuses the address change twice, login or not, then accepts.
      'PATCH /cameras/cam01': () => {
        if (refusals > 0) {
          refusals -= 1;
          return apiError(422, 'login_required', 'give a login');
        }
        return json(200, {});
      },
    });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "cam01"\nname = "Front gate"\nonvif = "192.0.2.21:8000"\n');
    await u.click(await screen.findByLabelText(/Also update the address/));
    await u.click(screen.getByRole('button', { name: /^Apply/ }));
    const panel = await screen.findByRole('group', { name: 'Front gate' });
    await u.type(within(panel).getByLabelText('New user name'), 'admin');
    await u.type(within(panel).getByLabelText('New password'), SECRET);
    await u.click(screen.getByRole('button', { name: 'Apply with these logins' }));
    // Refused again: the row stays, and the login fields come back empty.
    await waitFor(() => expect(h.find('PATCH', '/cameras/cam01')).toHaveLength(2));
    const again = await screen.findByRole('group', { name: 'Front gate' });
    await waitFor(() => expect(screen.getByRole('list', { name: 'Results' })).toHaveTextContent('Front gate (Update): Needs a login'));
    expect(screen.getByRole('list', { name: 'Results' }).querySelectorAll('li')).toHaveLength(1);
    expect(within(again).getByLabelText('New password')).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Apply with these logins' })).toBeDisabled();
    await u.type(within(again).getByLabelText('New user name'), 'admin');
    await u.type(within(again).getByLabelText('New password'), SECRET);
    await u.click(screen.getByRole('button', { name: 'Apply with these logins' }));
    await waitFor(() => expect(screen.getByRole('list', { name: 'Results' })).toHaveTextContent('Front gate (Update): Done Updated.'));
    expect(h.find('PATCH', '/cameras/cam01')).toHaveLength(3);
    expect(pageText()).not.toContain(SECRET);
  });

  it('Clear text wipes the logins typed for a refused camera', async () => {
    const u = userEvent.setup();
    const h = hub({
      'PATCH /cameras/cam01': ({ body }) => ('username' in (body as object) ? json(200, {}) : apiError(422, 'login_required', 'give a login')),
    });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    const text = '[[camera]]\nid = "cam01"\nname = "Front gate"\nonvif = "192.0.2.21:8000"\n';
    paste(text);
    await u.click(await screen.findByLabelText(/Also update the address/));
    await u.click(screen.getByRole('button', { name: /^Apply/ }));
    const panel = await screen.findByRole('group', { name: 'Front gate' });
    await u.type(within(panel).getByLabelText('New user name'), 'admin');
    await u.type(within(panel).getByLabelText('New password'), SECRET);
    await u.click(screen.getByRole('button', { name: 'Clear text' }));
    expect(screen.queryByRole('group', { name: 'Front gate' })).not.toBeInTheDocument();
    expect(pageText()).not.toContain(SECRET);
    // Paste the same text and apply again: the login fields start empty, and nothing typed before is sent.
    paste(text);
    await u.click(screen.getByRole('button', { name: /^Apply/ }));
    const again = await screen.findByRole('group', { name: 'Front gate' });
    expect(within(again).getByLabelText('New user name')).toHaveValue('');
    expect(within(again).getByLabelText('New password')).toHaveValue('');
    expect(h.find('PATCH', '/cameras/cam01').map((c) => c.body)).toEqual([
      { name: 'Front gate', address: '192.0.2.21:8000' },
      { name: 'Front gate', address: '192.0.2.21:8000' },
    ]);
  });

  it('keeps the plan to creating when the hub has no cameras yet, with no merge or replace choice', async () => {
    hub({}, ['admin'], []);
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\nuse_login_of = "z"\n');
    await screen.findByRole('table');
    expect(screen.queryByRole('radio', { name: /Merge/ })).not.toBeInTheDocument();
  });

  it('replace needs a clear warning and a tick, names the cameras that go, and removes them keeping the footage', async () => {
    const u = userEvent.setup();
    const urls: string[] = [];
    const h = hub({
      'POST /cameras': created,
      'DELETE /cameras/cam02': ({ url }) => {
        urls.push(url.search);
        return json(200, { status: 'complete', camera: null, nodes: [accepted] });
      },
      'PATCH /cameras/cam01': () => json(200, {}),
    });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste(NEW_CAMS);
    await u.click(await screen.findByRole('radio', { name: /Replace the existing cameras/ }));
    const warning = screen.getByText(/This removes 1 camera/).parentElement as HTMLElement;
    expect(warning).toHaveTextContent('Garage (cam02)');
    expect(warning).toHaveTextContent('Footage already recorded stays under retention');
    const apply = screen.getByRole('button', { name: 'Apply 3 changes' });
    expect(apply).toBeDisabled();
    await u.click(screen.getByRole('checkbox', { name: /I understand these cameras will be removed/ }));
    expect(apply).toBeEnabled();
    await u.click(apply);
    await screen.findByRole('list', { name: 'Results' });
    await waitFor(() => expect(urls).toEqual(['?keep_footage=true']));
    // Additions and updates go first; the removal is last.
    expect(h.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}`)).toEqual([
      'POST /cameras',
      'PATCH /cameras/cam01',
      'DELETE /cameras/cam02',
    ]);
  });

  it('merge never removes a camera that is not in the text', async () => {
    const u = userEvent.setup();
    const h = hub({ 'POST /cameras': created, 'PATCH /cameras/cam01': () => json(200, {}) });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste(NEW_CAMS);
    await u.click(await screen.findByRole('button', { name: 'Apply 2 changes' }));
    await screen.findByRole('list', { name: 'Results' });
    expect(h.calls.filter((c) => c.method === 'DELETE')).toHaveLength(0);
  });

  it('reads a chosen .toml file and refuses one that is too large', async () => {
    const u = userEvent.setup();
    hub();
    mount();
    const input = (await screen.findByLabelText('Choose a .toml file')) as HTMLInputElement;
    await u.upload(input, new File([NEW_CAMS], 'cameras.toml', { type: 'application/toml' }));
    expect(await screen.findByText('Loaded cameras.toml.')).toBeInTheDocument();
    expect(textarea().value).toContain('back-garden');
    const big = new File(['x'.repeat(300 * 1024)], 'big.toml');
    await u.upload(input, big);
    expect(await screen.findByText(/big.toml is larger than 256 KiB/)).toBeInTheDocument();
    expect(textarea().value).toContain('back-garden');
  });

  it('reads a whole node configuration and says which sections it did not read', async () => {
    hub({}, ['admin'], []);
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('schema = 1\n\n[media]\nroot = "/srv/x"\n\n[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\nprofile = "secondary"\ncredential = "camera-a"\nuse_login_of = "z"\n');
    expect(await screen.findByText(/Only the \[\[camera\]\] tables are read. Not read: schema, media./)).toBeInTheDocument();
    expect(screen.getByText(/credential is ignored/)).toBeInTheDocument();
  });

  it('does not apply anything when the cameras on the hub cannot be read', async () => {
    hub({ 'GET /cameras': () => apiError(500, 'internal', 'down') });
    mount();
    await screen.findByLabelText(/Paste a whole configuration/);
    paste('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\nuse_login_of = "z"\n');
    expect(await screen.findByText(/could not be read, so nothing can be applied safely/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Apply/ })).toBeDisabled();
  });
});
