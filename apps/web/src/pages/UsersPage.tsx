import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  approveUser,
  createUser,
  deleteUser,
  endSessions,
  listCameras,
  listGrants,
  listUsers,
  patchUser,
  rejectUser,
  resetPassword,
  setGrants,
} from '../api/client.ts';
import type { Camera, Grant, GrantAction, Role, User, UserStatus } from '../api/types.ts';
import { useAuth } from '../auth.tsx';
import { Card, ResourceView } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { tp, useT, type MessageKey } from '../i18n/index.ts';
import { ROLE, USER_STATUS, labelFor, type Translate } from '../i18n/labels.ts';
import { formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/** Roles the hub gives to new accounts. operator is in the contract but the hub refuses it. */
const ROLES: readonly Role[] = ['viewer', 'admin'];
/** Grant actions the hub supports today; the others answer 422 unsupported_action. */
const ACTIONS: readonly { id: GrantAction; labelKey: MessageKey }[] = [
  { id: 'view_live', labelKey: 'nav.live' },
  { id: 'view_archive', labelKey: 'grant.view_archive' },
  { id: 'ptz', labelKey: 'grant.ptz' },
  { id: 'export', labelKey: 'grant.export' },
];
const STATUSES: readonly UserStatus[] = ['active', 'pending', 'disabled'];

const loadPending = (signal: AbortSignal) => listUsers('pending', signal);

export function UsersPage() {
  const tr = useT();
  const [status, setStatus] = useState<UserStatus | ''>('');
  const [role, setRole] = useState<Role | ''>('');
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const load = useCallback((signal: AbortSignal) => listUsers(status || undefined, signal), [status]);
  const users = useResource(load);
  const pending = useResource(loadPending);
  const cameras = useResource(listCameras);
  const pendingCount = pending.status === 'ready' ? pending.data.length : 0;

  const reload = () => {
    users.reload();
    pending.reload();
  };

  return (
    <>
      <PageHeader
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setCreating((c) => !c)} aria-expanded={creating}>
            {tr('users.createUser')}
          </button>
        }
      >
        {tr('nav.users')}
      </PageHeader>
      {creating && (
        <div className="mb-3">
          <CreateUser
            onDone={() => {
              setCreating(false);
              reload();
            }}
          />
        </div>
      )}
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <label className="stack-1">
          <span className="block text-xs text-muted">{tr('users.status')}</span>
          <select className="field" value={status} onChange={(e) => setStatus(e.target.value as UserStatus | '')}>
            <option value="">{tr('users.all')}</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>{labelFor(tr, USER_STATUS, s)}</option>
            ))}
          </select>
        </label>
        <label className="stack-1">
          <span className="block text-xs text-muted">{tr('users.role')}</span>
          <select className="field" value={role} onChange={(e) => setRole(e.target.value as Role | '')}>
            <option value="">{tr('users.all')}</option>
            {ROLES.map((r) => (
              <option key={r} value={r}>{labelFor(tr, ROLE, r)}</option>
            ))}
          </select>
        </label>
        {pendingCount > 0 && (
          <button type="button" className="btn" onClick={() => setStatus('pending')}>
            {tr('users.waiting')} <span className="badge" aria-label={tp('users.waitingCount', pendingCount)}>{pendingCount}</span>
          </button>
        )}
      </div>
      <ResourceView resource={users} title={tr('users.listTitle')} what={tr('users.listWhat')}>
        {(list) => {
          const shown = role ? list.filter((u) => u.roles.includes(role)) : list;
          const current = list.find((u) => u.id === selected);
          return (
            <div className="stack-3">
              {shown.length === 0 ? (
                <p className="text-muted">{tr('users.noMatch')}</p>
              ) : (
                <UserTable users={shown} selected={selected} onSelect={(id) => setSelected(id === selected ? null : id)} />
              )}
              {current && (
                <UserPanel
                  key={current.id}
                  user={current}
                  cameras={cameras.status === 'ready' ? cameras.data : []}
                  onChanged={reload}
                  onGone={() => {
                    setSelected(null);
                    reload();
                  }}
                />
              )}
            </div>
          );
        }}
      </ResourceView>
    </>
  );
}

