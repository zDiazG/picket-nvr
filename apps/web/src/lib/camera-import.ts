import { TomlError, parse } from 'smol-toml';
import { HubError, createCamera, deleteCamera, patchCamera } from '../api/client.ts';
import type { CameraApplyResult, CameraConnection, CameraCreate, CameraPatch, StorageProfile } from '../api/types.ts';
import { ADDRESS, IDENTIFIER, canonicalProfile, describeCameraError, type Profile } from './camera-admin.ts';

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
const NOT_SENT: Record<string, string> = {
  credential: 'names a login file on the node, which the browser cannot read; give a username and password or use_login_of',
  main_path: 'is set on the node, not through the hub',
  sub_path: 'is set on the node, not through the hub',
  restreamer_source: 'belongs to the vision node configuration',
  recording: 'belongs to the vision node configuration',
  motion: 'belongs to the vision node configuration',
  detection: 'belongs to the vision node configuration',
  zone: 'belongs to the vision node configuration',
};

const isTable = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v) && !(v instanceof Date);

function text(t: Record<string, unknown>, key: string, errors: string[], opts: { required?: boolean; max?: number } = {}): string | null {
  const v = t[key];
  if (v === undefined) {
    if (opts.required) errors.push(`${key} is required.`);
    return null;
  }
  if (typeof v !== 'string') {
    errors.push(`${key} must be text in quotes.`);
    return null;
  }
  const s = v.trim();
  if (s === '') {
    errors.push(`${key} must not be empty.`);
    return null;
  }
  if (opts.max && s.length > opts.max) {
    errors.push(`${key} is longer than ${opts.max} characters.`);
    return null;
  }
  return s;
}

