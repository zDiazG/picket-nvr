import { useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import type { Me } from '../api/types.ts';
import { useT, type MessageKey } from '../i18n/index.ts';
import { ROLE, labelFor } from '../i18n/labels.ts';
import { Avatar } from './Avatar.tsx';
import { Icon, type IconName } from './Icon.tsx';

interface Item {
  id: string;
  to: string;
  labelKey: MessageKey;
  icon: IconName;
  adminOnly?: boolean;
}

const ITEMS: readonly Item[] = [
  { id: 'account', to: '/settings/account', labelKey: 'account.items.account', icon: 'user' },
  { id: 'appearance', to: '/settings/appearance', labelKey: 'account.items.appearance', icon: 'palette' },
  { id: 'settings', to: '/settings', labelKey: 'account.items.settings', icon: 'settings', adminOnly: true },
  { id: 'notifications', to: '/settings/notifications', labelKey: 'account.items.notifications', icon: 'bell' },
];

const ROW = 'flex min-h-11 w-full items-center gap-3 rounded-md px-3 text-left text-sm text-fg hover:bg-panel2 focus-visible:bg-panel2';

/**
 * The account button in the header and its menu. Below 640 px the menu is a bottom sheet over the page; from 640 px
 * it is a popover under the button. Arrow keys move between the items, Escape closes it and returns focus to the button.
 * Sign out is the last item and opens a confirmation dialog: nothing is signed out by the menu itself.
 */
export function AccountMenu({ me, avatar, isAdmin, onSignOut }: { me: Me; avatar: string | null | undefined; isAdmin: boolean; onSignOut: () => void | Promise<void> }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const name = me.display_name ?? me.user_name;
  const roles = me.roles.map((r) => labelFor(t, ROLE, r)).join(', ');
  const items = ITEMS.filter((i) => !i.adminOnly || isAdmin);

  function close(returnFocus: boolean) {
    setOpen(false);
    if (returnFocus) button.current?.focus();
  }

  // The first item takes focus when the menu opens, so the keyboard starts inside it.
  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);

  // A pointer press outside the account control closes the menu, as a click elsewhere would.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    return () => document.removeEventListener('pointerdown', onDown);
  }, [open]);

  function moveFocus(e: ReactKeyboardEvent<HTMLElement>) {
    const stops = Array.from(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    if (stops.length === 0) return;
    const at = stops.indexOf(document.activeElement as HTMLElement);
    const last = stops.length - 1;
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? last : e.key === 'ArrowDown' ? (at + 1) % stops.length : (at <= 0 ? last : at - 1);
    e.preventDefault();
    stops[next]?.focus();
  }

  function onMenuKey(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Escape') {
      e.preventDefault();
      close(true);
    } else if (e.key === 'Tab') {
      // Tab leaves the menu where it is: the menu closes and focus moves on from the account control.
      setOpen(false);
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      moveFocus(e);
    }
  }

  function onButtonKey(e: ReactKeyboardEvent<HTMLButtonElement>) {
    if (e.key === 'ArrowDown' && !open) {
      e.preventDefault();
      setOpen(true);
    }
  }

  // Focus goes back to the account button once the dialog is gone: while it is mounted its own focus guard would
  // move focus back into the dialog.
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (!confirming && restoreFocus.current) {
      restoreFocus.current = false;
      button.current?.focus();
    }
  }, [confirming]);

  function askSignOut() {
    setOpen(false);
    setConfirming(true);
  }

  return (
    <div ref={box} className="relative min-w-0">
      <button
        ref={button}
        type="button"
        className="btn max-w-[11rem] min-w-0 gap-2 !px-1.5 text-sm sm:!px-2"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        title={name}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={onButtonKey}
      >
        <Avatar userId={me.id} value={avatar} size={24} />
        <span className="sr-only sm:not-sr-only sm:truncate">{name}</span>
      </button>
      {open && (
        <>
          <div aria-hidden="true" className="fixed inset-0 z-40 bg-black/50 sm:hidden" onClick={() => close(true)} />
          <div
            ref={menu}
            id={menuId}
            role="menu"
            aria-label={t('account.menu')}
            onKeyDown={onMenuKey}
            className="fixed inset-x-0 bottom-0 z-50 flex flex-col gap-1 rounded-t-card border-t border-line bg-panel p-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] shadow-overlay sm:absolute sm:inset-x-auto sm:bottom-auto sm:right-0 sm:top-full sm:mt-2 sm:w-64 sm:rounded-card sm:border sm:p-2"
          >
            <div className="flex items-center gap-3 px-2 pb-2">
              <Avatar userId={me.id} value={avatar} size={40} />
              <div className="min-w-0">
                <p className="truncate font-medium">{name}</p>
                <p className="truncate text-xs text-muted">{roles}</p>
              </div>
            </div>
            {items.map((item) => (
              <Link key={item.id} to={item.to} role="menuitem" className={ROW} onClick={() => close(false)}>
                <Icon name={item.icon} />
                <span>{t(item.labelKey)}</span>
              </Link>
            ))}
            <div role="separator" className="my-1 border-t border-line" />
            <button type="button" role="menuitem" className={ROW} onClick={askSignOut}>
              <Icon name="log-out" />
              <span>{t('common.signOut')}</span>
            </button>
          </div>
        </>
      )}
      {confirming && (
        <SignOutDialog
          onCancel={() => {
            restoreFocus.current = true;
            setConfirming(false);
          }}
          onConfirm={() => {
            setConfirming(false);
            void onSignOut();
          }}
        />
      )}
    </div>
  );
}

/**
 * The sign-out confirmation. It is a modal: Tab stays inside it, Escape and Cancel close it, and Cancel has focus
 * when it opens so that a stray Enter does not sign the user out. It is drawn at the top of the page, not in the header.
 */
export function SignOutDialog({ onCancel, onConfirm }: { onCancel: () => void; onConfirm: () => void }) {
  const t = useT();
  const titleId = useId();
  const bodyId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    cancel.current?.focus();
  }, []);

  // Focus that reaches the page behind the dialog (a script, a notification) is brought back to Cancel.
  useEffect(() => {
    const onFocus = (e: FocusEvent) => {
      if (panel.current && !panel.current.contains(e.target as Node)) cancel.current?.focus();
    };
    document.addEventListener('focusin', onFocus);
    return () => document.removeEventListener('focusin', onFocus);
  }, []);

  function onKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Escape') {
      e.preventDefault();
      onCancel();
      return;
    }
    if (e.key !== 'Tab') return;
    const stops = Array.from(panel.current?.querySelectorAll<HTMLElement>('button:not([disabled])') ?? []);
    const first = stops[0];
    const last = stops[stops.length - 1];
    if (!first || !last) return;
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/50 sm:items-center sm:p-4" onKeyDown={onKeyDown}>
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={bodyId}
        className="stack-3 w-full rounded-t-card border-t border-line bg-panel p-4 pb-[calc(1rem+env(safe-area-inset-bottom))] shadow-overlay sm:max-w-sm sm:rounded-card sm:border"
      >
        <h2 id={titleId} className="text-base font-semibold">{t('signOut.title')}</h2>
        <p id={bodyId} className="text-sm text-muted">{t('signOut.body')}</p>
        <div className="flex justify-end gap-2">
          <button ref={cancel} type="button" className="btn min-h-11 sm:min-h-0" onClick={onCancel}>
            {t('signOut.cancel')}
          </button>
          <button type="button" className="btn btn-primary min-h-11 sm:min-h-0" onClick={onConfirm}>
            {t('signOut.confirm')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
