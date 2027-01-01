// In-memory accounts for the mock hub: setup token, sign-up, approval, roles, grants
// and the last-admin guard, with the hub's error codes. Nothing here is a real credential.
import { randomBytes, randomUUID } from 'node:crypto';

export type Role = 'admin' | 'operator' | 'viewer';
export type Status = 'active' | 'pending' | 'disabled';
export interface Grant {
  camera_id: string;
  actions: string[];
}
export interface MockUser {
  id: string;
  user_name: string;
  display_name: string | null;
  email: string | null;
  roles: Role[];
  status: Status;
  totp_enabled: boolean;
  must_change_password: boolean;
  created_utc: string;
  updated_utc: string;
  last_sign_in_utc: string | null;
  password: string;
  grants: Grant[];
}
export interface MockSession {
  csrf: string;
  userId: string;
  state: 'active' | 'password_change_required';
  recentUntil: number;
}

export const NAME = /^[a-z0-9][a-z0-9._-]{2,31}$/;
export const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const COMMON = new Set(['password1234', '123456789012', 'qwertyuiop12']);
const SUPPORTED_ACTIONS = new Set(['view_live', 'view_archive', 'ptz', 'export']);
const RECENT_MS = 5 * 60_000;

export const iso = (ms: number) => new Date(Math.floor(ms / 1000) * 1000).toISOString().replace('.000Z', 'Z');
const ago = (min: number) => iso(Date.now() - min * 60_000);

/** A failed request: status, code and message, as the hub's Error body. */
export class Refusal extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

export function publicUser(u: MockUser) {
  return {
    id: u.id,
    user_name: u.user_name,
    display_name: u.display_name,
    email: u.email,
    email_verified: false,
    roles: u.roles,
    status: u.status,
    enabled: u.status === 'active',
    totp_enabled: u.totp_enabled,
    must_change_password: u.must_change_password,
    created_utc: u.created_utc,
    updated_utc: u.updated_utc,
    last_sign_in_utc: u.last_sign_in_utc,
  };
}

export class Accounts {
  users: MockUser[] = [];
  sessions = new Map<string, MockSession>();
  registration: 'approval' | 'disabled' = 'approval';
  readonly setupToken = randomBytes(16).toString('hex');

  /** Sample accounts. `staleReauth` makes every admin change ask for the password first. */
  constructor(demo: { user: string; password: string; role: Role } | null, readonly staleReauth = false) {
    if (!demo) return;
    const mk = (name: string, extra: Partial<MockUser>): MockUser => ({
      id: randomUUID(),
      user_name: name,
      display_name: null,
      email: `${name}@example.invalid`,
      roles: ['viewer'],
      status: 'active',
      totp_enabled: false,
      must_change_password: false,
      created_utc: ago(60 * 24 * 10),
      updated_utc: ago(60 * 24 * 10),
      last_sign_in_utc: null,
      password: 'sample-password-123',
      grants: [],
      ...extra,
    });
    this.users.push(
      mk(demo.user, { id: '00000000-0000-4000-8000-000000000001', roles: [demo.role], password: demo.password, last_sign_in_utc: ago(3) }),
      mk('night-shift', { display_name: 'Night shift', grants: [{ camera_id: 'cam01', actions: ['view_live', 'view_archive'] }], last_sign_in_utc: ago(60 * 9) }),
      mk('guest', { status: 'disabled', must_change_password: true }),
      mk('new-neighbour', { display_name: 'New neighbour', status: 'pending', created_utc: ago(40), updated_utc: ago(40) }),
    );
  }

  get setupRequired() {
    return this.users.length === 0;
  }

  byId(id: string): MockUser {
    const u = this.users.find((x) => x.id === id);
    if (!u) throw new Refusal(404, 'not_found', 'No such user.');
    return u;
  }

  private checkNew(b: Record<string, unknown>, passwordField: string) {
    const name = b.user_name;
    const email = b.email;
    const password = b[passwordField];
    if (typeof name !== 'string' || !NAME.test(name)) throw new Refusal(400, 'bad_request', 'The user name must be 3 to 32 lowercase characters.');
    if (typeof email !== 'string' || !EMAIL.test(email)) throw new Refusal(400, 'bad_request', 'The e-mail address is not valid.');
    if (typeof password !== 'string' || password.length < 12 || password.length > 256) {
      throw new Refusal(400, 'bad_request', 'The password must be 12 to 256 characters.');
    }
    if (COMMON.has(password.toLowerCase())) throw new Refusal(400, 'password_too_common', 'This password is too common.');
    const display = typeof b.display_name === 'string' && b.display_name.trim() ? b.display_name.trim() : null;
    return { name, email, password, display };
  }

