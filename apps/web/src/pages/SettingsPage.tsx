import { useState } from 'react';
import { Navigate, NavLink, Route, Routes } from 'react-router-dom';
import { getAbout, getHealthOverview, getRegistration, listCameras, listNodes, putRegistration } from '../api/client.ts';
import type { Registration, UserNotifySettings } from '../api/types.ts';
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
import { useAppearance } from '../appearance/provider.tsx';
import type { Density } from '../appearance/builtins.ts';
import { DENSITIES, DENSITY_KEY, InstanceAppearanceSettings, PaletteEditor } from './InstanceAppearanceSettings.tsx';
import { describeHubError } from '../lib/errors.ts';
import { LOCALES, useT, type Locale, type MessageKey } from '../i18n/index.ts';
import { NODE_ROLE, ROLE, labelFor, themeText } from '../i18n/labels.ts';
import { NotFoundPage } from './NotFoundPage.tsx';
import { AnimationSettings } from './AnimationSettings.tsx';
import { InstanceTimeSettings } from './InstanceTimeSettings.tsx';
import { useMotion } from '../motion.tsx';
import { NotifyControls } from '../components/NotifyMenu.tsx';
import { toWrite } from '../lib/notify/settings.ts';
import { useNotify } from '../notify.tsx';

export function SettingsPage() {
  const t = useT();
  const roles = useRoles();
  const sections = SETTINGS_SECTIONS.filter((s) => allowed(roles, s.access));
  const first = sections[0];
  return (
    <>
      <PageTitle>{t('nav.settings')}</PageTitle>
      <div className="grid gap-4 md:grid-cols-[13rem_1fr]">
        <nav aria-label={t('nav.settings')} className="flex flex-wrap gap-1 md:flex-col">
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
          <dt className="text-muted">{t('settings.roles')}</dt><dd>{me?.roles.map((r) => labelFor(t, ROLE, r)).join(', ')}</dd>
          <dt className="text-muted">{t('settings.oneTimeCode')}</dt><dd>{me?.totp_enabled ? t('common.on') : t('common.off')}</dd>
        </dl>
      </Card>
      <InstanceTimeSettings />
      <InstanceLanguageSetting />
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
  const n = useNotify();
  return (
    <div className="space-y-3">
      <Card title={t('notify.title')}>
        <NotifyControls />
        <p className="mt-3 text-xs text-muted">{t('notify.pageOpenNote')}</p>
      </Card>
      {n.prefs.status === 'ready' && <NotifyDelivery doc={n.prefs.doc} />}
      <Card title={t('settings.ntfy.title')}>
        <p className="text-muted">{t('notify.ntfyLater')}</p>
      </Card>
    </div>
  );
}

const browserZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

/** Camera filter, quiet hours and in-page messages: saved together. */
function NotifyDelivery({ doc }: { doc: UserNotifySettings }) {
  const t = useT();
  const n = useNotify();
  const cameras = useResource(listCameras);
  const [draft, setDraft] = useState(() => toWrite(doc));
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'failed'>('idle');
  const quiet = draft.quiet_hours;

  function edit(change: Partial<typeof draft>) {
    setDraft((d) => ({ ...d, ...change }));
    setState('idle');
  }

  function toggleCamera(id: string, on: boolean) {
    const ids = on ? [...draft.camera_ids, id] : draft.camera_ids.filter((x) => x !== id);
    edit({ camera_ids: ids });
  }

  async function save() {
    setState('saving');
    try {
      // Categories are saved as they change; a write without them leaves them as stored.
      const write = { ...draft };
      delete write.categories;
      await n.save(write);
      setState('saved');
    } catch {
      setState('failed');
    }
  }

  return (
    <Card title={t('notify.delivery')}>
      <div className="space-y-4">
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">{t('notify.cameras')}</legend>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={draft.camera_ids.length === 0} onChange={(e) => e.target.checked && edit({ camera_ids: [] })} />
            {t('notify.allCameras')}
          </label>
          {cameras.status === 'ready' &&
            cameras.data.map((c) => (
              <label key={c.id} className="flex items-center gap-2 pl-5">
                <input type="checkbox" checked={draft.camera_ids.includes(c.id)} onChange={(e) => toggleCamera(c.id, e.target.checked)} />
                {c.name}
              </label>
            ))}
        </fieldset>
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">{t('notify.quiet')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={quiet.enabled}
              onChange={(e) => edit({ quiet_hours: { ...quiet, enabled: e.target.checked, timezone: quiet.enabled ? quiet.timezone : browserZone() } })}
            />
            {t('notify.quietOn')}
          </label>
          <div className="flex flex-wrap items-center gap-2 pl-5">
            <label className="flex items-center gap-1">
              {t('notify.quietFrom')}
              <input type="time" className="field !w-auto" value={quiet.start} disabled={!quiet.enabled} onChange={(e) => edit({ quiet_hours: { ...quiet, start: e.target.value } })} />
            </label>
            <label className="flex items-center gap-1">
              {t('notify.quietTo')}
              <input type="time" className="field !w-auto" value={quiet.end} disabled={!quiet.enabled} onChange={(e) => edit({ quiet_hours: { ...quiet, end: e.target.value } })} />
            </label>
            <span className="text-xs text-muted">{t('notify.quietZone', { zone: quiet.timezone })}</span>
          </div>
        </fieldset>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={draft.browser.toast} onChange={(e) => edit({ browser: { ...draft.browser, toast: e.target.checked } })} />
          <span>
            {t('notify.toast')}
            <span className="block text-xs text-muted">{t('notify.toastHint')}</span>
          </span>
        </label>
        <div className="flex items-center gap-3">
          <button type="button" className="btn btn-primary" disabled={state === 'saving'} onClick={() => void save()}>
            {t('notify.save')}
          </button>
          {state === 'saved' && <span role="status" className="text-xs text-muted">{t('notify.saved')}</span>}
          {state === 'failed' && <span role="alert" className="text-xs text-danger">{t('notify.saveFailed')}</span>}
        </div>
      </div>
    </Card>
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

/** The option that clears the user's choice, so the instance default applies again. */
const FOLLOW_INSTANCE = '';

/** The signed-in user's language. It is saved to the account, so it follows the user to other browsers. */
function LanguageSetting() {
  const t = useT();
  const { userLanguage, saveUserLanguage } = useMotion();
  const [error, setError] = useState<string | null>(null);
  const choose = async (value: string) => {
    setError(null);
    try {
      await saveUserLanguage(value === FOLLOW_INSTANCE ? null : (value as Locale));
    } catch (err) {
      setError(describeAuthError(err));
    }
  };
  return (
    <Card title={t('settings.language.title')}>
      <label className="flex items-center gap-2">
        <span className="sr-only">{t('settings.language.label')}</span>
        <select
          className="field !w-auto"
          value={userLanguage ?? FOLLOW_INSTANCE}
          onChange={(e) => void choose(e.target.value)}
          aria-label={t('settings.language.label')}
        >
          <option value={FOLLOW_INSTANCE}>{t('settings.language.instance')}</option>
          {LOCALES.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">{t('settings.language.hint')}</p>
      {error && <p role="alert" className="text-danger">{error}</p>}
    </Card>
  );
}

/** The instance default language, for users who have not chosen one. An admin sets it; others see nothing here. */
function InstanceLanguageSetting() {
  const t = useT();
  const { isAdmin, instanceLanguage, saveInstanceLanguage } = useMotion();
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return null;
  const choose = async (value: string) => {
    setError(null);
    try {
      await saveInstanceLanguage(value === FOLLOW_INSTANCE ? null : (value as Locale));
    } catch (err) {
      setError(describeAuthError(err));
    }
  };
  return (
    <Card title={t('settings.instanceLanguage.title')}>
      <label className="flex flex-wrap items-center gap-2">
        <span className="w-40 text-muted">{t('settings.instanceLanguage.label')}</span>
        <select
          className="field !w-auto"
          value={instanceLanguage ?? FOLLOW_INSTANCE}
          onChange={(e) => void choose(e.target.value)}
          aria-label={t('settings.instanceLanguage.label')}
        >
          <option value={FOLLOW_INSTANCE}>{t('settings.instanceLanguage.browser')}</option>
          {LOCALES.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">{t('settings.instanceLanguage.hint')}</p>
      {error && <p role="alert" className="text-danger">{error}</p>}
    </Card>
  );
}

/** Text sizes a user may pick, in percent of the default. The hub and the browser both clamp to 85-130. */
const TEXT_SCALES = [85, 90, 95, 100, 105, 110, 115, 120, 125, 130] as const;

function AppearanceSettings() {
  const t = useT();
  const { resolved, appearance, settings, isAdmin, saveUserTheme, saveUserSettings, saveInstance } = useAppearance();
  const [error, setError] = useState<string | null>(null);
  const palettes = appearance?.palettes ?? [];
  const options = ['graphite', 'amoled', 'light', ...palettes.map((p) => `palette:${p.id}`)];
  const label = (ref: string) => themeText(t, ref, palettes);
  const run = (change: () => Promise<void>) => {
    setError(null);
    change().catch((err: unknown) => setError(describeHubError(err)));
  };
  const locked = resolved.locked;
  return (
    <div className="space-y-3">
      <LanguageSetting />
      <Card title={t('settings.theme.userTitle')}>
        <fieldset className="flex flex-wrap gap-x-4 gap-y-2" disabled={locked}>
          <legend className="sr-only">{t('settings.theme.legend')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="theme"
              checked={settings?.theme == null}
              onChange={() => run(() => saveUserTheme(null))}
            />
            {t('settings.theme.followInstance')}
          </label>
          {options.map((ref) => (
            <label key={ref} className="flex items-center gap-2">
              <input
                type="radio"
                name="theme"
                checked={settings?.theme === ref}
                onChange={() => run(() => saveUserTheme(ref))}
              />
              {label(ref)}
            </label>
          ))}
        </fieldset>
        {locked ? (
          <p className="mt-2 text-xs text-muted" role="status">{t('err.code.appearance_locked')}</p>
        ) : (
          <p className="mt-2 text-xs text-muted">{t('settings.theme.accountHelp')}</p>
        )}
        {error ? <p className="mt-2 text-xs text-danger" role="alert">{error}</p> : null}
      </Card>
      <Card title={t('settings.density.userTitle')}>
        <fieldset className="flex flex-wrap gap-x-4 gap-y-2" disabled={locked}>
          <legend className="sr-only">{t('settings.density.legend')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="density"
              checked={settings?.density == null}
              onChange={() => run(() => saveUserSettings({ density: null }))}
            />
            {t('settings.theme.followInstance')}
          </label>
          {DENSITIES.map((d) => (
            <label key={d} className="flex items-center gap-2">
              <input
                type="radio"
                name="density"
                checked={settings?.density === d}
                onChange={() => run(() => saveUserSettings({ density: d as Density }))}
              />
              {t(DENSITY_KEY[d])}
            </label>
          ))}
        </fieldset>
        {locked ? <p className="mt-2 text-xs text-muted">{t('settings.density.locked')}</p> : <p className="mt-2 text-xs text-muted">{t('settings.density.accountHelp')}</p>}
      </Card>
      <Card title={t('settings.scale.userTitle')}>
        <label className="flex flex-wrap items-center gap-2">
          {t('settings.scale.label')}
          <select
            aria-label={t('settings.scale.label')}
            className="field"
            disabled={locked}
            value={settings?.scale == null ? 'default' : String(settings.scale)}
            onChange={(e) => run(() => saveUserSettings({ scale: e.target.value === 'default' ? null : Number(e.target.value) }))}
          >
            <option value="default">{t('settings.scale.instanceDefault', { scale: appearance?.default_scale ?? 100 })}</option>
            {TEXT_SCALES.map((v) => (
              <option key={v} value={v}>{v}%</option>
            ))}
          </select>
        </label>
        {locked ? <p className="mt-2 text-xs text-muted">{t('settings.scale.locked')}</p> : <p className="mt-2 text-xs text-muted">{t('settings.scale.accountHelp')}</p>}
      </Card>
      <SidebarSetting />
      <Card title={t('settings.instanceDefault')}>
        {appearance ? (
          <>
            <p>
              {t('settings.instanceLine', { theme: label(appearance.default_theme), scale: appearance.default_scale })}{' '}
              {appearance.locked ? t('settings.lockedByAdmin') : t('settings.chooseOwn')}
            </p>
            {isAdmin ? (
              <label className="mt-3 flex flex-wrap items-center gap-2">
                {t('settings.theme.instanceLabel')}
                <select
                  className="field"
                  value={appearance.default_theme}
                  onChange={(e) => run(() => saveInstance({ default_theme: e.target.value }))}
                >
                  {options.map((ref) => (
                    <option key={ref} value={ref}>{label(ref)}</option>
                  ))}
                </select>
              </label>
            ) : null}
            {isAdmin ? <InstanceAppearanceSettings /> : null}
          </>
        ) : (
          <p className="text-muted">{t('settings.instanceUnavailable')}</p>
        )}
      </Card>
      {isAdmin && appearance ? <PaletteEditor /> : null}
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
            <table className="w-full text-left table-stack">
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
                    <td data-label={t('settings.nodes.node')} className="p-2 font-medium">{n.node_id}</td>
                    <td data-label={t('settings.nodes.role')} className="p-2">{labelFor(t, NODE_ROLE, n.role)}</td>
                    <td data-label={t('settings.nodes.state')} className="p-2"><StatusBadge value={n.enabled ? n.state : 'disabled'} /></td>
                    <td data-label={t('settings.nodes.version')} className="p-2">{n.version ?? '-'}</td>
                    <td data-label={t('settings.nodes.lastContact')} className="p-2">{formatDateTime(n.last_contact_utc)}</td>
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
