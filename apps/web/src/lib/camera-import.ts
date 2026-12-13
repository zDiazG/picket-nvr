import { TomlError, parse } from 'smol-toml';
import { HubError, createCamera, deleteCamera, patchCamera } from '../api/client.ts';
import type { CameraApplyResult, CameraConnection, CameraCredentials, CameraCreate, CameraPatch, StorageProfile } from '../api/types.ts';
import { ADDRESS, IDENTIFIER, canonicalProfile, describeCameraError, type Profile } from './camera-admin.ts';
import { t, tp, type MessageKey } from '../i18n/index.ts';

/**
 * Reads the `[[camera]]` tables of a TOML text, either the whole configuration of a node or
 * only the camera tables, and checks them in the browser the way the hub would. The result
 * is a parsed view of the cameras, not the file a node will hold: the node writes its own
 * managed file from what the hub sends.
 */

/** Longest text the page reads, and most cameras it accepts in one go. */
export const MAX_TEXT_BYTES = 256 * 1024;
export const MAX_CAMERAS = 100;

export type ImportLogin =
  /** A user name and password given in the text. The password is read from the text only when it is sent. */
  | { kind: 'own' }
  | { kind: 'reuse'; from: string }
  | { kind: 'none' };

export interface ImportCamera {
  /** Position in the file, from 1. */
  index: number;
  id: string;
  name: string;
  address: string;
  /** Null when the text names none: a new camera then gets the hub's default (sub) and an existing one keeps its profile. */
  profile: Profile | null;
  vendor: string | null;
  storageNode: string | null;
  verify: boolean | null;
  login: ImportLogin;
  errors: string[];
  warnings: string[];
}

export interface ParsedImport {
  /** Set when the text is not valid TOML. */
  syntax: { message: string; line: number; column: number } | null;
  /** Problems with the file as a whole, such as no camera table. */
  fileErrors: string[];
  /** Top-level sections that are not read (media, listen and so on). */
  ignoredSections: string[];
  cameras: ImportCamera[];
}

const KNOWN = new Set(['id', 'name', 'onvif', 'address', 'profile', 'vendor', 'storage_node', 'verify', 'username', 'password', 'use_login_of']);
/** Fields of the node files that the hub cannot send, and the reason. */
const NOT_SENT: Record<string, MessageKey> = {
  credential: 'import.notSent.login',
  main_path: 'import.notSent.node',
  sub_path: 'import.notSent.node',
  restreamer_source: 'import.notSent.vision',
  recording: 'import.notSent.vision',
  motion: 'import.notSent.vision',
  detection: 'import.notSent.vision',
  zone: 'import.notSent.vision',
};

const isTable = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v) && !(v instanceof Date);

function text(table: Record<string, unknown>, key: string, errors: string[], opts: { required?: boolean; max?: number } = {}): string | null {
  const v = table[key];
  if (v === undefined) {
    if (opts.required) errors.push(t('import.field.required', { key }));
    return null;
  }
  if (typeof v !== 'string') {
    errors.push(t('import.field.notText', { key }));
    return null;
  }
  const s = v.trim();
  if (s === '') {
    errors.push(t('import.field.empty', { key }));
    return null;
  }
  if (opts.max && s.length > opts.max) {
    errors.push(t('import.field.tooLong', { key, max: opts.max }));
    return null;
  }
  return s;
}

