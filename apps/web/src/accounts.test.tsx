import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { resetHls } from './test/hls-mock.ts';
import { CSRF, ME, SESSION, apiError, camera, json, stubHub, type Handler } from './test/hub.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

function mount(hash = '') {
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

const signedOut = (registration: 'approval' | 'disabled' = 'approval'): Record<string, Handler> => ({
  'GET /me': () => apiError(401, 'unauthorized'),
  'GET /setup/state': () => json(200, { setup_required: false, registration }),
});

const cameras = () => json(200, { cameras: [camera('cam01', 'Front door'), camera('cam02', 'Garage')], next_cursor: null });

function user(name: string, extra: Record<string, unknown> = {}) {
  return {
    id: `id-${name}`,
    user_name: name,
    display_name: null,
    email: `${name}@example.org`,
    email_verified: false,
    roles: ['viewer'],
    status: 'active',
    enabled: true,
    totp_enabled: false,
    must_change_password: false,
    created_utc: '2026-11-01T00:00:00Z',
    updated_utc: '2026-11-01T00:00:00Z',
    last_sign_in_utc: null,
    ...extra,
  };
}

describe('first-run setup', () => {
  it('sends the token with the admin account and lands signed in', async () => {
    const u = userEvent.setup();
    let done = false;
    const hub = stubHub({
      'GET /me': () => (done ? json(200, ME) : apiError(401, 'unauthorized')),
      'GET /setup/state': () => json(200, { setup_required: true, registration: 'disabled' }),
      'POST /setup/admin': ({ body }) => {
        if ((body as { setup_token: string }).setup_token !== 'tok-123') return apiError(403, 'setup_token_invalid');
        done = true;
        return json(201, SESSION);
      },
      'GET /cameras': cameras,
    });
    mount();
    expect(await screen.findByRole('heading', { name: 'Create the first admin' })).toBeInTheDocument();
    await u.type(screen.getByLabelText('Setup token'), 'wrong');
    await u.type(screen.getByLabelText('User name'), 'owner');
    await u.type(screen.getByLabelText('E-mail'), 'owner@example.org');
    await u.type(screen.getByLabelText('Display name'), 'The Owner');
    await u.type(screen.getByLabelText('Password'), 'a-long-passphrase-1');
    await u.click(screen.getByRole('button', { name: 'Create admin' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('setup token is not accepted');

    await u.clear(screen.getByLabelText('Setup token'));
    await u.type(screen.getByLabelText('Setup token'), ' tok-123 ');
    await u.click(screen.getByRole('button', { name: 'Create admin' }));
    expect(await screen.findByRole('navigation', { name: 'Main' })).toBeInTheDocument();
    expect(hub.find('POST', '/setup/admin')[1]?.body).toEqual({
      setup_token: 'tok-123',
      user_name: 'owner',
      email: 'owner@example.org',
      display_name: 'The Owner',
      password: 'a-long-passphrase-1',
    });
  });

  it('says so when setup was finished elsewhere', async () => {
    const u = userEvent.setup();
    stubHub({
      'GET /me': () => apiError(401, 'unauthorized'),
      'GET /setup/state': () => json(200, { setup_required: true, registration: 'disabled' }),
      'POST /setup/admin': () => apiError(409, 'setup_complete'),
    });
    mount();
    await u.type(await screen.findByLabelText('Setup token'), 't');
    await u.type(screen.getByLabelText('User name'), 'owner');
    await u.type(screen.getByLabelText('E-mail'), 'owner@example.org');
    await u.type(screen.getByLabelText('Password'), 'a-long-passphrase-1');
    await u.click(screen.getByRole('button', { name: 'Create admin' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Setup is already done');
  });
});

describe('sign-up', () => {
  it('is offered only while registration is open', async () => {
    stubHub(signedOut('disabled'));
    mount();
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign up' })).not.toBeInTheDocument();
  });

  it('sends the request and shows the same waiting state whatever the hub knows', async () => {
    const u = userEvent.setup();
    const hub = stubHub({ ...signedOut(), 'POST /signup': () => json(202, { status: 'pending_approval' }) });
    mount();
    await u.click(await screen.findByRole('button', { name: 'Sign up' }));
    await u.type(screen.getByLabelText('User name'), 'stranger');
    await u.type(screen.getByLabelText('E-mail'), 'stranger@example.org');
    await u.type(screen.getByLabelText('Password'), 'a long sign-up password');
    await u.click(screen.getByRole('button', { name: 'Ask for an account' }));
    expect(await screen.findByRole('heading', { name: 'Waiting for approval' })).toBeInTheDocument();
    expect(screen.getByText(/already in use, no account was created/)).toBeInTheDocument();
    expect(hub.find('POST', '/signup')[0]?.body).toEqual({
      user_name: 'stranger',
      email: 'stranger@example.org',
      password: 'a long sign-up password',
    });
    await u.click(screen.getByRole('button', { name: 'Back to sign-in' }));
    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
  });

  it('explains a common password and a closed sign-up', async () => {
    const u = userEvent.setup();
    let answer = apiError(400, 'password_too_common');
    stubHub({ ...signedOut(), 'POST /signup': () => answer });
    mount();
    await u.click(await screen.findByRole('button', { name: 'Sign up' }));
    await u.type(screen.getByLabelText('User name'), 'stranger');
    await u.type(screen.getByLabelText('E-mail'), 'stranger@example.org');
    await u.type(screen.getByLabelText('Password'), 'password1234');
    await u.click(screen.getByRole('button', { name: 'Ask for an account' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('too common');
    answer = apiError(403, 'registration_disabled');
    await u.click(screen.getByRole('button', { name: 'Ask for an account' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Sign-up is turned off'));
  });

  it('gives a pending account the same refusal as a wrong password', async () => {
    const u = userEvent.setup();
    stubHub({ ...signedOut(), 'POST /session': () => apiError(401, 'invalid_credentials') });
    mount();
    await u.type(await screen.findByLabelText('User name'), 'stranger');
    await u.type(screen.getByLabelText('Password'), 'a long sign-up password');
    await u.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('User name or password not accepted.');
  });
});

describe('forced password change', () => {
  it('shows only the change form until the new password is set', async () => {
    const u = userEvent.setup();
    let changed = false;
    const hub = stubHub({
      'GET /me': () =>
        json(200, changed ? ME : { ...ME, must_change_password: true, session: { ...SESSION, state: 'password_change_required' } }),
      'PUT /me/password': () => {
        changed = true;
        return json(200, SESSION);
      },
      'GET /cameras': cameras,
    });
    mount();
    expect(await screen.findByRole('heading', { name: 'Choose a new password' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Main' })).not.toBeInTheDocument();
    await u.type(screen.getByLabelText('Current password'), 'initial password 1');
    await u.type(screen.getByLabelText('New password'), 'another strong passphrase');
    await u.type(screen.getByLabelText('Repeat new password'), 'another strong passphrase');
    await u.click(screen.getByRole('button', { name: 'Change password' }));
    expect(await screen.findByRole('navigation', { name: 'Main' })).toBeInTheDocument();
    const put = hub.find('PUT', '/me/password')[0];
    expect(put?.body).toEqual({ current_password: 'initial password 1', new_password: 'another strong passphrase' });
    expect(put?.headers.get('X-CSRF-Token')).toBe(CSRF);
  });

  it('does not send mismatched new passwords', async () => {
    const u = userEvent.setup();
    const hub = stubHub({
      'GET /me': () => json(200, { ...ME, session: { ...SESSION, state: 'password_change_required' } }),
    });
    mount();
    await u.type(await screen.findByLabelText('Current password'), 'initial password 1');
    await u.type(screen.getByLabelText('New password'), 'another strong passphrase');
    await u.type(screen.getByLabelText('Repeat new password'), 'another strong passphrasX');
    expect(screen.getByText('The new passwords do not match.')).toBeInTheDocument();
    await u.click(screen.getByRole('button', { name: 'Change password' }));
    expect(hub.find('PUT', '/me/password')).toHaveLength(0);
  });
});

/** An admin hub with a users store the handlers change. */
function adminHub(list: ReturnType<typeof user>[], routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, ME),
    'GET /cameras': cameras,
    'GET /users': ({ url }) => {
      const status = url.searchParams.get('status');
      return json(200, { users: list.filter((x) => !status || x.status === status), next_cursor: null });
    },
    'GET /grants': () => json(200, { grants: [], next_cursor: null }),
    ...routes,
  });
}

describe('users admin', () => {
  it('shows the pending badge and approves with a role and one camera', async () => {
    const u = userEvent.setup();
    const list = [user('owner', { id: ME.id, roles: ['admin'] }), user('stranger', { status: 'pending', enabled: false })];
    const hub = adminHub(list, {
      'POST /users/id-stranger/approve': () => {
        list[1] = { ...list[1]!, status: 'active', enabled: true };
        return json(200, list[1]);
      },
    });
    mount('#/users');
    const nav = await screen.findByRole('navigation', { name: 'Main' });
    expect(await within(nav).findByText(/1 waiting for approval/)).toBeInTheDocument();
    await u.click(await screen.findByRole('button', { name: /Waiting for approval/ }));
    await u.click(await screen.findByRole('button', { name: 'Review stranger' }));
    await u.click(screen.getByRole('checkbox', { name: 'Live for Garage' }));
    await u.click(screen.getByRole('checkbox', { name: 'View recordings for Garage' }));
    await u.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(hub.find('POST', '/users/id-stranger/approve')).toHaveLength(1));
    expect(hub.find('POST', '/users/id-stranger/approve')[0]?.body).toEqual({
      roles: ['viewer'],
      grants: [{ camera_id: 'cam02', actions: ['view_live', 'view_archive'] }],
    });
    await waitFor(() => expect(screen.queryByRole('button', { name: /Waiting for approval/ })).not.toBeInTheDocument());
  });

  it('rejects a request after a confirmation', async () => {
    const u = userEvent.setup();
    const list = [user('owner', { id: ME.id, roles: ['admin'] }), user('stranger', { status: 'pending' })];
    const hub = adminHub(list, { 'POST /users/id-stranger/reject': () => new Response(null, { status: 204 }) });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Review stranger' }));
    await u.click(screen.getByRole('button', { name: 'Reject' }));
    expect(hub.find('POST', '/users/id-stranger/reject')).toHaveLength(0);
    await u.click(screen.getByRole('button', { name: 'Confirm reject' }));
    await waitFor(() => expect(hub.find('POST', '/users/id-stranger/reject')).toHaveLength(1));
  });

  it('creates a user with a temporary password', async () => {
    const u = userEvent.setup();
    const hub = adminHub([user('owner', { id: ME.id, roles: ['admin'] })], {
      'POST /users': () => json(201, user('second', { roles: ['admin'], must_change_password: true })),
    });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Create user' }));
    const form = screen.getByRole('form', { name: 'Create user' });
    await u.type(within(form).getByLabelText('User name'), 'second');
    await u.type(within(form).getByLabelText('E-mail'), 'second@example.org');
    await u.selectOptions(within(form).getByLabelText('Role'), 'admin');
    await u.type(within(form).getByLabelText('Temporary password'), 'initial password 1');
    await u.click(within(form).getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(hub.find('POST', '/users')).toHaveLength(1));
    expect(hub.find('POST', '/users')[0]?.body).toEqual({
      user_name: 'second',
      email: 'second@example.org',
      roles: ['admin'],
      initial_password: 'initial password 1',
    });
  });

  it('shows the last-admin refusal plainly', async () => {
    const u = userEvent.setup();
    adminHub([user('owner', { id: ME.id, roles: ['admin'] })], {
      'PATCH /users/00000000-0000-4000-8000-000000000001': () => apiError(409, 'last_admin', 'last admin'),
      'DELETE /users/00000000-0000-4000-8000-000000000001': () => apiError(409, 'last_admin', 'last admin'),
    });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Manage owner' }));
    await u.click(screen.getByRole('button', { name: 'Disable' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This is the last active admin. Make another account an admin first.');
    await u.click(screen.getByRole('button', { name: 'Delete account' }));
    await u.click(screen.getByRole('button', { name: 'Confirm delete' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('last active admin');
  });

  it('filters by role in the browser and by status through the hub', async () => {
    const u = userEvent.setup();
    const hub = adminHub([user('owner', { id: ME.id, roles: ['admin'] }), user('viewer1'), user('gone', { status: 'disabled' })]);
    mount('#/users');
    await screen.findByRole('cell', { name: 'viewer1' });
    await u.selectOptions(screen.getByLabelText('Role'), 'admin');
    expect(screen.queryByRole('cell', { name: 'viewer1' })).not.toBeInTheDocument();
    await u.selectOptions(screen.getByLabelText('Role'), '');
    await u.selectOptions(screen.getByLabelText('Status'), 'disabled');
    await waitFor(() => expect(screen.queryByRole('cell', { name: 'viewer1' })).not.toBeInTheDocument());
    expect(screen.getByRole('cell', { name: 'gone' })).toBeInTheDocument();
    expect(hub.calls.some((c) => c.path === '/users')).toBe(true);
  });

  it('saves camera access and resets a password', async () => {
    const u = userEvent.setup();
    const hub = adminHub([user('owner', { id: ME.id, roles: ['admin'] }), user('viewer1')], {
      'GET /grants': () => json(200, { grants: [{ user_id: 'id-viewer1', camera_id: 'cam01', actions: ['view_live'] }], next_cursor: null }),
      'PUT /users/id-viewer1/grants': ({ body }) => json(200, body),
      'POST /users/id-viewer1/password-reset': () => new Response(null, { status: 204 }),
      'DELETE /users/id-viewer1/sessions': () => new Response(null, { status: 204 }),
    });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Manage viewer1' }));
    expect(await screen.findByRole('checkbox', { name: 'Live for Front door' })).toBeChecked();
    await u.click(screen.getByRole('checkbox', { name: 'View recordings for Front door' }));
    await u.click(screen.getByRole('button', { name: 'Save camera access' }));
    await waitFor(() => expect(hub.find('PUT', '/users/id-viewer1/grants')).toHaveLength(1));
    expect(hub.find('PUT', '/users/id-viewer1/grants')[0]?.body).toEqual({
      grants: [{ camera_id: 'cam01', actions: ['view_live', 'view_archive'] }],
    });
    await u.type(screen.getByLabelText('New temporary password'), 'temporary password 2');
    await u.click(screen.getByRole('button', { name: 'Reset password' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Password reset');
    await u.click(screen.getByRole('button', { name: 'End sessions' }));
    await waitFor(() => expect(hub.find('DELETE', '/users/id-viewer1/sessions')).toHaveLength(1));
  });
});

describe('recent sign-in', () => {
  it('asks for the password, confirms it and repeats the refused request', async () => {
    const u = userEvent.setup();
    let recent = false;
    const hub = adminHub([user('owner', { id: ME.id, roles: ['admin'] }), user('viewer1')], {
      'POST /session/reauth': ({ body }) => {
        if ((body as { password: string }).password !== 'right password') return apiError(401, 'invalid_credentials');
        recent = true;
        return json(200, SESSION);
      },
      'DELETE /users/id-viewer1/sessions': () => (recent ? new Response(null, { status: 204 }) : apiError(403, 'recent_sign_in_required')),
    });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Manage viewer1' }));
    await u.click(screen.getByRole('button', { name: 'End sessions' }));
    const dialog = await screen.findByRole('dialog', { name: 'Confirm your password' });
    await u.type(within(dialog).getByLabelText('Password'), 'wrong password');
    await u.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Password not accepted.');
    await u.clear(within(dialog).getByLabelText('Password'));
    await u.type(within(dialog).getByLabelText('Password'), 'right password');
    await u.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await screen.findByRole('status')).toHaveTextContent('All sessions of this account have ended.');
    expect(hub.find('DELETE', '/users/id-viewer1/sessions')).toHaveLength(2);
    expect(hub.find('POST', '/session/reauth')[1]?.headers.get('X-CSRF-Token')).toBe(CSRF);
  });

  it('shows the refusal when the dialog is cancelled', async () => {
    const u = userEvent.setup();
    adminHub([user('owner', { id: ME.id, roles: ['admin'] }), user('viewer1')], {
      'DELETE /users/id-viewer1/sessions': () => apiError(403, 'recent_sign_in_required'),
    });
    mount('#/users');
    await u.click(await screen.findByRole('button', { name: 'Manage viewer1' }));
    await u.click(screen.getByRole('button', { name: 'End sessions' }));
    await u.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Confirm your password to do this.');
  });
});

describe('registration setting', () => {
  it('turns sign-up off from Settings', async () => {
    const u = userEvent.setup();
    const hub = adminHub([], {
      'GET /settings/registration': () => json(200, { registration: 'approval' }),
      'PUT /settings/registration': ({ body }) => json(200, body),
    });
    mount('#/settings/sign-up');
    expect(await screen.findByRole('radio', { name: /Open with approval/ })).toBeChecked();
    await u.click(screen.getByRole('radio', { name: /Off/ }));
    await waitFor(() => expect(screen.getByRole('radio', { name: /Off/ })).toBeChecked());
    expect(hub.find('PUT', '/settings/registration')[0]?.body).toEqual({ registration: 'disabled' });
  });
});
