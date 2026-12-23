import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { Guard } from '../components/Guard.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { SETTINGS_SECTIONS, allowed, useRoles } from '../lib/access.ts';
import { useT } from '../i18n/index.ts';
import { NotFoundPage } from './NotFoundPage.tsx';
import { AccountSettings } from './settings/AccountSettings.tsx';
import { AppearanceSettings } from './settings/AppearanceSettings.tsx';
import { GeneralSettings } from './settings/GeneralSettings.tsx';
import { NodesSettings } from './settings/NodesSettings.tsx';
import { NotificationsSettings } from './settings/NotificationsSettings.tsx';
import { SignUpSettings } from './settings/SignUpSettings.tsx';
import { LiveSettings } from './settings/LiveSettings.tsx';
import { StorageSettings } from './settings/StorageSettings.tsx';

/** Settings routes: the section list, and one component per section under pages/settings. */
export function SettingsPage() {
  const t = useT();
  const roles = useRoles();
  const sections = SETTINGS_SECTIONS.filter((s) => allowed(roles, s.access));
  const first = sections[0];
  return (
    <>
      <PageHeader>{t('nav.settings')}</PageHeader>
      <div className="settings-grid grid gap-4 md:grid-cols-[13rem_1fr]">
        <nav aria-label={t('nav.settings')} className="settings-nav flex gap-1 overflow-x-auto md:flex-col md:overflow-visible">
          {sections.map((s) => (
            <NavLink
              key={s.id}
              to={`/settings/${s.id}`}
              className={({ isActive }) => `whitespace-nowrap rounded-control px-3 py-1.5 ${isActive ? 'bg-panel2 text-fg' : 'text-muted hover:text-fg'}`}
            >
              {t(s.labelKey)}
            </NavLink>
          ))}
        </nav>
        <div className="settings-body min-w-0">
          <Routes>
            <Route index element={first ? <Navigate to={first.id} replace /> : <NotFoundPage />} />
            <Route path="general" element={<Guard access={['admin', 'operator']}><GeneralSettings /></Guard>} />
            <Route path="storage" element={<Guard access={['admin', 'operator']}><StorageSettings /></Guard>} />
            <Route path="account" element={<AccountSettings />} />
            <Route path="sign-up" element={<Guard access={['admin']}><SignUpSettings /></Guard>} />
            <Route path="notifications" element={<NotificationsSettings />} />
            <Route path="appearance" element={<AppearanceSettings />} />
            <Route path="nodes" element={<Guard access={['admin']}><NodesSettings /></Guard>} />
            <Route path="live" element={<Guard access={['admin']}><LiveSettings /></Guard>} />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </div>
      </div>
    </>
  );
}
