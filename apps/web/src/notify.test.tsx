import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { setCsrfToken } from './api/client.ts';
import { AuthProvider } from './auth.tsx';
import { NotifyMenu } from './components/NotifyMenu.tsx';
import { resetDeviceForTests } from './lib/notify/device.ts';
import { NotifyProvider, showSystem } from './notify.tsx';
import { ME, apiError, json, notifyRoutes, stubHub } from './test/hub.ts';

/** A service worker registration whose showNotification is recorded. */
function stubServiceWorker() {
  const showNotification = vi.fn(async (_title: string, _options?: NotificationOptions) => {});
  const registration = { showNotification };
  const serviceWorker = {
    getRegistration: vi.fn(async () => registration),
    register: vi.fn(async () => registration),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  };
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: serviceWorker });
  return showNotification;
}

/** The browser's Notification, with the answer requestPermission gives. */
function stubNotification(permission: NotificationPermission, answer: NotificationPermission = 'granted') {
  const notification = {
    permission,
    requestPermission: vi.fn(async () => {
      notification.permission = answer;
      return answer;
    }),
  };
  vi.stubGlobal('Notification', notification);
  return notification;
}

/** The header bell inside the app's providers, as the Shell mounts it. */
function renderBell() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <NotifyProvider>
          <NotifyMenu />
        </NotifyProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

const bell = () => screen.findByRole('button', { name: /^Notifications: / });

/** Opens the bell's menu and waits until the stored settings have loaded. */
async function openMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await bell());
  const dialog = await screen.findByRole('dialog', { name: 'Notifications' });
  await waitFor(() => expect(within(dialog).getByRole('checkbox', { name: 'Camera offline' })).toBeEnabled());
  return dialog;
}

beforeEach(() => {
  setCsrfToken(null);
  vi.stubGlobal('isSecureContext', true);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  resetDeviceForTests();
});

describe('header notifications', () => {
  it('shows the bell as off by default', async () => {
    stubNotification('default');
    stubHub({ 'GET /me': () => json(200, ME), ...notifyRoutes() });
    renderBell();
    expect(await bell()).toHaveAttribute('data-notify', 'off');
  });

  it("asks the browser once and turns the bell on when permission is granted", async () => {
    const user = userEvent.setup();
    const notification = stubNotification('default', 'granted');
    stubHub({ 'GET /me': () => json(200, ME), ...notifyRoutes() });
    renderBell();

    const dialog = await openMenu(user);
    await user.click(within(dialog).getByRole('switch', { name: 'Show notifications in this browser' }));

    await waitFor(async () => expect(await bell()).toHaveAttribute('data-notify', 'on'));
    expect(notification.requestPermission).toHaveBeenCalledTimes(1);
    expect(within(dialog).getByRole('switch', { name: 'Show notifications in this browser' })).toBeChecked();
  });

  it('keeps the switch off and explains when the browser has denied permission', async () => {
    const user = userEvent.setup();
    const notification = stubNotification('denied');
    stubHub({ 'GET /me': () => json(200, ME), ...notifyRoutes() });
    renderBell();

    const dialog = await openMenu(user);
    const device = within(dialog).getByRole('switch', { name: 'Show notifications in this browser' });
    await user.click(device);

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/the browser refused/i);
    expect(device).not.toBeChecked();
    expect(await bell()).toHaveAttribute('data-notify', 'off');
    expect(notification.requestPermission).not.toHaveBeenCalled();
  });

  it('saves an unchecked category as a PUT with only that category', async () => {
    const user = userEvent.setup();
    stubNotification('granted');
    const h = stubHub({ 'GET /me': () => json(200, ME), ...notifyRoutes() });
    renderBell();

    const dialog = await openMenu(user);
    const offline = within(dialog).getByRole('checkbox', { name: 'Camera offline' });
    expect(offline).toBeChecked();
    await user.click(offline);

    await waitFor(() => expect(offline).not.toBeChecked());
    const puts = h.find('PUT', '/me/notifications');
    expect(puts).toHaveLength(1);
    expect((puts[0]!.body as { categories: unknown }).categories).toEqual({ camera_offline: false });
  });

  it('disables the category list and says so when the hub cannot store choices', async () => {
    stubNotification('granted');
    stubHub({
      'GET /me': () => json(200, ME),
      'GET /me/notifications': () => apiError(501, 'not_implemented', 'Not implemented yet.'),
    });
    renderBell();

    const user = userEvent.setup();
    await user.click(await bell());
    const dialog = await screen.findByRole('dialog', { name: 'Notifications' });
    expect(await within(dialog).findByText(/cannot store notification choices yet/i)).toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: 'Camera offline' })).toBeDisabled();
    expect(within(dialog).getByRole('checkbox', { name: 'Accounts waiting for approval' })).toBeDisabled();
  });
});

describe('system notification tags', () => {
  afterEach(() => {
    Reflect.deleteProperty(navigator, 'serviceWorker');
  });

  it('gives each test notification its own browser tag, so a second press shows a new popup', async () => {
    const user = userEvent.setup();
    stubNotification('granted');
    const showNotification = stubServiceWorker();
    stubHub({ 'GET /me': () => json(200, ME), ...notifyRoutes() });
    renderBell();

    const dialog = await openMenu(user);
    await user.click(within(dialog).getByRole('switch', { name: 'Show notifications in this browser' }));
    const test = await within(dialog).findByRole('button', { name: 'Send a test notification' });
    await user.click(test);
    await user.click(test);

    await waitFor(() => expect(showNotification).toHaveBeenCalledTimes(2));
    const [first, second] = showNotification.mock.calls.map(([, options]) => options!);
    expect(first!.tag).toMatch(/^picket:test:/);
    expect(second!.tag).toMatch(/^picket:test:/);
    expect(first!.tag).not.toBe(second!.tag);
    expect(first).not.toHaveProperty('renotify');
    expect(first!.data).toMatchObject({ key: 'test', route: '/settings/notifications' });
  });

  it('gives two notices with the same logical key different browser tags', async () => {
    stubNotification('granted');
    const showNotification = stubServiceWorker();
    const onClick = vi.fn();

    await showSystem('Camera offline', 'Front door', 'camera:cam-1', '/camera/cam-1', onClick);
    await showSystem('Camera offline', 'Front door', 'camera:cam-1', '/camera/cam-1', onClick);

    expect(showNotification).toHaveBeenCalledTimes(2);
    const [first, second] = showNotification.mock.calls.map(([, options]) => options!);
    expect(first!.tag).toMatch(/^picket:camera:cam-1:/);
    expect(second!.tag).toMatch(/^picket:camera:cam-1:/);
    expect(first!.tag).not.toBe(second!.tag);
    expect(first!.data).toMatchObject({ url: '/#/camera/cam-1', route: '/camera/cam-1', key: 'camera:cam-1' });
  });
});