function readCamera(table: Record<string, unknown>, index: number): ImportCamera {
  const errors: string[] = [];
  const warnings: string[] = [];

  const idText = text(table, 'id', errors, { required: true });
  if (idText !== null && !IDENTIFIER.test(idText)) errors.push(t('import.id.format'));
  const name = text(table, 'name', errors, { required: true, max: 100 });

  const onvif = text(table, 'onvif', errors);
  const alias = text(table, 'address', errors);
  if (onvif !== null && alias !== null && onvif !== alias) errors.push(t('import.onvif.differ'));
  const address = onvif ?? alias;
  if (address === null && table.onvif === undefined && table.address === undefined) errors.push(t('import.onvif.required'));
  if (address !== null) {
    if (address.includes('[')) errors.push(t('import.address.ipv6'));
    else if (!ADDRESS.test(address)) errors.push(t('import.address.format'));
    else {
      const port = address.includes(':') ? Number(address.split(':')[1]) : null;
      if (port !== null && (port < 1 || port > 65535)) errors.push(t('import.address.port'));
    }
  }

  let profile: Profile | null = null;
  if (table.profile !== undefined) {
    const p = typeof table.profile === 'string' ? canonicalProfile(table.profile as StorageProfile) : null;
    if (p === null) errors.push(t('import.profile.invalid'));
    else profile = p;
  }

  const vendor = text(table, 'vendor', errors, { max: 40 });
  const storageNode = text(table, 'storage_node', errors);
  if (storageNode !== null && !IDENTIFIER.test(storageNode)) errors.push(t('import.storageNode.invalid'));
  let verify: boolean | null = null;
  if (table.verify !== undefined) {
    if (typeof table.verify === 'boolean') verify = table.verify;
    else errors.push(t('import.verify.invalid'));
  }

  const username = table.username === undefined ? null : text(table, 'username', errors, { max: 128 });
  const reuse = table.use_login_of === undefined ? null : text(table, 'use_login_of', errors);
  if (reuse !== null && !IDENTIFIER.test(reuse)) errors.push(t('import.useLogin.invalid'));
  let login: ImportLogin = { kind: 'none' };
  if (table.password !== undefined) {
    if (typeof table.password !== 'string' || table.password === '') errors.push(t('import.password.empty'));
    else if (table.password.length > 256) errors.push(t('import.password.tooLong'));
    else if (username === null) errors.push(t('import.password.needsUser'));
    else warnings.push(t('import.warn.passwordInText'));
  }
  if (username !== null && typeof table.password !== 'string') errors.push(t('import.username.needsPassword'));
  if (reuse !== null && (username !== null || table.password !== undefined)) errors.push(t('import.login.both'));
  if (reuse !== null) login = { kind: 'reuse', from: reuse };
  else if (username !== null && typeof table.password === 'string' && table.password !== '') login = { kind: 'own' };

  for (const key of Object.keys(table)) {
    if (KNOWN.has(key)) continue;
    const reason = Object.hasOwn(NOT_SENT, key) ? NOT_SENT[key] : undefined;
    if (reason !== undefined) warnings.push(t('import.warn.ignored', { key, reason: t(reason) }));
    else warnings.push(t('import.warn.unknownField', { key }));
  }

  return {
    index,
    id: idText ?? '',
    name: name ?? '',
    address: address ?? '',
    profile,
    vendor,
    storageNode,
    verify,
    login,
    errors,
    warnings,
  };
}

export function parseImport(source: string): ParsedImport {
  const empty: ParsedImport = { syntax: null, fileErrors: [], ignoredSections: [], cameras: [] };
  if (source.trim() === '') return empty;
  if (new TextEncoder().encode(source).length > MAX_TEXT_BYTES) {
    return { ...empty, fileErrors: [t('import.file.tooLong', { size: MAX_TEXT_BYTES / 1024 })] };
  }
  let doc: Record<string, unknown>;
  try {
    doc = parse(source);
  } catch (e) {
    if (e instanceof TomlError) return { ...empty, syntax: { message: e.message.split('\n')[0] ?? e.message, line: e.line, column: e.column } };
    throw e;
  }

  const ignoredSections = Object.keys(doc).filter((k) => k !== 'camera');
  const raw = doc.camera;
  if (raw === undefined) return { ...empty, ignoredSections, fileErrors: [t('import.file.noTable')] };
  if (isTable(raw)) return { ...empty, ignoredSections, fileErrors: [t('import.file.singleBracket')] };
  if (!Array.isArray(raw) || !raw.every(isTable)) return { ...empty, ignoredSections, fileErrors: [t('import.file.notList')] };
  if (raw.length > MAX_CAMERAS) return { ...empty, ignoredSections, fileErrors: [tp('import.file.tooMany', raw.length, { max: MAX_CAMERAS })] };
  if (raw.length === 0) return { ...empty, ignoredSections, fileErrors: [t('import.file.empty')] };

  const cameras = raw.map((t, i) => readCamera(t, i + 1));
  const seen = new Map<string, number>();
  for (const c of cameras) {
    if (c.id === '') continue;
    const first = seen.get(c.id);
    if (first !== undefined) c.errors.push(t('import.plan.duplicateId', { id: c.id, index: first }));
    else seen.set(c.id, c.index);
  }
  return { syntax: null, fileErrors: [], ignoredSections, cameras };
}

// --- plan -----------------------------------------------------------------

export type ImportMode = 'merge' | 'replace';

