import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App.tsx';
import { AuthProvider } from './auth.tsx';
import { setCsrfToken } from './api/client.ts';
import { DEFAULT_MOTION } from './lib/motion.ts';
import { ME, json, stubHub, type Handler } from './test/hub.ts';

const ACCENT = { color: '#9a7620', contrast: [{ theme: 'graphite', background: 'bg', ratio: 4.1 }] };
const PALETTE = { id: 'harbour', name: 'Harbour', base: 'graphite', tokens: { bg: '#0d1117' }, contrast: { algorithm: 'wcag-2.x' } };
const APPEARANCE = { default_theme: 'graphite', default_scale: 100, accent: ACCENT, locked: false, palettes: [PALETTE], motion: DEFAULT_MOTION };

type Avatar = string | null;
const settings = (avatar: Avatar) => ({ theme: null, scale: null, camera_layout: { group_id: null, columns: null }, motion: null, avatar });

function hub(avatar: Avatar, routes: Record<string, Handler> = {}) {
  return stubHub({
    'GET /me': () => json(200, { ...ME, roles: ['admin'] }),
    'GET /cameras': () => json(200, { cameras: [], next_cursor: null }),
    'GET /settings/appearance': () => json(200, APPEARANCE),
    'GET /me/settings': () => json(200, settings(avatar)),
    'GET /setup/state': () => json(200, { setup_required: false, registration: 'approval' }),
    ...routes,
  });
}

function mountAccount() {
  window.location.hash = '#/settings/account';
  return render(
    <AuthProvider>
      <App />
    </AuthProvider>,
  );
}

beforeEach(() => {
  setCsrfToken(null);
  // jsdom has no canvas or image decoder: the crop only needs their shape here.
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ fillRect() {}, drawImage() {}, fillStyle: '' } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 800, height: 600, close() {} })));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('account picture', () => {
  it('marks the default design when no design is chosen, and writes a chosen one', async () => {
    const user = userEvent.setup();
    const stub = hub(null, { 'PUT /me/settings': ({ body }) => json(200, body) });
    mountAccount();
    const dflt = await screen.findByRole('button', { name: 'Default' });
    expect(dflt).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', { name: 'Mosaic, design 1' }));
    await waitFor(() => expect(stub.find('PUT', '/me/settings')).toHaveLength(1));
    const body = stub.find('PUT', '/me/settings')[0]?.body as { avatar: string };
    expect(body.avatar).toMatch(/^generated:mosaic:[a-z0-9]{1,12}$/);
  });

  it('shows Remove only for an uploaded picture, and removes it', async () => {
    const user = userEvent.setup();
    let current: Avatar = 'image';
    const stub = hub('image', {
      'DELETE /me/avatar': () => {
        current = null;
        return json(200, settings(null));
      },
    });
    mountAccount();
    await user.click(await screen.findByRole('button', { name: 'Remove the picture' }));
    await waitFor(() => expect(stub.find('DELETE', '/me/avatar')).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Remove the picture' })).not.toBeInTheDocument());
    expect(current).toBeNull();
  });

  it('does not offer Remove when the avatar is a design', async () => {
    hub('generated:rings:k7q2');
    mountAccount();
    await screen.findByRole('button', { name: 'Default' });
    expect(screen.queryByRole('button', { name: 'Remove the picture' })).not.toBeInTheDocument();
  });

  it('opens the crop for an uploaded picture, and closes it on Escape without saving', async () => {
    const user = userEvent.setup();
    const stub = hub(null, { 'PUT /me/avatar': () => json(200, settings('image')) });
    const { container } = mountAccount();
    await screen.findByRole('button', { name: 'Default' });
    const input = container.querySelector<HTMLInputElement>('input[type="file"]');
    expect(input).not.toBeNull();
    const file = new File(['not really a picture'], 'me.png', { type: 'image/png' });
    await user.upload(input!, file);
    const dialog = await screen.findByRole('dialog', { name: 'Crop the picture' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByRole('img', { name: 'Crop area' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Crop the picture' })).not.toBeInTheDocument();
    expect(stub.find('PUT', '/me/avatar')).toHaveLength(0);
  });

  it('refuses a file that is not a picture before any upload', async () => {
    const stub = hub(null, { 'PUT /me/avatar': () => json(200, settings('image')) });
    const { container } = mountAccount();
    await screen.findByRole('button', { name: 'Default' });
    const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    // A change event with a text file: the browser's accept filter is bypassed, so the picker's own check is what refuses it.
    fireEvent.change(input, { target: { files: [new File(['x'], 'notes.txt', { type: 'text/plain' })] } });
    expect(await screen.findByRole('alert')).toHaveTextContent('not a picture');
    expect(stub.find('PUT', '/me/avatar')).toHaveLength(0);
  });
});
