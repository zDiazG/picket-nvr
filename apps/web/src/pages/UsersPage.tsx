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
import { Card, PageTitle, ResourceView } from '../components/ResourceView.tsx';
import { formatDateTime } from '../lib/format.ts';
import { useResource } from '../lib/resource.ts';
import { Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/** Roles the hub gives to new accounts. operator is in the contract but the hub refuses it. */
const ROLES: readonly Role[] = ['viewer', 'admin'];
/** Grant actions the hub supports today; the others answer 422 unsupported_action. */
const ACTIONS: readonly { id: GrantAction; label: string }[] = [
  { id: 'view_live', label: 'Live' },
  { id: 'view_archive', label: 'Recordings' },
];
const STATUSES: readonly UserStatus[] = ['active', 'pending', 'disabled'];

const loadPending = (signal: AbortSignal) => listUsers('pending', signal);

export function UsersPage() {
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
      <PageTitle
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setCreating((c) => !c)} aria-expanded={creating}>
            Create user
          </button>
        }
      >
        Users
      </PageTitle>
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
        <label className="space-y-1">
          <span className="block text-xs text-muted">Status</span>
          <select className="field" value={status} onChange={(e) => setStatus(e.target.value as UserStatus | '')}>
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="block text-xs text-muted">Role</span>
          <select className="field" value={role} onChange={(e) => setRole(e.target.value as Role | '')}>
            <option value="">All</option>
            {ROLES.map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        </label>
        {pendingCount > 0 && (
          <button type="button" className="btn" onClick={() => setStatus('pending')}>
            Waiting for approval <span className="badge" aria-label={`${pendingCount} waiting`}>{pendingCount}</span>
          </button>
        )}
      </div>
      <ResourceView resource={users} title="the user list" what="list accounts with their roles and last sign-in.">
        {(list) => {
          const shown = role ? list.filter((u) => u.roles.includes(role)) : list;
          const current = list.find((u) => u.id === selected);
          return (
            <div className="space-y-3">
              {shown.length === 0 ? (
                <p className="text-muted">No account matches.</p>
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

function statusText(u: User): string {
  const parts: string[] = [u.status === 'pending' ? 'waiting for approval' : u.status];
  if (u.totp_enabled) parts.push('one-time code');
  if (u.must_change_password) parts.push('must change password');
  return parts.join(', ');
}

function UserTable({ users, selected, onSelect }: { users: User[]; selected: string | null; onSelect: (id: string) => void }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line bg-panel">
      <table className="w-full text-left">
        <caption className="sr-only">Users</caption>
        <thead className="text-xs uppercase text-muted">
          <tr>
            <th className="p-2">User</th>
            <th className="p-2">E-mail</th>
            <th className="p-2">Roles</th>
            <th className="p-2">Status</th>
            <th className="p-2">Last sign-in</th>
            <th className="p-2"><span className="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          {users.map((u) => (
            <tr key={u.id} className={`border-t border-line ${u.id === selected ? 'bg-panel2' : ''}`}>
              <td className="p-2">
                <span className="font-medium">{u.display_name ?? u.user_name}</span>
                {u.display_name && <span className="ml-2 text-muted">{u.user_name}</span>}
              </td>
              <td className="p-2">{u.email ?? '-'}</td>
              <td className="p-2">{u.roles.join(', ')}</td>
              <td className="p-2">{statusText(u)}</td>
              <td className="p-2">{formatDateTime(u.last_sign_in_utc)}</td>
              <td className="p-2 text-right">
                <button
                  type="button"
                  className="btn"
                  aria-expanded={u.id === selected}
                  aria-label={`${u.status === 'pending' ? 'Review' : 'Manage'} ${u.user_name}`}
                  onClick={() => onSelect(u.id)}
                >
                  {u.status === 'pending' ? 'Review' : 'Manage'}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RoleSelect({ value, onChange, label = 'Role' }: { value: Role; onChange: (r: Role) => void; label?: string }) {
  return (
    <label className="space-y-1">
      <span className="block text-muted">{label}</span>
      <select className="field" value={value} onChange={(e) => onChange(e.target.value as Role)}>
        {ROLES.map((r) => (
          <option key={r} value={r}>{r}</option>
        ))}
      </select>
    </label>
  );
}

function CreateUser({ onDone }: { onDone: () => void }) {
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
    <Card title="New user">
      <form onSubmit={submit} aria-label="Create user" className="grid gap-3 sm:grid-cols-2">
        <Field label="User name" name="user_name" value={userName} onChange={setUserName} autoComplete="off" pattern={NEW_USER_NAME_PATTERN} />
        <Field label="E-mail" name="email" type="email" value={email} onChange={setEmail} autoComplete="off" />
        <Field label="Display name" name="display_name" value={displayName} onChange={setDisplayName} autoComplete="off" required={false} maxLength={100} />
        <RoleSelect value={role} onChange={setRole} />
        <Field label="Temporary password" name="initial_password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint="The user must choose a new password at first sign-in." />
        <div className="flex items-end gap-2 sm:col-span-2">
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? 'Please wait' : 'Create'}</button>
          {error && <p role="alert" className="text-danger">{error}</p>}
        </div>
      </form>
      <p className="mt-2 text-xs text-muted">A viewer sees no camera until you give grants under Manage.</p>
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
  if (cameras.length === 0) return <p className="text-muted">No camera is set up yet.</p>;
  function toggle(cameraId: string, action: GrantAction, on: boolean) {
    const cur = value[cameraId] ?? [];
    onChange({ ...value, [cameraId]: on ? [...cur, action] : cur.filter((a) => a !== action) });
  }
  return (
    <table className="text-left">
      <caption className="sr-only">Camera access</caption>
      <thead className="text-xs uppercase text-muted">
        <tr>
          <th className="py-1 pr-4">Camera</th>
          {ACTIONS.map((a) => <th key={a.id} className="py-1 pr-4">{a.label}</th>)}
        </tr>
      </thead>
      <tbody>
        {cameras.map((c) => (
          <tr key={c.id}>
            <td className="py-1 pr-4">{c.name}</td>
            {ACTIONS.map((a) => (
              <td key={a.id} className="py-1 pr-4">
                <input
                  type="checkbox"
                  aria-label={`${a.label} for ${c.name}`}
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
  const { busy, error, run } = useSubmit();
  const [role, setRole] = useState<Role>('viewer');
  const [grants, setGrantMap] = useState<GrantMap>({});
  const [rejecting, setRejecting] = useState(false);

  return (
    <Card title={`Review ${user.user_name}`}>
      <div className="space-y-3">
        <p>
          {user.display_name ? `${user.display_name}, ` : ''}
          {user.email ?? 'no e-mail'}. Asked {formatDateTime(user.created_utc)}. The e-mail address is not verified.
        </p>
        <RoleSelect value={role} onChange={setRole} />
        {role === 'admin' ? (
          <p className="text-muted">An admin sees every camera.</p>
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
            Approve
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
              Confirm reject
            </button>
          ) : (
            <button type="button" className="btn" onClick={() => setRejecting(true)}>Reject</button>
          )}
        </div>
        {rejecting && <p className="text-xs text-muted">Rejecting deletes the request. The name can be asked for again.</p>}
      </div>
    </Card>
  );
}

function ManagePanel({ user, cameras, onChanged, onGone }: PanelProps) {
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
    <Card title={`Manage ${user.user_name}`}>
      <div className="space-y-4">
        <p className="text-muted">
          {user.email ?? 'No e-mail'}{user.email && !user.email_verified ? ' (not verified)' : ''}. Created {formatDateTime(user.created_utc)}.
          {self ? ' This is your account.' : ''}
        </p>

        <div className="flex flex-wrap items-end gap-2">
          <RoleSelect value={role} onChange={setRole} />
          <button type="button" className="btn" disabled={busy || user.roles.includes(role) && user.roles.length === 1} onClick={() => act('Role changed.', () => patchUser(user.id, { roles: [role] }))}>
            Change role
          </button>
          {user.status === 'active' ? (
            <button type="button" className="btn" disabled={busy} onClick={() => act('Account disabled. Its sessions have ended.', () => patchUser(user.id, { status: 'disabled' }))}>
              Disable
            </button>
          ) : (
            <button type="button" className="btn" disabled={busy} onClick={() => act('Account enabled.', () => patchUser(user.id, { status: 'active' }))}>
              Enable
            </button>
          )}
          <button type="button" className="btn" disabled={busy} onClick={() => act('All sessions of this account have ended.', () => endSessions(user.id))}>
            End sessions
          </button>
        </div>

        <form
          className="flex flex-wrap items-end gap-2"
          aria-label="Reset password"
          onSubmit={(e) => {
            e.preventDefault();
            act('Password reset. The user must choose a new one at next sign-in.', async () => {
              await resetPassword(user.id, password);
              setPassword('');
            });
          }}
        >
          <Field label="New temporary password" name="new_password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} />
          <button type="submit" className="btn" disabled={busy}>Reset password</button>
        </form>

        {!isAdmin && (
          <div className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">Camera access</h3>
            {grants === null ? (
              <p className="text-muted">Loading</p>
            ) : (
              <>
                <GrantEditor cameras={cameras} value={grants} onChange={setGrantMap} />
                <button type="button" className="btn" disabled={busy} onClick={() => act('Camera access saved.', () => setGrants(user.id, { grants: toList(grants) }))}>
                  Save camera access
                </button>
              </>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
          {deleting ? (
            <>
              <button type="button" className="btn text-danger" disabled={busy} onClick={() => act('Account deleted.', () => deleteUser(user.id), onGone)}>
                Confirm delete
              </button>
              <button type="button" className="btn" onClick={() => setDeleting(false)}>Keep</button>
              <span className="text-xs text-muted">Its audit entries stay.</span>
            </>
          ) : (
            <button type="button" className="btn text-danger" onClick={() => setDeleting(true)}>Delete account</button>
          )}
        </div>

        {error && <p role="alert" className="text-danger">{error}</p>}
        {notice && !error && <p role="status" className="text-ok">{notice}</p>}
      </div>
    </Card>
  );
}
