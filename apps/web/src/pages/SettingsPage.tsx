import { useState } from 'react';
import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { getAbout, getAppearance, getHealthOverview, getMyNotifications, getRegistration, listNodes, putRegistration } from '../api/client.ts';
import type { Registration } from '../api/types.ts';
import { ChangePasswordForm } from './ChangePasswordPage.tsx';
import { describeAuthError } from './AuthForm.tsx';
import { useAuth } from '../auth.tsx';
import { Guard } from '../components/Guard.tsx';
import { Card, PageTitle, ResourceView, Unavailable } from '../components/ResourceView.tsx';
import { ReserveBar, StatusBadge } from '../components/StatusBadge.tsx';
import { SETTINGS_SECTIONS, allowed, useRoles } from '../lib/access.ts';
import { formatBytes, formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { useSidebar, type SidebarMode } from '../lib/sidebar.ts';
import { currentTheme, setTheme, type Theme } from '../lib/theme.ts';
import { LOCALES, setLocale, useLocale, useT, type Locale, type MessageKey } from '../i18n/index.ts';
import { NotFoundPage } from './NotFoundPage.tsx';
import { AnimationSettings } from './AnimationSettings.tsx';
import { InstanceTimeSettings } from './InstanceTimeSettings.tsx';

export function SettingsPage() {
  const t = useT();
  const roles = useRoles();
  const sections = SETTINGS_SECTIONS.filter((s) => allowed(roles, s.access));
  const first = sections[0];
  return (
    <>
      <PageTitle>{t('nav.settings')}</PageTitle>
      <div className="grid gap-4 md:grid-cols-[13rem_1fr]">
        <nav aria-label={t('nav.settings')} className="flex gap-1 overflow-x-auto md:flex-col">
          {sections.map((s) => (
            <NavLink
              key={s.id}
              to={`/settings/${s.id}`}
              className={({ isActive }) => `whitespace-nowrap rounded px-3 py-1.5 ${isActive ? 'bg-panel2 text-fg' : 'text-muted hover:text-fg'}`}
            >
              {t(s.labelKey)}
            </NavLink>
          ))}
        </nav>
        <div className="min-w-0">
          <Routes>
            <Route index element={first ? <Navigate to={first.id} replace /> : <NotFoundPage />} />
            <Route path="general" element={<Guard access={['admin', 'operator']}><General /></Guard>} />
            <Route path="storage" element={<Guard access={['admin', 'operator']}><Storage /></Guard>} />
            <Route path="account" element={<Account />} />
            <Route path="sign-up" element={<Guard access={['admin']}><SignUpSetting /></Guard>} />
            <Route path="notifications" element={<Notifications />} />
            <Route path="appearance" element={<AppearanceSettings />} />
            <Route path="nodes" element={<Guard access={['admin']}><Nodes /></Guard>} />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </div>
      </div>
    </>
  );
}

function General() {
  const t = useT();
  const { state } = useAuth();
  const about = useResource(getAbout);
  const me = state.status === 'ready' ? state.me : null;
  return (
    <div className="space-y-3">
      <Card title={t('settings.section.account')}>
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
          <dt className="text-muted">{t('settings.user')}</dt><dd>{me?.display_name ?? me?.user_name}</dd>
          <dt className="text-muted">{t('settings.roles')}</dt><dd>{me?.roles.join(', ')}</dd>
          <dt className="text-muted">{t('settings.oneTimeCode')}</dt><dd>{me?.totp_enabled ? t('common.on') : t('common.off')}</dd>
        </dl>
      </Card>
      <InstanceTimeSettings />
      <Card title={t('settings.about')}>
        <ResourceView resource={about} title={t('settings.versionInfo')} what={t('settings.versionWhat')}>
          {(a) => (
            <p>
              {a.name} {a.version}
              {a.commit ? ` (${a.commit.slice(0, 7)})` : ''}. {t('settings.license', { license: a.license })}{' '}
              <a className="text-accent hover:underline" href={a.source_url} rel="noreferrer">{t('settings.source')}</a>
            </p>
          )}
        </ResourceView>
      </Card>
    </div>
  );
}

function Account() {
  const t = useT();
  return (
    <div className="max-w-md space-y-3">
      <Card title={t('settings.changePassword')}>
        <ChangePasswordForm />
      </Card>
    </div>
  );
}

function SignUpSetting() {
  const t = useT();
  const setting = useResource(getRegistration);
  const [saved, setSaved] = useState<Registration | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function choose(value: Registration) {
    setBusy(true);
    setError(null);
    try {
      setSaved((await putRegistration({ registration: value })).registration);
    } catch (err) {
      setError(describeAuthError(err));
    }
    setBusy(false);
  }

  return (
    <Card title={t('settings.section.signUp')}>
      <ResourceView resource={setting} title={t('settings.signUpSetting')} what={t('settings.signUpWhat')}>
        {(s) => {
          const value = saved ?? s.registration;
          return (
            <div className="space-y-2">
              <fieldset className="space-y-2" disabled={busy}>
                <legend className="sr-only">{t('settings.section.signUp')}</legend>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'approval'} onChange={() => void choose('approval')} />
                  <span>{t('settings.signUp.approval')}</span>
                </label>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'disabled'} onChange={() => void choose('disabled')} />
                  <span>{t('settings.signUp.disabled')}</span>
                </label>
              </fieldset>
              {error && <p role="alert" className="text-danger">{error}</p>}
            </div>
          );
        }}
      </ResourceView>
    </Card>
  );
}