  private taken(name: string, email: string): 'user_name_taken' | 'email_taken' | null {
    if (this.users.some((u) => u.user_name === name.toLowerCase())) return 'user_name_taken';
    if (this.users.some((u) => u.email?.toLowerCase() === email.toLowerCase())) return 'email_taken';
    return null;
  }

  private add(fields: { name: string; email: string; password: string; display: string | null }, extra: Partial<MockUser>): MockUser {
    const now = iso(Date.now());
    const u: MockUser = {
      id: randomUUID(),
      user_name: fields.name,
      display_name: fields.display,
      email: fields.email,
      roles: ['viewer'],
      status: 'active',
      totp_enabled: false,
      must_change_password: false,
      created_utc: now,
      updated_utc: now,
      last_sign_in_utc: null,
      password: fields.password,
      grants: [],
      ...extra,
    };
    this.users.push(u);
    return u;
  }

  newSession(u: MockUser): { token: string; session: MockSession } {
    const token = randomBytes(24).toString('hex');
    const session: MockSession = {
      csrf: randomBytes(24).toString('base64url'),
      userId: u.id,
      state: u.must_change_password ? 'password_change_required' : 'active',
      recentUntil: this.staleReauth ? 0 : Date.now() + RECENT_MS,
    };
    this.sessions.set(token, session);
    u.last_sign_in_utc = iso(Date.now());
    return { token, session };
  }

  sessionInfo(s: MockSession) {
    const t = Date.now();
    return {
      state: s.state,
      csrf_token: s.csrf,
      idle_expires_utc: iso(t + 3600_000),
      absolute_expires_utc: iso(t + 12 * 3600_000),
      recent_sign_in_until_utc: iso(Math.max(s.recentUntil, t)),
    };
  }

  setupAdmin(b: Record<string, unknown>) {
    if (!this.setupRequired) throw new Refusal(409, 'setup_complete', 'Setup is already done.');
    if (b.setup_token !== this.setupToken) throw new Refusal(403, 'setup_token_invalid', 'The setup token is wrong.');
    const fields = this.checkNew(b, 'password');
    return this.newSession(this.add(fields, { roles: ['admin'] }));
  }

  signUp(b: Record<string, unknown>) {
    if (this.setupRequired || this.registration === 'disabled') {
      throw new Refusal(403, 'registration_disabled', 'Sign-up is turned off.');
    }
    const fields = this.checkNew(b, 'password');
    // The same answer whether or not the name or e-mail is free.
    if (!this.taken(fields.name, fields.email)) this.add(fields, { status: 'pending' });
  }

  signIn(b: Record<string, unknown>) {
    const u = this.users.find((x) => x.user_name === String(b.user_name ?? '').toLowerCase());
    // Pending, disabled and wrong password all get the same refusal.
    if (!u || u.status !== 'active' || u.password !== b.password) {
      throw new Refusal(401, 'invalid_credentials', 'The credentials are not accepted.');
    }
    return this.newSession(u);
  }

  changePassword(s: MockSession, b: Record<string, unknown>) {
    const u = this.byId(s.userId);
    if (b.current_password !== u.password) throw new Refusal(401, 'invalid_credentials', 'The current password is wrong.');
    const next = b.new_password;
    if (typeof next !== 'string' || next.length < 12) throw new Refusal(400, 'bad_request', 'The new password must be at least 12 characters.');
    if (COMMON.has(next.toLowerCase())) throw new Refusal(400, 'password_too_common', 'This password is too common.');
    u.password = next;
    u.must_change_password = false;
    u.updated_utc = iso(Date.now());
    s.state = 'active';
  }

  reauth(s: MockSession, b: Record<string, unknown>) {
    if (b.password !== this.byId(s.userId).password) throw new Refusal(401, 'invalid_credentials', 'The password is wrong.');
    s.recentUntil = Date.now() + RECENT_MS;
  }

  requireRecent(s: MockSession) {
    if (Date.now() > s.recentUntil) throw new Refusal(403, 'recent_sign_in_required', 'Confirm your password first.');
  }

  private activeAdmins(exceptId: string) {
    return this.users.filter((u) => u.id !== exceptId && u.status === 'active' && u.roles.includes('admin')).length;
  }

  private guardLastAdmin(u: MockUser) {
    if (u.status === 'active' && u.roles.includes('admin') && this.activeAdmins(u.id) === 0) {
      throw new Refusal(409, 'last_admin', 'The last active admin cannot be removed, demoted or disabled.');
    }
  }