export interface ExistingCamera {
  id: string;
  name: string;
  profile: Profile | null;
}

export type PlanAction = 'create' | 'update' | 'unchanged' | 'remove' | 'invalid';

export interface PlanItem {
  id: string;
  name: string;
  action: PlanAction;
  /** What an update changes, in words. */
  changes: string[];
  camera: ImportCamera | null;
  patch: CameraPatch | null;
  errors: string[];
  warnings: string[];
}

export interface PlanOptions {
  mode: ImportMode;
  /** Send each file camera's address when it already exists. The hub does not return addresses, so a difference cannot be seen. */
  updateAddresses: boolean;
  /** The storage node used by cameras that name none. */
  defaultNode: string;
  /** A login entered on the page for cameras that bring none. */
  sharedLogin: 'entered' | { reuse: string } | null;
}

/** Decides, camera by camera, what applying the text would do to the hub. */
export function buildPlan(cameras: readonly ImportCamera[], existing: readonly ExistingCamera[], o: PlanOptions): PlanItem[] {
  const known = new Map(existing.map((c) => [c.id, c]));
  const items: PlanItem[] = [];
  for (const c of cameras) {
    const errors = [...c.errors];
    const warnings = [...c.warnings];
    const here = known.get(c.id);
    let action: PlanAction = 'invalid';
    let patch: CameraPatch | null = null;
    const changes: string[] = [];

    if (errors.length === 0 && here) {
      patch = {};
      if (c.name !== here.name) {
        patch.name = c.name;
        changes.push(t('import.plan.nameTo', { value: c.name }));
      }
      if (c.profile !== null && c.profile !== here.profile) {
        patch.storage_profile = c.profile;
        changes.push(t('import.plan.profileTo', { value: c.profile }));
      }
      if (c.vendor !== null) {
        patch.vendor = c.vendor;
        changes.push(t('import.plan.vendorTo', { value: c.vendor }));
      }
      if (o.updateAddresses) {
        patch.address = c.address;
        changes.push(t('import.plan.address'));
      }
      if (c.login.kind !== 'none') warnings.push(t('import.plan.loginKept'));
      action = changes.length > 0 ? 'update' : 'unchanged';
      if (action === 'unchanged') patch = null;
    } else if (errors.length === 0) {
      action = 'create';
      if (c.vendor !== null) warnings.push(t('import.plan.vendorNotSent'));
      if (!(c.storageNode ?? o.defaultNode)) errors.push(t('import.plan.noNode'));
      if (c.login.kind === 'none' && o.sharedLogin === null) errors.push(t('import.plan.noLogin'));
      if (errors.length > 0) action = 'invalid';
    }
    items.push({ id: c.id || t('import.plan.cameraNumber', { index: c.index }), name: c.name, action: errors.length > 0 ? 'invalid' : action, changes, camera: c, patch, errors, warnings });
  }
  if (o.mode === 'replace' && !items.some((item) => item.action === 'invalid')) {
    const inText = new Set(cameras.map((c) => c.id));
    for (const e of existing) {
      if (!inText.has(e.id)) items.push({ id: e.id, name: e.name, action: 'remove', changes: [], camera: null, patch: null, errors: [], warnings: [] });
    }
  }
  return items;
}

export const planHasErrors = (plan: readonly PlanItem[]) => plan.some((p) => p.errors.length > 0);
export const actionable = (plan: readonly PlanItem[]) => plan.filter((p) => p.action === 'create' || p.action === 'update' || p.action === 'remove');

// --- apply ----------------------------------------------------------------

export interface ImportOutcome {
  id: string;
  name: string;
  action: 'create' | 'update' | 'remove';
  /** login-required: the hub refused an address change without a login; nothing was written. */
  status: 'done' | 'partial' | 'failed' | 'not-attempted' | 'login-required';
  message: string;
  result: CameraApplyResult | null;
}

/** The text of a camera table is read again here, so a password lives only as long as the request that carries it. */
export interface Secrets {
  /** The login typed on the page for cameras without one. Dropped when the run ends. */
  shared: { username: string; password: string } | null;
  /** username and password per camera ID, read from the pasted text. */
  own: Map<string, { username: string; password: string }>;
}