function Storage() {
  const t = useT();
  const overview = useResource(getHealthOverview);
  return (
    <div className="space-y-3">
      <Card title={t('settings.freeSpace')}>
        <ResourceView resource={overview} title={t('settings.storageFigures')} what={t('settings.storageWhat')}>
          {(o) => {
            const nodes = o.nodes.filter((n) => n.reserve);
            return nodes.length === 0 ? (
              <p className="text-muted">{t('settings.noStorage')}</p>
            ) : (
              <ul className="space-y-3">
                {nodes.map((n) => (
                  <li key={n.node_id} className="space-y-1">
                    <p className="font-medium">{n.node_id}</p>
                    {n.reserve && (
                      <>
                        <ReserveBar free={n.reserve.free_bytes} reserve={n.reserve.reserve_bytes} />
                        <p className="text-xs text-muted">{t('settings.freeReserve', { free: formatBytes(n.reserve.free_bytes), reserve: formatBytes(n.reserve.reserve_bytes) })}</p>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            );
          }}
        </ResourceView>
      </Card>
      <Unavailable title={t('settings.retentionTitle')} what={t('settings.retentionWhat')} />
    </div>
  );
}

function Notifications() {
  const t = useT();
  const notify = useResource(getMyNotifications);
  return (
    <ResourceView resource={notify} title={t('settings.notifTitle')} what={t('settings.notifWhat')}>
      {(n) => (
        <div className="space-y-3">
          <Card title={t('settings.ntfy.title')}>
            <p>
              {t('settings.ntfy.line', {
                state: n.ntfy.enabled ? t('settings.ntfy.on') : t('settings.ntfy.off'),
                server: n.ntfy.server ? t('settings.ntfy.serverPart', { server: n.ntfy.server }) : '',
                topic: n.ntfy.topic_set ? t('settings.ntfy.topicSet') : t('settings.ntfy.topicNotSet'),
              })}
            </p>
            <p className="text-muted">{t('settings.ntfy.last', { when: formatDateTime(n.ntfy.status.last_delivery_utc) })}</p>
          </Card>
          <Card title={t('settings.browser.title')}>
            <p>{t('settings.browser.line', { toast: n.browser.toast ? t('common.on') : t('common.off'), system: n.browser.system_notification ? t('common.on') : t('common.off') })}</p>
          </Card>
          <Card title={t('settings.filters.title')}>
            <p>{t('settings.filters.cameras', { list: n.camera_ids.length ? n.camera_ids.join(', ') : t('settings.filters.allVisible') })}</p>
            <p>{t('settings.filters.labels', { list: n.labels.length ? n.labels.join(', ') : t('settings.filters.all') })}</p>
          </Card>
          <p className="text-xs text-muted">{t('settings.readOnly')}</p>
        </div>
      )}
    </ResourceView>
  );
}

const SIDEBAR_CHOICES: { mode: SidebarMode; labelKey: MessageKey; hintKey: MessageKey }[] = [
  { mode: 'expanded', labelKey: 'settings.sidebar.full', hintKey: 'settings.sidebar.fullHint' },
  { mode: 'rail', labelKey: 'settings.sidebar.iconsOnly', hintKey: 'settings.sidebar.iconsOnlyHint' },
  { mode: 'hidden', labelKey: 'settings.sidebar.hidden', hintKey: 'settings.sidebar.hiddenHint' },
];

function SidebarSetting() {
  const t = useT();
  const { state } = useAuth();
  const sidebar = useSidebar(state.status === 'ready' ? state.me.id : null);
  return (
    <Card title={t('settings.sidebar.title')}>
      <fieldset className="space-y-2">
        <legend className="sr-only">{t('settings.sidebar.title')}</legend>
        {SIDEBAR_CHOICES.map((c) => (
          <label key={c.mode} className="flex items-start gap-2">
            <input type="radio" name="sidebar" checked={sidebar.pref.mode === c.mode} onChange={() => sidebar.setMode(c.mode)} />
            <span>
              {t(c.labelKey)}
              <span className="block text-xs text-muted">{t(c.hintKey)}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <p className="mt-2 text-xs text-muted">{t('settings.sidebar.note')}</p>
    </Card>
  );
}

function LanguageSetting() {
  const t = useT();
  const locale = useLocale();
  return (
    <Card title={t('settings.language.title')}>
      <label className="flex items-center gap-2">
        <span className="sr-only">{t('settings.language.label')}</span>
        <select
          className="field !w-auto"
          value={locale}
          onChange={(e) => setLocale(e.target.value as Locale)}
          aria-label={t('settings.language.label')}
        >
          {LOCALES.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">{t('settings.language.hint')}</p>
    </Card>
  );
}

function AppearanceSettings() {
  const t = useT();
  const [theme, setLocal] = useState<Theme>(currentTheme());
  const instance = useResource(getAppearance);
  const pick = (next: Theme) => {
    setTheme(next);
    setLocal(next);
  };
  return (
    <div className="space-y-3">
      <LanguageSetting />
      <Card title={t('settings.theme.title')}>
        <fieldset className="flex gap-4">
          <legend className="sr-only">{t('settings.theme.legend')}</legend>
          {(['light', 'dark'] as const).map((option) => (
            <label key={option} className="flex items-center gap-2">
              <input type="radio" name="theme" checked={theme === option} onChange={() => pick(option)} />
              {option === 'light' ? t('shell.themeLight') : t('shell.themeDark')}
            </label>
          ))}
        </fieldset>
        <p className="mt-2 text-xs text-muted">{t('settings.savedHere')}</p>
      </Card>
      <SidebarSetting />
      <Card title={t('settings.instanceDefault')}>
        <ResourceView resource={instance} title={t('settings.instanceAppearance')} what={t('settings.instanceWhat')}>
          {(a) => (
            <p>
              {t('settings.instanceLine', { theme: a.default_theme, scale: a.default_scale })}{' '}
              {a.locked ? t('settings.lockedByAdmin') : t('settings.chooseOwn')}
            </p>
          )}
        </ResourceView>
      </Card>
      <AnimationSettings />
    </div>
  );
}

function Nodes() {
  const t = useT();
  const nodes = useResource(listNodes);
  return (
    <ResourceView resource={nodes} title={t('settings.nodeList')} what={t('settings.nodesWhat')}>
      {({ nodes: list }) =>
        list.length === 0 ? (
          <p className="text-muted">{t('settings.noNodes')}</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-line bg-panel">
            <table className="w-full text-left">
              <caption className="sr-only">{t('settings.section.nodes')}</caption>
              <thead className="text-xs uppercase text-muted">
                <tr>
                  <th className="p-2">{t('settings.nodes.node')}</th>
                  <th className="p-2">{t('settings.nodes.role')}</th>
                  <th className="p-2">{t('settings.nodes.state')}</th>
                  <th className="p-2">{t('settings.nodes.version')}</th>
                  <th className="p-2">{t('settings.nodes.lastContact')}</th>
                </tr>
              </thead>
              <tbody>
                {list.map((n) => (
                  <tr key={n.node_id} className="border-t border-line">
                    <td className="p-2 font-medium">{n.node_id}</td>
                    <td className="p-2">{n.role}</td>
                    <td className="p-2"><StatusBadge value={n.enabled ? n.state : 'disabled'} /></td>
                    <td className="p-2">{n.version ?? '-'}</td>
                    <td className="p-2">{formatDateTime(n.last_contact_utc)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      }
    </ResourceView>
  );
}