  private endSessionsOf(id: string) {
    for (const [t, s] of this.sessions) if (s.userId === id) this.sessions.delete(t);
  }

  private checkRoles(roles: unknown): Role[] {
    if (!Array.isArray(roles) || roles.length !== 1 || !['admin', 'viewer', 'operator'].includes(roles[0] as string)) {
      throw new Refusal(400, 'bad_request', 'Give exactly one role.');
    }
    if (roles[0] === 'operator') throw new Refusal(422, 'unsupported_role', 'This hub gives admin or viewer only.');
    return roles as Role[];
  }

  private checkGrants(grants: unknown, cameraIds: string[]): Grant[] {
    if (!Array.isArray(grants)) throw new Refusal(400, 'bad_request', 'grants must be a list.');
    const out = grants as Grant[];
    for (const g of out) {
      if (!cameraIds.includes(g.camera_id)) throw new Refusal(422, 'unknown_camera', `No camera ${g.camera_id}.`);
      if (g.actions.some((a) => !SUPPORTED_ACTIONS.has(a))) throw new Refusal(422, 'unsupported_action', 'Only view_live, view_archive, ptz and export are supported.');
    }
    return out.map((g) => ({ camera_id: g.camera_id, actions: [...g.actions] }));
  }

  create(b: Record<string, unknown>) {
    const fields = this.checkNew(b, 'initial_password');
    const roles = this.checkRoles(b.roles);
    const taken = this.taken(fields.name, fields.email);
    if (taken) throw new Refusal(409, taken, taken === 'user_name_taken' ? 'The user name is taken.' : 'The e-mail address is taken.');
    return this.add(fields, { roles, must_change_password: true });
  }

  patch(id: string, b: Record<string, unknown>) {
    const u = this.byId(id);
    if (u.status === 'pending') throw new Refusal(409, 'user_pending', 'Approve or reject this account first.');
    if (b.roles !== undefined) {
      const roles = this.checkRoles(b.roles);
      if (!roles.includes('admin')) this.guardLastAdmin(u);
      if (roles.join() !== u.roles.join()) this.endSessionsOf(u.id);
      u.roles = roles;
    }
    if (b.status === 'disabled' || b.status === 'active') {
      if (b.status === 'disabled') {
        this.guardLastAdmin(u);
        this.endSessionsOf(u.id);
      }
      u.status = b.status;
    }
    if (typeof b.display_name === 'string' || b.display_name === null) u.display_name = b.display_name;
    u.updated_utc = iso(Date.now());
    return u;
  }

  remove(id: string) {
    const u = this.byId(id);
    this.guardLastAdmin(u);
    this.endSessionsOf(u.id);
    this.users = this.users.filter((x) => x.id !== id);
  }

  approve(id: string, b: Record<string, unknown>, cameraIds: string[]) {
    const u = this.byId(id);
    if (u.status !== 'pending') throw new Refusal(409, 'not_pending', 'This account is not waiting for approval.');
    const roles = this.checkRoles(b.roles);
    u.grants = this.checkGrants(b.grants, cameraIds);
    u.roles = roles;
    u.status = 'active';
    u.updated_utc = iso(Date.now());
    return u;
  }

  reject(id: string) {
    const u = this.byId(id);
    if (u.status !== 'pending') throw new Refusal(409, 'not_pending', 'This account is not waiting for approval.');
    this.users = this.users.filter((x) => x.id !== id);
  }

  resetPassword(id: string, b: Record<string, unknown>) {
    const u = this.byId(id);
    if (typeof b.new_password !== 'string' || b.new_password.length < 12) {
      throw new Refusal(400, 'bad_request', 'The password must be at least 12 characters.');
    }
    u.password = b.new_password;
    u.must_change_password = true;
    u.updated_utc = iso(Date.now());
    this.endSessionsOf(u.id);
  }

  endSessions(id: string) {
    this.endSessionsOf(this.byId(id).id);
  }

  setGrants(id: string, b: Record<string, unknown>, cameraIds: string[]) {
    const u = this.byId(id);
    u.grants = this.checkGrants(b.grants, cameraIds);
    return { grants: u.grants };
  }

  grantPage(userId: string | null) {
    const list = this.users.filter((u) => !userId || u.id === userId);
    return { grants: list.flatMap((u) => u.grants.map((g) => ({ user_id: u.id, ...g }))), next_cursor: null };
  }
}