function connectionOf(c: ImportCamera, o: PlanOptions, secrets: Secrets): CameraConnection {
  if (c.login.kind === 'reuse') return { address: c.address, use_login_of: c.login.from };
  const own = c.login.kind === 'own' ? secrets.own.get(c.id) : undefined;
  if (own) return { address: c.address, username: own.username, password: own.password };
  if (o.sharedLogin && o.sharedLogin !== 'entered') return { address: c.address, use_login_of: o.sharedLogin.reuse };
  if (secrets.shared) return { address: c.address, username: secrets.shared.username, password: secrets.shared.password };
  throw new Error('no login');
}

/** Reads the username and password of every own-login camera from the text. */
export function readSecrets(source: string, shared: Secrets['shared']): Secrets {
  const own = new Map<string, { username: string; password: string }>();
  try {
    const doc = parse(source);
    if (Array.isArray(doc.camera)) {
      for (const t of doc.camera) {
        if (isTable(t) && typeof t.id === 'string' && typeof t.username === 'string' && typeof t.password === 'string') {
          own.set(t.id.trim(), { username: t.username.trim(), password: t.password });
        }
      }
    }
  } catch {
    /* the plan was built from the same text; nothing to read */
  }
  return { shared, own };
}

/**
 * Sends the plan to the hub one camera at a time: creates, then updates, then removals.
 * A failure of one camera does not stop the others, except a refused sign-in
 * confirmation, which would fail them all. Invalid plans send nothing. Removals
 * are skipped after any failed or partial change. Removals keep the footage.
 */
export async function applyPlan(
  plan: readonly PlanItem[],
  o: PlanOptions,
  secrets: Secrets,
  onOutcome: (r: ImportOutcome) => void,
  /** Logins for updates whose address changes host, by camera ID; sent with the address in the same PATCH. */
  logins: ReadonlyMap<string, CameraCredentials> = new Map(),
): Promise<ImportOutcome[]> {
  const order = { create: 0, update: 1, remove: 2 } as const;
  const todo = actionable(plan).sort((a, b) => order[a.action as keyof typeof order] - order[b.action as keyof typeof order]);
  const out: ImportOutcome[] = [];
  let stopped = false;
  let incomplete = planHasErrors(plan);
  const invalid = incomplete;
  try {
    for (const item of todo) {
      const action = item.action as 'create' | 'update' | 'remove';
      const base = { id: item.id, name: item.name, action };
      let outcome: ImportOutcome;
      if (invalid) {
        outcome = { ...base, status: 'not-attempted', message: t('import.outcome.invalid'), result: null };
      } else if (action === 'remove' && incomplete) {
        outcome = { ...base, status: 'not-attempted', message: t('import.outcome.removalSkipped'), result: null };
      } else if (stopped) {
        outcome = { ...base, status: 'not-attempted', message: t('import.outcome.notAttempted'), result: null };
      } else {
        try {
          let result: CameraApplyResult | null = null;
          if (action === 'create' && item.camera) {
            const c = item.camera;
            const body: CameraCreate = {
              id: c.id,
              name: c.name,
              connection: connectionOf(c, o, secrets),
              storage: { node_id: c.storageNode ?? o.defaultNode, ...(c.profile ? { profile: c.profile } : {}) },
              ...(c.verify !== null ? { verify: c.verify } : {}),
            };
            // The password is in the request now; this copy is not needed again.
            secrets.own.delete(c.id);
            result = await createCamera(body);
          } else if (action === 'update' && item.patch) {
            await patchCamera(item.id, { ...item.patch, ...(logins.get(item.id) ?? {}) });
          } else if (action === 'remove') {
            result = await deleteCamera(item.id);
          }
          const done = result === null || result.status === 'complete';
          outcome = {
            ...base,
            status: done ? 'done' : result?.status === 'partial' ? 'partial' : 'failed',
            message: done ? { create: t('import.outcome.added'), update: t('import.outcome.updated'), remove: t('import.outcome.removed') }[action] : '',
            result,
          };
        } catch (e) {
          if (e instanceof HubError && e.code === 'recent_sign_in_required') stopped = true;
          if (e instanceof HubError && e.code === 'login_required') {
            outcome = { ...base, status: 'login-required', message: t('import.outcome.loginRequired'), result: null };
          } else {
            outcome = { ...base, status: 'failed', message: describeCameraError(e), result: null };
          }
        }
      }
      if (outcome.status !== 'done') incomplete = true;
      out.push(outcome);
      onOutcome(outcome);
    }
  } finally {
    // Whatever happened, no login stays behind.
    secrets.own.clear();
    secrets.shared = null;
  }
  return out;
}
