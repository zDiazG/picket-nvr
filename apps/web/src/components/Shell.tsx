import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { listUsers } from '../api/client.ts';
import { useAuth } from '../auth.tsx';
import { NAV, allowed, isNavActive, useRoles } from '../lib/access.ts';
import { effectiveMode, useSidebar, useWide } from '../lib/sidebar.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { useMotion } from '../motion.tsx';
import { Brand } from './Brand.tsx';
import { Icon } from './Icon.tsx';
import { NotifyMenu } from './NotifyMenu.tsx';
import { tp, useT } from '../i18n/index.ts';
import { ROLE, labelFor } from '../i18n/labels.ts';

/**
 * The side menu. From 1024 px it is the labelled sidebar, or an icon rail, as the user chose.
 * Below 1024 px it is an off-canvas drawer opened by the button in the top bar: Escape closes
 * it, Tab stays inside it, focus returns to the button, and a page change closes it.
 */
export function Shell({ children }: { children: ReactNode }) {
  const t = useT();
  const { state, signOut } = useAuth();
  const roles = useRoles();
  const { pathname } = useLocation();
  const { resolved, saveUserTheme } = useAppearance();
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
  function toggle() {
    void saveUserTheme(light ? 'graphite' : 'light');
  }

  const items = NAV.filter((n) => allowed(roles, n.access));
  const pending = usePendingCount(roles.includes('admin'), pathname);
  const { test } = useMotion();
  const menuLabel = drawerOpen || (wide && mode === 'expanded') ? t('shell.collapseMenu') : t('shell.showMenu');
  const rail = wide && mode === 'rail';
  const hiddenMenu = wide && mode === 'hidden';

  return (
    <div className="flex min-h-screen flex-col pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)]">
      <header className="sticky top-0 z-10 flex h-12 items-center gap-(--space-2) border-b border-line bg-panel px-(--space-3) pt-[env(safe-area-inset-top)] sm:gap-(--space-3)">
        <button
          ref={menuButton}
          type="button"
          className="btn !px-2"
          onClick={onMenuClick}
          aria-label={menuLabel}
          aria-expanded={wide ? mode === 'expanded' : drawerOpen}
          aria-controls="main-nav"
          title={menuLabel}
        >
          <Icon name="menu" />
        </button>
        <Link to="/" className="min-w-0 text-base">
          <Brand />
        </Link>
        <div className="ml-auto flex items-center gap-(--space-1) sm:gap-(--space-2)">
          <NotifyMenu />
          <button
            type="button"
            className="btn"
            onClick={toggle}
            disabled={resolved.locked}
            aria-label={t('shell.switchTheme')}
            title={t('shell.switchTheme')}
          >
            <span className="sm:hidden" aria-hidden="true">
              <Icon name="theme" />
            </span>
            <span className="hidden sm:inline">{light ? t('shell.themeDark') : t('shell.themeLight')}</span>
          </button>
          {me && (
            <span className="hidden text-muted sm:inline" title={me.roles.map((r) => labelFor(t, ROLE, r)).join(', ')}>
              {me.display_name ?? me.user_name}
            </span>
          )}
          {/* Wrapped: .btn sets display unlayered, which would override a hidden class on the button itself. */}
          <span className="hidden sm:inline-flex">
            <button type="button" className="btn" onClick={() => void signOut()}>
              {t('common.signOut')}
            </button>
          </span>
        </div>
      </header>
      {test.active && (
        <div role="status" className="border-b border-line bg-panel2 px-3 py-1.5 text-xs">
          {t('shell.animationTest')}{' '}
          <Link to="/settings/appearance" className="text-accent hover:underline">
            {t('shell.animationSettings')}
          </Link>
        </div>
      )}
      {drawerOpen && (
        <div aria-hidden="true" className="fixed inset-0 z-30 bg-black/50" onClick={() => setDrawerPath(null)} />
      )}
      <div className="flex flex-1">
        <nav
          ref={nav}
          id="main-nav"
          aria-label={t('shell.mainNav')}
          hidden={hiddenMenu}
          data-sidebar={wide ? mode : 'drawer'}
          onKeyDown={onNavKeyDown}
          className={`fixed inset-y-0 left-0 z-40 flex w-64 max-w-[85vw] flex-col gap-(--space-1) overflow-y-auto border-r border-line bg-panel p-(--space-2) pb-[calc(var(--space-2)+env(safe-area-inset-bottom))] pt-[calc(var(--space-2)+env(safe-area-inset-top))] transition-transform duration-200 ${
            drawerOpen ? 'visible translate-x-0' : 'invisible -translate-x-full'
          } lg:visible lg:sticky lg:inset-y-auto lg:left-auto lg:top-12 lg:z-auto lg:h-[calc(100vh-3rem)] lg:shrink-0 lg:translate-x-0 lg:overflow-y-auto lg:border-t-0 lg:pb-(--space-2) lg:pt-(--space-2) lg:transition-none ${
            rail ? 'lg:w-14' : 'lg:w-48'
          }`}
        >
          {items.map((n) => {
            const active = isNavActive(n, pathname);
            const label = t(n.labelKey);
            return (
              <Link
                key={n.id}
                to={n.to}
                aria-current={active ? 'page' : undefined}
                title={label}
                onClick={() => setDrawerPath(null)}
                className={`flex min-h-11 min-w-0 items-center gap-(--space-3) rounded-md px-(--space-3) py-(--space-2) text-sm lg:min-h-0 ${
                  rail ? 'lg:flex-col lg:justify-center lg:gap-0.5 lg:px-1 lg:py-2 lg:text-[11px]' : ''
                } ${
                  active ? 'bg-panel2 text-accent' : 'text-muted hover:bg-panel2 hover:text-fg'
                } ${n.id === 'settings' ? 'lg:mt-auto' : ''}`}
              >
                <Icon name={n.id} />
                <span className={rail ? 'lg:sr-only' : ''}>{label}</span>
                {n.id === 'users' && pending > 0 && (
                  <span className={`badge ml-auto ${rail ? 'lg:ml-0' : ''}`} title={tp('shell.pendingBadge', pending)}>
                    <span aria-hidden="true">{pending}</span>
                    <span className="sr-only">{tp('shell.pendingSr', pending)}</span>
                  </span>
                )}
              </Link>
            );
          })}
          {me && !wide && (
            <div className="mt-auto border-t border-line pt-2 sm:hidden">
              <p className="truncate px-(--space-3) pb-(--space-2) text-muted">{me.display_name ?? me.user_name}</p>
              <button type="button" className="btn w-full" onClick={() => void signOut()}>
                {t('common.signOut')}
              </button>
            </div>
          )}
        </nav>
        <main className="min-w-0 flex-1 p-(--space-3) pb-[calc(var(--space-3)+env(safe-area-inset-bottom))]">{children}</main>
      </div>
    </div>
  );
}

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
