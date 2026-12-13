import { useEffect, useState, type ReactNode } from 'react';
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
 * One nav element, restyled by width: a bottom bar on phones, an icon rail from 768 px
 * and a labelled sidebar from 1024 px. Items the role may not use are not rendered.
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

  // Switches between light and graphite and saves the choice to the account.
  function toggle() {
    void saveUserTheme(light ? 'graphite' : 'light');
  }

  const items = NAV.filter((n) => allowed(roles, n.access));
  const pending = usePendingCount(roles.includes('admin'), pathname);
  const { test } = useMotion();

  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-10 flex h-12 items-center gap-(--space-3) border-b border-line bg-panel px-(--space-3)">
        <button
          type="button"
          className="btn !px-2"
          onClick={() => sidebar.toggle(wide)}
          aria-label={mode === 'hidden' || mode === 'rail' ? t('shell.showMenu') : t('shell.collapseMenu')}
          aria-expanded={mode === 'expanded'}
          aria-controls="main-nav"
          title={mode === 'hidden' || mode === 'rail' ? t('shell.showMenu') : t('shell.collapseMenu')}
        >
          <Icon name="menu" />
        </button>
        <Link to="/" className="text-base">
          <Brand />
        </Link>
        <div className="ml-auto flex items-center gap-2">
          <NotifyMenu />
          <button type="button" className="btn" onClick={toggle} disabled={resolved.locked} aria-label={t('shell.switchTheme')} title={t('shell.switchTheme')}>
            {light ? t('shell.themeDark') : t('shell.themeLight')}
          </button>
          {me && (
            <span className="hidden text-muted sm:inline" title={me.roles.map((r) => labelFor(t, ROLE, r)).join(', ')}>
              {me.display_name ?? me.user_name}
            </span>
          )}
          <button type="button" className="btn" onClick={() => void signOut()}>
            {t('common.signOut')}
          </button>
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
      <div className="flex flex-1">
        <nav
          id="main-nav"
          aria-label={t('shell.mainNav')}
          hidden={mode === 'hidden'}
          data-sidebar={mode}
          className={`fixed inset-x-0 bottom-0 z-20 flex overflow-x-auto border-t border-line bg-panel md:sticky md:inset-x-auto md:bottom-auto md:top-12 md:h-[calc(100vh-3rem)] md:w-14 md:shrink-0 md:flex-col md:gap-(--space-1) md:overflow-y-auto md:border-r md:border-t-0 md:p-(--space-2) ${mode === 'rail' ? '' : 'lg:w-48'}`}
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
                className={`flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 px-1 py-1.5 text-[11px] md:min-w-0 md:flex-none md:rounded-md md:p-2.5 ${
                  mode === 'rail' ? '' : 'lg:flex-row lg:justify-start lg:gap-3 lg:px-3 lg:text-sm'
                } ${
                  active ? 'bg-panel2 text-accent' : 'text-muted hover:bg-panel2 hover:text-fg'
                } ${n.id === 'settings' ? 'md:mt-auto' : ''}`}
              >
                <Icon name={n.id} />
                <span className={mode === 'rail' ? 'sr-only' : 'sr-only lg:not-sr-only'}>{label}</span>
                {n.id === 'users' && pending > 0 && (
                  <span className={`badge ${mode === 'rail' ? '' : 'lg:ml-auto'}`} title={tp('shell.pendingBadge', pending)}>
                    <span aria-hidden="true">{pending}</span>
                    <span className="sr-only">{tp('shell.pendingSr', pending)}</span>
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
        <main className={`min-w-0 flex-1 p-(--space-3) md:pb-3 ${mode === 'hidden' ? '' : 'pb-20'}`}>{children}</main>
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