function readCamera(t: Record<string, unknown>, index: number): ImportCamera {
  const errors: string[] = [];
  const warnings: string[] = [];

  const idText = text(t, 'id', errors, { required: true });
  if (idText !== null && !IDENTIFIER.test(idText)) errors.push('id must start with a lower case letter or digit and use only a-z, 0-9 and dashes, 32 characters at most.');
  const name = text(t, 'name', errors, { required: true, max: 100 });

  const onvif = text(t, 'onvif', errors);
  const alias = text(t, 'address', errors);
  if (onvif !== null && alias !== null && onvif !== alias) errors.push('onvif and address differ; give only one.');
  const address = onvif ?? alias;
  if (address === null && t.onvif === undefined && t.address === undefined) errors.push('onvif (the camera address, host or host:port) is required.');
  if (address !== null) {
    if (address.includes('[')) errors.push('address: a bracketed IPv6 address is not accepted by the hub. Use a host name or an IPv4 address.');
    else if (!ADDRESS.test(address)) errors.push('address must be a host name or IPv4 address with an optional port, with no scheme or path.');
    else {
      const port = address.includes(':') ? Number(address.split(':')[1]) : null;
      if (port !== null && (port < 1 || port > 65535)) errors.push('address: the port must be from 1 to 65535.');
    }
  }

  let profile: Profile | null = null;
  if (t.profile !== undefined) {
    const p = typeof t.profile === 'string' ? canonicalProfile(t.profile as StorageProfile) : null;
    if (p === null) errors.push('profile must be main, sub, primary or secondary.');
    else profile = p;
  }

  const vendor = text(t, 'vendor', errors, { max: 40 });
  const storageNode = text(t, 'storage_node', errors);
  if (storageNode !== null && !IDENTIFIER.test(storageNode)) errors.push('storage_node is not a valid node ID.');
  let verify: boolean | null = null;
  if (t.verify !== undefined) {
    if (typeof t.verify === 'boolean') verify = t.verify;
    else errors.push('verify must be true or false.');
  }

  const username = t.username === undefined ? null : text(t, 'username', errors, { max: 128 });
  const reuse = t.use_login_of === undefined ? null : text(t, 'use_login_of', errors);
  if (reuse !== null && !IDENTIFIER.test(reuse)) errors.push('use_login_of is not a valid camera ID.');
  let login: ImportLogin = { kind: 'none' };
  if (t.password !== undefined) {
    if (typeof t.password !== 'string' || t.password === '') errors.push('password must be non-empty text in quotes.');
    else if (t.password.length > 256) errors.push('password is longer than 256 characters.');
    else if (username === null) errors.push('password needs a username.');
    else warnings.push('The password is in the text. It is sent once to the hub and the text is cleared afterwards. Do not share this text.');
  }
  if (username !== null && typeof t.password !== 'string') errors.push('username needs a password.');
  if (reuse !== null && (username !== null || t.password !== undefined)) errors.push('give a username and password, or use_login_of, not both.');
  if (reuse !== null) login = { kind: 'reuse', from: reuse };
  else if (username !== null && typeof t.password === 'string' && t.password !== '') login = { kind: 'own' };

  for (const key of Object.keys(t)) {
    if (KNOWN.has(key)) continue;
    if (key in NOT_SENT) warnings.push(`${key} is ignored: it ${NOT_SENT[key]}.`);
    else warnings.push(`${key} is not a known field and is ignored.`);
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
    return { ...empty, fileErrors: [`The text is longer than ${MAX_TEXT_BYTES / 1024} KiB.`] };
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
  if (raw === undefined) return { ...empty, ignoredSections, fileErrors: ['No [[camera]] table found. Each camera starts with a line [[camera]].'] };
  if (isTable(raw)) return { ...empty, ignoredSections, fileErrors: ['Found [camera]. Write [[camera]] with double brackets, once for each camera.'] };
  if (!Array.isArray(raw) || !raw.every(isTable)) return { ...empty, ignoredSections, fileErrors: ['camera must be a list of [[camera]] tables.'] };
  if (raw.length > MAX_CAMERAS) return { ...empty, ignoredSections, fileErrors: [`The text has ${raw.length} cameras; the most one import takes is ${MAX_CAMERAS}.`] };
  if (raw.length === 0) return { ...empty, ignoredSections, fileErrors: ['No [[camera]] table found.'] };

  const cameras = raw.map((t, i) => readCamera(t, i + 1));
  const seen = new Map<string, number>();
  for (const c of cameras) {
    if (c.id === '') continue;
    const first = seen.get(c.id);
    if (first !== undefined) c.errors.push(`id "${c.id}" is already used by camera ${first} in this text.`);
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
        changes.push(`name to "${c.name}"`);
      }
      if (c.profile !== null && c.profile !== here.profile) {
        patch.storage_profile = c.profile;
        changes.push(`24/7 profile to ${c.profile}`);
      }
      if (c.vendor !== null) {
        patch.vendor = c.vendor;
        changes.push(`vendor to ${c.vendor}`);
      }
      if (o.updateAddresses) {
        patch.address = c.address;
        changes.push('address');
      }
      if (c.login.kind !== 'none') warnings.push('The login is not changed for a camera that exists. Use the camera page to change it.');
      action = changes.length > 0 ? 'update' : 'unchanged';
      if (action === 'unchanged') patch = null;
    } else if (errors.length === 0) {
      action = 'create';
      if (c.vendor !== null) warnings.push('vendor is not sent for a new camera.');
      if (!(c.storageNode ?? o.defaultNode)) errors.push('No storage node: name one with storage_node or choose one below.');
      if (c.login.kind === 'none' && o.sharedLogin === null) errors.push('No login: add a username and password, use_login_of, or a login below.');
      if (errors.length > 0) action = 'invalid';
    }
    items.push({ id: c.id || `camera ${c.index}`, name: c.name, action: errors.length > 0 ? 'invalid' : action, changes, camera: c, patch, errors, warnings });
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
  status: 'done' | 'partial' | 'failed' | 'not-attempted';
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
        outcome = { ...base, status: 'not-attempted', message: 'Correct the invalid camera entries and preview the import again.', result: null };
      } else if (action === 'remove' && incomplete) {
        outcome = { ...base, status: 'not-attempted', message: 'Removal skipped after a failed or partial change. Refresh cameras and reconcile the results before replacing again.', result: null };
      } else if (stopped) {
        outcome = { ...base, status: 'not-attempted', message: 'Not attempted after the sign-in confirmation was refused.', result: null };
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
            await patchCamera(item.id, item.patch);
          } else if (action === 'remove') {
            result = await deleteCamera(item.id);
          }
          const done = result === null || result.status === 'complete';
          outcome = {
            ...base,
            status: done ? 'done' : result?.status === 'partial' ? 'partial' : 'failed',
            message: done ? { create: 'Added.', update: 'Updated.', remove: 'Removed. Its footage stays under retention.' }[action] : '',
            result,
          };
        } catch (e) {
          if (e instanceof HubError && e.code === 'recent_sign_in_required') stopped = true;
          outcome = { ...base, status: 'failed', message: describeCameraError(e), result: null };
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
