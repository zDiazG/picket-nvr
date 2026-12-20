import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { AccountMenu } from './components/AccountMenu.tsx';
import type { Me } from './api/types.ts';
import { ME as FIXTURE } from './test/hub.ts';

/** The shared fixture is untyped JSON, so its roles are plain strings; the menu takes the typed user. */
const ME = FIXTURE as unknown as Me;

function renderMenu(opts: { isAdmin?: boolean; onSignOut?: () => void } = {}) {
  const onSignOut = opts.onSignOut ?? vi.fn();
  render(
    <MemoryRouter>
      <AccountMenu me={ME} avatar={null} isAdmin={opts.isAdmin ?? true} onSignOut={onSignOut} />
    </MemoryRouter>,
  );
  return { onSignOut, button: screen.getByRole('button', { name: ME.user_name }) };
}

const items = () => screen.getAllByRole('menuitem').map((el) => el.textContent?.trim());

describe('account menu', () => {
  afterEach(() => cleanup());
  it('opens from the keyboard with the first item focused, and moves with the arrows', async () => {
    const user = userEvent.setup();
    const { button } = renderMenu();
    button.focus();
    await user.keyboard('{ArrowDown}');
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('menuitem', { name: 'Account' })).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menuitem', { name: 'Appearance' })).toHaveFocus();
    await user.keyboard('{ArrowUp}{ArrowUp}');
    expect(screen.getByRole('menuitem', { name: 'Sign out' })).toHaveFocus();
    await user.keyboard('{Home}');
    expect(screen.getByRole('menuitem', { name: 'Account' })).toHaveFocus();
    await user.keyboard('{End}');
    expect(screen.getByRole('menuitem', { name: 'Sign out' })).toHaveFocus();
  });

  it('closes on Escape and returns focus to the account button', async () => {
    const user = userEvent.setup();
    const { button } = renderMenu();
    await user.click(button);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(button).toHaveFocus();
  });

  it('lists Sign out last and shows Settings to administrators', async () => {
    const user = userEvent.setup();
    const { button } = renderMenu({ isAdmin: true });
    await user.click(button);
    expect(items()).toEqual(['Account', 'Appearance', 'Settings', 'Notifications', 'Sign out']);
  });

  it('hides Settings from users who are not administrators', async () => {
    const user = userEvent.setup();
    const { button } = renderMenu({ isAdmin: false });
    await user.click(button);
    expect(items()).toEqual(['Account', 'Appearance', 'Notifications', 'Sign out']);
  });

  it('does not sign out from the menu: Sign out asks first', async () => {
    const user = userEvent.setup();
    const { button, onSignOut } = renderMenu();
    await user.click(button);
    await user.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    expect(onSignOut).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: 'Sign out of Picket?' })).toBeInTheDocument();
  });
});

describe('sign-out confirmation', () => {
  async function openDialog() {
    const user = userEvent.setup();
    const handles = renderMenu();
    await user.click(handles.button);
    await user.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    return { user, ...handles };
  }

  it('is modal and starts on Cancel, so Enter does not sign out', async () => {
    const { user, onSignOut } = await openDialog();
    const dialog = screen.getByRole('dialog', { name: 'Sign out of Picket?' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(onSignOut).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('keeps Tab inside the dialog', async () => {
    const { user } = await openDialog();
    const cancel = screen.getByRole('button', { name: 'Cancel' });
    const confirm = screen.getByRole('button', { name: 'Sign out' });
    expect(cancel).toHaveFocus();
    await user.tab();
    expect(confirm).toHaveFocus();
    await user.tab();
    expect(cancel).toHaveFocus();
    await user.tab({ shift: true });
    expect(confirm).toHaveFocus();
  });

  it('closes on Escape and gives focus back to the account button', async () => {
    const { user, button } = await openDialog();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(button).toHaveFocus();
  });

  it('signs out once when confirmed', async () => {
    const { user, onSignOut } = await openDialog();
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(onSignOut).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