function statusText(u: User, tr: Translate): string {
  const parts: string[] = [u.status === 'pending' ? tr('users.status.waiting') : labelFor(tr, USER_STATUS, u.status)];
  if (u.totp_enabled) parts.push(tr('users.status.totp'));
  if (u.must_change_password) parts.push(tr('users.status.mustChange'));
  return parts.join(', ');
}

function UserTable({ users, selected, onSelect }: { users: User[]; selected: string | null; onSelect: (id: string) => void }) {
  const tr = useT();
  return (
    <div className="relative overflow-x-auto rounded-card border border-line bg-panel">
      <table className="w-full text-left table-stack">
        <caption className="sr-only">{tr('nav.users')}</caption>
        <thead className="text-xs uppercase text-muted">
          <tr>
            <th className="p-2">{tr('users.col.user')}</th>
            <th className="p-2">{tr('field.email')}</th>
            <th className="p-2">{tr('settings.roles')}</th>
            <th className="p-2">{tr('users.col.status')}</th>
            <th className="p-2">{tr('users.col.lastSignIn')}</th>
            <th className="p-2"><span className="sr-only">{tr('users.col.actions')}</span></th>
          </tr>
        </thead>
        <tbody>
          {users.map((u) => (
            <tr key={u.id} className={`border-t border-line ${u.id === selected ? 'bg-panel2' : ''}`}>
              <td data-label={tr('users.col.user')} className="p-2">
                <span className="font-medium">{u.display_name ?? u.user_name}</span>
                {u.display_name && <span className="ml-2 text-muted">{u.user_name}</span>}
              </td>
              <td data-label={tr('field.email')} className="p-2">{u.email ?? '-'}</td>
              <td data-label={tr('settings.roles')} className="p-2">{u.roles.map((r) => labelFor(tr, ROLE, r)).join(', ')}</td>
              <td data-label={tr('users.col.status')} className="p-2">{statusText(u, tr)}</td>
              <td data-label={tr('users.col.lastSignIn')} className="p-2">{formatDateTime(u.last_sign_in_utc)}</td>
              <td className="p-2 text-right">
                <button
                  type="button"
                  className="btn"
                  aria-expanded={u.id === selected}
                  aria-label={u.status === 'pending' ? tr('users.reviewAria', { name: u.user_name }) : tr('users.manageAria', { name: u.user_name })}
                  onClick={() => onSelect(u.id)}
                >
                  {u.status === 'pending' ? tr('users.review') : tr('users.manage')}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RoleSelect({ value, onChange, label }: { value: Role; onChange: (r: Role) => void; label?: string }) {
  const tr = useT();
  return (
    <label className="stack-1">
      <span className="block text-muted">{label ?? tr('users.role')}</span>
      <select className="field" value={value} onChange={(e) => onChange(e.target.value as Role)}>
        {ROLES.map((r) => (
          <option key={r} value={r}>{labelFor(tr, ROLE, r)}</option>
        ))}
      </select>
    </label>
  );
}

function CreateUser({ onDone }: { onDone: () => void }) {
  const tr = useT();
  const { busy, error, run } = useSubmit();
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState<Role>('viewer');
  const [password, setPassword] = useState('');

  function submit(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await createUser({
        user_name: userName.trim(),
        email: email.trim(),
        roles: [role],
        initial_password: password,
        ...(displayName.trim() ? { display_name: displayName.trim() } : {}),
      });
      onDone();
    });
  }

  return (
    <Card title={tr('users.newUser')}>
      <form onSubmit={submit} aria-label={tr('users.createUser')} className="grid gap-3 sm:grid-cols-2">
        <Field label={tr('field.userName')} name="user_name" value={userName} onChange={setUserName} autoComplete="off" pattern={NEW_USER_NAME_PATTERN} />
        <Field label={tr('field.email')} name="email" type="email" value={email} onChange={setEmail} autoComplete="off" />
        <Field label={tr('field.displayName')} name="display_name" value={displayName} onChange={setDisplayName} autoComplete="off" required={false} maxLength={100} />
        <RoleSelect value={role} onChange={setRole} />
        <Field label={tr('users.tempPassword')} name="initial_password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={tr('users.tempHint')} />
        <div className="flex items-end gap-2 sm:col-span-2">
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? tr('common.pleaseWait') : tr('users.create')}</button>
          {error && <p role="alert" className="text-danger">{error}</p>}
        </div>
      </form>
      <p className="mt-2 text-xs text-muted">{tr('users.viewerNote')}</p>
    </Card>
  );
}

type GrantMap = Record<string, GrantAction[]>;

const toMap = (grants: Grant[]): GrantMap => Object.fromEntries(grants.map((g) => [g.camera_id, [...g.actions]]));
const toList = (m: GrantMap): Grant[] =>
  Object.entries(m)
    .filter(([, a]) => a.length > 0)
    .map(([camera_id, actions]) => ({ camera_id, actions }));

function GrantEditor({ cameras, value, onChange }: { cameras: Camera[]; value: GrantMap; onChange: (m: GrantMap) => void }) {
  const tr = useT();
  if (cameras.length === 0) return <p className="text-muted">{tr('users.noCameras')}</p>;
  function toggle(cameraId: string, action: GrantAction, on: boolean) {
    const cur = value[cameraId] ?? [];
    onChange({ ...value, [cameraId]: on ? [...cur, action] : cur.filter((a) => a !== action) });
  }
  return (
    <table className="text-left table-stack">
      <caption className="sr-only">{tr('users.cameraAccess')}</caption>
      <thead className="text-xs uppercase text-muted">
        <tr>
          <th className="py-1 pr-4">{tr('users.col.camera')}</th>
          {ACTIONS.map((a) => <th key={a.id} className="py-1 pr-4">{tr(a.labelKey)}</th>)}
        </tr>
      </thead>
      <tbody>
        {cameras.map((c) => (
          <tr key={c.id}>
            <td data-label={tr('users.col.camera')} className="py-1 pr-4">{c.name}</td>
            {ACTIONS.map((a) => (
              <td key={a.id} data-label={tr(a.labelKey)} className="py-1 pr-4">
                <input
                  type="checkbox"
                  aria-label={tr('users.checkAria', { action: tr(a.labelKey), camera: c.name })}
                  checked={(value[c.id] ?? []).includes(a.id)}
                  onChange={(e) => toggle(c.id, a.id, e.target.checked)}
                />
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface PanelProps {
  user: User;
  cameras: Camera[];
  onChanged: () => void;
  onGone: () => void;
}

function UserPanel(props: PanelProps) {
  return props.user.status === 'pending' ? <ApprovalPanel {...props} /> : <ManagePanel {...props} />;
}

function ApprovalPanel({ user, cameras, onGone }: PanelProps) {
  const tr = useT();
  const { busy, error, run } = useSubmit();
  const [role, setRole] = useState<Role>('viewer');
  const [grants, setGrantMap] = useState<GrantMap>({});
  const [rejecting, setRejecting] = useState(false);

  return (
    <Card title={tr('users.reviewTitle', { name: user.user_name })}>
      <div className="stack-3">
        <p>
          {user.display_name ? `${user.display_name}, ` : ''}
          {user.email ?? tr('users.noEmail')}. {tr('users.asked', { when: formatDateTime(user.created_utc) })}
        </p>
        <RoleSelect value={role} onChange={setRole} />
        {role === 'admin' ? (
          <p className="text-muted">{tr('users.adminSeesAll')}</p>
        ) : (
          <GrantEditor cameras={cameras} value={grants} onChange={setGrantMap} />
        )}
        {error && <p role="alert" className="text-danger">{error}</p>}
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => void run(async () => {
              await approveUser(user.id, { roles: [role], grants: role === 'admin' ? [] : toList(grants) });
              onGone();
            })}
          >
            {tr('users.approve')}
          </button>
          {rejecting ? (
            <button
              type="button"
              className="btn text-danger"
              disabled={busy}
              onClick={() => void run(async () => {
                await rejectUser(user.id);
                onGone();
              })}
            >
              {tr('users.confirmReject')}
            </button>
          ) : (
            <button type="button" className="btn" onClick={() => setRejecting(true)}>{tr('users.reject')}</button>
          )}
        </div>
        {rejecting && <p className="text-xs text-muted">{tr('users.rejectNote')}</p>}
      </div>
    </Card>
  );
}

function ManagePanel({ user, cameras, onChanged, onGone }: PanelProps) {
  const tr = useT();
  const { state } = useAuth();
  const self = state.status === 'ready' && state.me.id === user.id;
  const { busy, error, run } = useSubmit();
  const [notice, setNotice] = useState<string | null>(null);
  const [role, setRole] = useState<Role>(user.roles.includes('admin') ? 'admin' : (user.roles[0] ?? 'viewer'));
  const [password, setPassword] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [grants, setGrantMap] = useState<GrantMap | null>(null);
  const isAdmin = user.roles.includes('admin');

  useEffect(() => {
    if (isAdmin) return;
    const ctl = new AbortController();
    listGrants(user.id, ctl.signal)
      .then((page) => setGrantMap(toMap(page.grants)))
      .catch(() => !ctl.signal.aborted && setGrantMap({}));
    return () => ctl.abort();
  }, [user.id, isAdmin]);

  const act = (msg: string, fn: () => Promise<unknown>, after: () => void = onChanged) => {
    setNotice(null);
    void run(async () => {
      await fn();
      setNotice(msg);
      after();
    });
  };

  return (
    <Card title={tr('users.manageTitle', { name: user.user_name })}>
      <div className="stack-4">
        <p className="text-muted">
          {user.email ?? tr('users.noEmailCap')}{user.email && !user.email_verified ? tr('users.notVerified') : ''}. {tr('users.created', { when: formatDateTime(user.created_utc) })}
          {self ? tr('users.self') : ''}
        </p>

        <div className="flex flex-wrap items-end gap-2">
          <RoleSelect value={role} onChange={setRole} />
          <button type="button" className="btn" disabled={busy || user.roles.includes(role) && user.roles.length === 1} onClick={() => act(tr('users.noticeRole'), () => patchUser(user.id, { roles: [role] }))}>
            {tr('users.changeRole')}
          </button>
          {user.status === 'active' ? (
            <button type="button" className="btn" disabled={busy} onClick={() => act(tr('users.noticeDisabled'), () => patchUser(user.id, { status: 'disabled' }))}>
              {tr('users.disable')}
            </button>
          ) : (
            <button type="button" className="btn" disabled={busy} onClick={() => act(tr('users.noticeEnabled'), () => patchUser(user.id, { status: 'active' }))}>
              {tr('users.enable')}
            </button>
          )}
          <button type="button" className="btn" disabled={busy} onClick={() => act(tr('users.noticeSessions'), () => endSessions(user.id))}>
            {tr('users.endSessions')}
          </button>
        </div>

        <form
          className="flex flex-wrap items-end gap-2"
          aria-label={tr('users.resetPassword')}
          onSubmit={(e) => {
            e.preventDefault();
            act(tr('users.noticeReset'), async () => {
              await resetPassword(user.id, password);
              setPassword('');
            });
          }}
        >
          <Field label={tr('users.newTempPassword')} name="new_password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} />
          <button type="submit" className="btn" disabled={busy}>{tr('users.resetPassword')}</button>
        </form>

        {!isAdmin && (
          <div className="stack-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr('users.cameraAccess')}</h3>
            {grants === null ? (
              <p className="text-muted">{tr('common.loading')}</p>
            ) : (
              <>
                <GrantEditor cameras={cameras} value={grants} onChange={setGrantMap} />
                <button type="button" className="btn" disabled={busy} onClick={() => act(tr('users.noticeAccess'), () => setGrants(user.id, { grants: toList(grants) }))}>
                  {tr('users.saveAccess')}
                </button>
              </>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
          {deleting ? (
            <>
              <button type="button" className="btn text-danger" disabled={busy} onClick={() => act(tr('users.noticeDeleted'), () => deleteUser(user.id), onGone)}>
                {tr('users.confirmDelete')}
              </button>
              <button type="button" className="btn" onClick={() => setDeleting(false)}>{tr('users.keep')}</button>
              <span className="text-xs text-muted">{tr('users.auditStays')}</span>
            </>
          ) : (
            <button type="button" className="btn text-danger" onClick={() => setDeleting(true)}>{tr('users.deleteAccount')}</button>
          )}
        </div>

        {error && <p role="alert" className="text-danger">{error}</p>}
        {notice && !error && <p role="status" className="text-ok">{notice}</p>}
      </div>
    </Card>
  );
}
