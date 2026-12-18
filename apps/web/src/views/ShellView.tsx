import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { isNavActive } from '../lib/access.ts';
import { Brand } from '../components/Brand.tsx';
import { Icon, type IconName } from '../components/Icon.tsx';
import { NotifyMenu } from '../components/NotifyMenu.tsx';
import type { ShellModel } from '../hooks/useShell.ts';
import { tp, useT } from '../i18n/index.ts';
import { ROLE, labelFor } from '../i18n/labels.ts';

/** Header, side menu or drawer, and the page area. Presents what useShell returns. */
export function ShellView({ children, ...s }: ShellModel & { children: ReactNode }) {
  const t = useT();
  const { me, light, resolved, drawerOpen, closeDrawer, menuButton, nav, wide, mode, menuLabel, rail, hiddenMenu, pathname, items, pending, testActive, onMenuClick, onNavKeyDown, toggleTheme, signOut } = s;
  return (
    <div className="flex min-h-screen flex-col pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)]">
      <header className="app-header sticky top-0 z-10 flex h-(--chrome-h) items-center gap-(--space-2) border-b border-line bg-panel px-(--space-3) pt-[env(safe-area-inset-top)] sm:gap-(--space-3)">
        <button
          ref={menuButton}
          type="button"
          className="btn menu-toggle !px-2"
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
            onClick={toggleTheme}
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
      {testActive && (
        <div role="status" className="border-b border-line bg-panel2 px-3 py-1.5 text-xs">
          {t('shell.animationTest')}{' '}
          <Link to="/settings/appearance" className="text-accent hover:underline">
            {t('shell.animationSettings')}
          </Link>
        </div>
      )}
      {drawerOpen && (
        <div aria-hidden="true" className="drawer-backdrop fixed inset-0 z-30 bg-black/50" onClick={closeDrawer} />
      )}
      <div className="shell-body flex flex-1">
        <nav
          ref={nav}
          id="main-nav"
          aria-label={t('shell.mainNav')}
          hidden={hiddenMenu}
          data-sidebar={wide ? mode : 'drawer'}
          onKeyDown={onNavKeyDown}
          className={`fixed inset-y-0 left-0 z-40 flex w-64 max-w-[85vw] flex-col gap-(--space-1) overflow-y-auto border-r border-line bg-panel p-(--space-2) pb-[calc(var(--space-2)+env(safe-area-inset-bottom))] pt-[calc(var(--space-2)+env(safe-area-inset-top))] transition-transform duration-200 ${
            drawerOpen ? 'visible translate-x-0' : 'invisible -translate-x-full'
          } lg:visible lg:sticky lg:left-auto lg:top-(--chrome-h) lg:z-auto lg:h-[calc(100dvh-var(--chrome-h))] lg:shrink-0 lg:translate-x-0 lg:overflow-y-auto lg:border-t-0 lg:pb-(--space-2) lg:pt-(--space-2) lg:transition-none ${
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
                onClick={closeDrawer}
                className={`flex min-h-11 min-w-0 items-center gap-(--space-3) rounded-md px-(--space-3) py-(--space-2) text-sm lg:min-h-0 ${
                  rail ? 'lg:flex-col lg:justify-center lg:gap-0.5 lg:px-1 lg:py-2 lg:text-1' : ''
                } ${
                  active ? 'bg-panel2 text-accent' : 'text-muted hover:bg-panel2 hover:text-fg'
                } ${n.id === 'settings' ? 'lg:mt-auto' : ''}`}
              >
                <Icon name={n.id as IconName} />
                <span className={`nav-label ${rail ? 'lg:sr-only' : ''}`}>{label}</span>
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
