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
import { NotFoundPage } from './NotFoundPage.tsx';
import { AnimationSettings } from './AnimationSettings.tsx';

export function SettingsPage() {
  const roles = useRoles();
  const sections = SETTINGS_SECTIONS.filter((s) => allowed(roles, s.access));
  const first = sections[0];
  return (
    <>
      <PageTitle>Settings</PageTitle>
      <div className="grid gap-4 md:grid-cols-[13rem_1fr]">
        <nav aria-label="Settings" className="flex gap-1 overflow-x-auto md:flex-col">
          {sections.map((s) => (
            <NavLink
              key={s.id}
              to={`/settings/${s.id}`}
              className={({ isActive }) => `whitespace-nowrap rounded px-3 py-1.5 ${isActive ? 'bg-panel2 text-fg' : 'text-muted hover:text-fg'}`}
            >
              {s.label}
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
  const { state } = useAuth();
  const about = useResource(getAbout);
  const me = state.status === 'ready' ? state.me : null;
  return (
    <div className="space-y-3">
      <Card title="Account">
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
          <dt className="text-muted">User</dt><dd>{me?.display_name ?? me?.user_name}</dd>
          <dt className="text-muted">Roles</dt><dd>{me?.roles.join(', ')}</dd>
          <dt className="text-muted">One-time code</dt><dd>{me?.totp_enabled ? 'on' : 'off'}</dd>
        </dl>
      </Card>
      <Card title="About this hub">
        <ResourceView resource={about} title="version information" what="show the running version, license and source link.">
          {(a) => (
            <p>
              {a.name} {a.version}
              {a.commit ? ` (${a.commit.slice(0, 7)})` : ''}. License {a.license}.{' '}
              <a className="text-accent hover:underline" href={a.source_url} rel="noreferrer">Corresponding source</a>
            </p>
          )}
        </ResourceView>
      </Card>
    </div>
  );
}

function Account() {
  return (
    <div className="max-w-md space-y-3">
      <Card title="Change password">
        <ChangePasswordForm />
      </Card>
    </div>
  );
}

function SignUpSetting() {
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
    <Card title="Sign-up">
      <ResourceView resource={setting} title="the sign-up setting" what="let an admin turn sign-up on or off.">
        {(s) => {
          const value = saved ?? s.registration;
          return (
            <div className="space-y-2">
              <fieldset className="space-y-2" disabled={busy}>
                <legend className="sr-only">Sign-up</legend>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'approval'} onChange={() => void choose('approval')} />
                  <span>Open with approval. Anyone who reaches the sign-in page may ask for an account; it stays pending until an admin approves it.</span>
                </label>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'disabled'} onChange={() => void choose('disabled')} />
                  <span>Off. Only admins create accounts.</span>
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
  const overview = useResource(getHealthOverview);
  return (
    <div className="space-y-3">
      <Card title="Free space">
        <ResourceView resource={overview} title="storage figures" what="show free space against the reserve for each storage node.">
          {(o) => {
            const nodes = o.nodes.filter((n) => n.reserve);
            return nodes.length === 0 ? (
              <p className="text-muted">No storage node has reported yet.</p>
            ) : (
              <ul className="space-y-3">
                {nodes.map((n) => (
                  <li key={n.node_id} className="space-y-1">
                    <p className="font-medium">{n.node_id}</p>
                    {n.reserve && (
                      <>
                        <ReserveBar free={n.reserve.free_bytes} reserve={n.reserve.reserve_bytes} />
                        <p className="text-xs text-muted">{formatBytes(n.reserve.free_bytes)} free, reserve {formatBytes(n.reserve.reserve_bytes)}</p>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            );
          }}
        </ResourceView>
      </Card>
      <Unavailable title="retention settings" what="let an admin set how long recordings are kept and the free-space reserve." />
    </div>
  );
}

function Notifications() {
  const notify = useResource(getMyNotifications);
  return (
    <ResourceView resource={notify} title="notification settings" what="show and change where your event notifications go.">
      {(n) => (
        <div className="space-y-3">
          <Card title="Phone push (ntfy)">
            <p>{n.ntfy.enabled ? 'On' : 'Off'}{n.ntfy.server ? `, server ${n.ntfy.server}` : ''}. Topic {n.ntfy.topic_set ? 'set' : 'not set'}.</p>
            <p className="text-muted">Last delivery: {formatDateTime(n.ntfy.status.last_delivery_utc)}</p>
          </Card>
          <Card title="Browser">
            <p>Toast {n.browser.toast ? 'on' : 'off'}, system notification {n.browser.system_notification ? 'on' : 'off'}.</p>
          </Card>
          <Card title="Filters">
            <p>Cameras: {n.camera_ids.length ? n.camera_ids.join(', ') : 'all you may see'}.</p>
            <p>Labels: {n.labels.length ? n.labels.join(', ') : 'all'}.</p>
          </Card>
          <p className="text-xs text-muted">This page is read-only for now.</p>
        </div>
      )}
    </ResourceView>
  );
}

const SIDEBAR_CHOICES: { mode: SidebarMode; label: string; hint: string }[] = [
  { mode: 'expanded', label: 'Full', hint: 'Icons and names (names from 1024 px wide, icons only on narrower screens).' },
  { mode: 'rail', label: 'Icons only', hint: 'A narrow rail at every width from 768 px. On a phone the bar stays.' },
  { mode: 'hidden', label: 'Hidden', hint: 'No menu. The button at the top left brings it back.' },
];

function SidebarSetting() {
  const { state } = useAuth();
  const sidebar = useSidebar(state.status === 'ready' ? state.me.id : null);
  return (
    <Card title="Side menu">
      <fieldset className="space-y-2">
        <legend className="sr-only">Side menu</legend>
        {SIDEBAR_CHOICES.map((c) => (
          <label key={c.mode} className="flex items-start gap-2">
            <input type="radio" name="sidebar" checked={sidebar.pref.mode === c.mode} onChange={() => sidebar.setMode(c.mode)} />
            <span>
              {c.label}
              <span className="block text-xs text-muted">{c.hint}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <p className="mt-2 text-xs text-muted">
        Saved in this browser for your account. The hub's per-user settings have no field for it yet. The button in the top bar
        collapses and restores the menu too.
      </p>
    </Card>
  );
}

function AppearanceSettings() {
  const [theme, setLocal] = useState<Theme>(currentTheme());
  const instance = useResource(getAppearance);
  const pick = (t: Theme) => {
    setTheme(t);
    setLocal(t);
  };
  return (
    <div className="space-y-3">
      <Card title="Theme on this device">
        <fieldset className="flex gap-4">
          <legend className="sr-only">Theme</legend>
          {(['light', 'dark'] as const).map((t) => (
            <label key={t} className="flex items-center gap-2">
              <input type="radio" name="theme" checked={theme === t} onChange={() => pick(t)} />
              {t === 'light' ? 'Light' : 'Dark'}
            </label>
          ))}
        </fieldset>
        <p className="mt-2 text-xs text-muted">Saved in this browser only.</p>
      </Card>
      <SidebarSetting />
      <Card title="Instance default">
        <ResourceView resource={instance} title="instance appearance" what="show the default theme the admin chose and whether it is locked.">
          {(a) => (
            <p>
              Default theme {a.default_theme}, scale {a.default_scale}%. {a.locked ? 'Locked by the admin.' : 'You may choose your own.'}
            </p>
          )}
        </ResourceView>
      </Card>
      <AnimationSettings />
    </div>
  );
}

function Nodes() {
  const nodes = useResource(listNodes);
  return (
    <ResourceView resource={nodes} title="the node list" what="list the storage and vision nodes with their state and version.">
      {({ nodes: list }) =>
        list.length === 0 ? (
          <p className="text-muted">No node is enrolled.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-line bg-panel">
            <table className="w-full text-left">
              <caption className="sr-only">Nodes</caption>
              <thead className="text-xs uppercase text-muted">
                <tr><th className="p-2">Node</th><th className="p-2">Role</th><th className="p-2">State</th><th className="p-2">Version</th><th className="p-2">Last contact</th></tr>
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
