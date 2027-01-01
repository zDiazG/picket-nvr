import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useLocation } from 'react-router-dom';
import { listUsers } from '../api/client.ts';
import { useAuth } from '../auth.tsx';
import { NAV, allowed, useRoles } from '../lib/access.ts';
import { effectiveMode, useSidebar, useWide } from '../lib/sidebar.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { useMotion } from '../motion.tsx';
import { useT } from '../i18n/index.ts';

/** Accounts waiting for approval, for the badge on Users. Rechecked on each page change. */
function usePendingCount(isAdmin: boolean, pathname: string): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!isAdmin) return;
    const ctl = new AbortController();
    listUsers('pending', ctl.signal)
      .then((list) => !ctl.signal.aborted && setCount(list.length))
      .catch(() => {
        // The badge is a hint; the Users page shows any error.
      });
    return () => ctl.abort();
  }, [isAdmin, pathname]);
  return isAdmin ? count : 0;
}

/** Menu, drawer, theme and sign-out state of the shell. The view renders it. */
export function useShell() {
  const t = useT();
  const { state, signOut } = useAuth();
  const roles = useRoles();
  const { pathname } = useLocation();
  const { resolved, saveUserTheme, settings } = useAppearance();
  const light = resolved.base === 'light';
  const me = state.status === 'ready' || state.status === 'pending' ? state.me : null;
  const wide = useWide();
  const sidebar = useSidebar(me?.id ?? null);
  const mode = effectiveMode(sidebar.pref.mode, wide);

  // The drawer is open for the page it was opened on, so a page change closes it without an effect.
  const [drawerPath, setDrawerPath] = useState<string | null>(null);
  const drawerOpen = !wide && drawerPath === pathname;
  const menuButton = useRef<HTMLButtonElement>(null);
  const nav = useRef<HTMLElement>(null);
  const wasOpen = useRef(false);

  useEffect(() => {
    if (drawerOpen) {
      nav.current?.querySelector<HTMLElement>('a[href]')?.focus();
    } else if (wasOpen.current) {
      menuButton.current?.focus();
    }
    wasOpen.current = drawerOpen;
  }, [drawerOpen]);

  useEffect(() => {
    if (!drawerOpen) return;
    const closeDrawer = () => setDrawerPath(null);
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeDrawer();
      }
    }
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [drawerOpen]);

  function onNavKeyDown(e: ReactKeyboardEvent<HTMLElement>) {
    if (e.key !== 'Tab' || !drawerOpen) return;
    const stops = Array.from(nav.current?.querySelectorAll<HTMLElement>('a[href], button:not([disabled])') ?? []);
    const first = stops[0];
    const last = stops[stops.length - 1];
    if (!first || !last) return;
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !nav.current?.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !nav.current?.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }

  function onMenuClick() {
    if (wide) {
      sidebar.toggle(wide);
    } else {
      setDrawerPath(drawerOpen ? null : pathname);
    }
  }

  // Switches between light and graphite and saves the choice to the account.
  function toggleTheme() {
    void saveUserTheme(light ? 'graphite' : 'light');
  }

  const items = NAV.filter((n) => allowed(roles, n.access));
  const pending = usePendingCount(roles.includes('admin'), pathname);
  const { test } = useMotion();
  const menuLabel = drawerOpen || (wide && mode === 'expanded') ? t('shell.collapseMenu') : t('shell.showMenu');
  const rail = wide && mode === 'rail';
  const hiddenMenu = wide && mode === 'hidden';

  return {
    me,
    light,
    resolved,
    drawerOpen,
    closeDrawer: () => setDrawerPath(null),
    menuButton,
    nav,
    wide,
    mode,
    menuLabel,
    rail,
    hiddenMenu,
    pathname,
    items,
    pending,
    testActive: test.active,
    onMenuClick,
    onNavKeyDown,
    toggleTheme,
    signOut,
    avatar: settings?.avatar ?? null,
    isAdmin: roles.includes('admin'),
  };
}

export type ShellModel = ReturnType<typeof useShell>;
