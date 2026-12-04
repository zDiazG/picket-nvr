import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setCsrfToken } from '../api/client.ts';
import { setLocale } from '../i18n/index.ts';
import { apiError, json, stubHub, type Handler } from '../test/hub.ts';
import {
  MAX_CAMERAS,
  MAX_TEXT_BYTES,
  applyPlan,
  buildPlan,
  parseImport,
  planHasErrors,
  readSecrets,
  type ExistingCamera,
  type ImportOutcome,
  type PlanOptions,
} from './camera-import.ts';

const SECRET = 'pw-should-never-show-9f3';

const NODE_FILE = `schema = 1
instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"

[media]
root = "/srv/picket/media"

[listen]
address = "192.0.2.10"
port = 8790

[[camera]]
id = "cam01"
name = "Front door"
vendor = "yoosee"
onvif = "192.0.2.21:5000"
profile = "secondary"
credential = "camera-cam01"
main_path = "/live/ch00_0"

[[camera]]
id = "cam02"
name = "Yard"
vendor = "generic"
onvif = "192.0.2.22:80"
profile = "main"
credential = "camera-cam01"
`;

const ok = (over = '') => `[[camera]]\nid = "cam01"\nname = "Front door"\nonvif = "192.0.2.21:5000"\nusername = "viewer"\npassword = "${SECRET}"\n${over}`;
const errorsOf = (src: string) => parseImport(src).cameras.flatMap((c) => c.errors);

describe('parseImport', () => {
  it('reads the camera tables of a whole node configuration and names what it does not read', () => {
    const r = parseImport(NODE_FILE);
    expect(r.syntax).toBeNull();
    expect(r.ignoredSections).toEqual(['schema', 'instance_id', 'media', 'listen']);
    expect(r.cameras.map((c) => [c.id, c.name, c.address, c.profile, c.vendor])).toEqual([
      ['cam01', 'Front door', '192.0.2.21:5000', 'sub', 'yoosee'],
      ['cam02', 'Yard', '192.0.2.22:80', 'main', 'generic'],
    ]);
    const warn = r.cameras[0]?.warnings.join('|') ?? '';
    expect(warn).toContain('credential is ignored');
    expect(warn).toContain('main_path is ignored');
  });

  it('reads a text that holds only camera tables', () => {
    const r = parseImport('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.5:554"\nuse_login_of = "b"\n');
    expect(r.ignoredSections).toEqual([]);
    expect(r.cameras[0]).toMatchObject({ id: 'a', login: { kind: 'reuse', from: 'b' }, profile: null, errors: [] });
  });

  it('reports a syntax error with its line and column and reads nothing', () => {
    const r = parseImport('[[camera]]\nid = "a"\nname = "A\n');
    expect(r.syntax).toMatchObject({ line: 3 });
    expect(r.syntax?.column).toBeGreaterThan(0);
    expect(r.cameras).toEqual([]);
  });

  it('explains a file without cameras, with [camera] and with the wrong shape', () => {
    expect(parseImport('x = 1\n').fileErrors[0]).toContain('No [[camera]] table');
    expect(parseImport('[camera]\nid = "a"\n').fileErrors[0]).toContain('double brackets');
    expect(parseImport('camera = [1, 2]\n').fileErrors[0]).toContain('list of [[camera]] tables');
    expect(parseImport('camera = []\n').fileErrors[0]).toContain('No [[camera]] table');
    expect(parseImport('   \n').fileErrors).toEqual([]);
  });

  it('refuses a text that is too large or has too many cameras', () => {
    expect(parseImport(`# ${'x'.repeat(MAX_TEXT_BYTES)}\n`).fileErrors[0]).toContain('longer than 256 KiB');
    const many = Array.from({ length: MAX_CAMERAS + 1 }, (_, i) => `[[camera]]\nid = "c${i}"\nname = "C"\nonvif = "192.0.2.1"\nuse_login_of = "x"\n`).join('\n');
    expect(parseImport(many).fileErrors[0]).toContain('most one import takes');
  });

  it('checks the required fields', () => {
    expect(errorsOf('[[camera]]\n')).toEqual(['id is required.', 'name is required.', 'onvif (the camera address, host or host:port) is required.']);
  });

  it('checks id, address, profile and the optional fields', () => {
    const bad = (body: string) => errorsOf(`[[camera]]\nname = "A"\nuse_login_of = "x"\n${body}`);
    expect(bad('id = "Front"\nonvif = "192.0.2.1"')[0]).toContain('id must start');
    expect(bad('id = "a"\nonvif = "rtsp://192.0.2.1/x"')[0]).toContain('host name or IPv4');
    expect(bad('id = "a"\nonvif = "[2001:db8::1]:5000"')[0]).toContain('bracketed IPv6');
    expect(bad('id = "a"\nonvif = "192.0.2.1:70000"')[0]).toContain('port must be from 1 to 65535');
    expect(bad('id = "a"\nonvif = "192.0.2.1"\nprofile = "high"')[0]).toContain('profile must be main, sub, primary or secondary');
    expect(bad('id = "a"\nonvif = "192.0.2.1"\nverify = "yes"')[0]).toContain('verify must be true or false');
    expect(bad('id = "a"\nonvif = 5')[0]).toContain('onvif must be text');
    expect(bad('id = "a"\nonvif = "192.0.2.1"\naddress = "192.0.2.2"')[0]).toContain('onvif and address differ');
    expect(bad('id = "a"\nonvif = "192.0.2.1"\nstorage_node = "Node 1"')[0]).toContain('storage_node');
  });

  it('accepts primary and secondary as the aliases the nodes accept', () => {
    const r = parseImport('[[camera]]\nid = "a"\nname = "A"\naddress = "192.0.2.1"\nprofile = "primary"\nuse_login_of = "b"\n');
    expect(r.cameras[0]).toMatchObject({ profile: 'main', address: '192.0.2.1', errors: [] });
  });

  it('checks the login: both parts, or a reference, not both', () => {
    const base = '[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\n';
    expect(errorsOf(`${base}username = "u"\n`)).toEqual(['username needs a password.']);
    expect(errorsOf(`${base}password = "p"\n`)).toEqual(['password needs a username.']);
    expect(errorsOf(`${base}username = "u"\npassword = "p"\nuse_login_of = "b"\n`)).toEqual(['give a username and password, or use_login_of, not both.']);
    expect(errorsOf(`${base}username = "u"\npassword = ""\n`)[0]).toContain('non-empty');
    expect(parseImport(`${base}username = "u"\npassword = "p"\n`).cameras[0]?.login).toEqual({ kind: 'own' });
  });

  it('flags the same id twice', () => {
    const r = parseImport(`${ok()}\n${ok()}`);
    expect(r.cameras[0]?.errors).toEqual([]);
    expect(r.cameras[1]?.errors).toEqual(['id "cam01" is already used by camera 1 in this text.']);
  });

  it('warns about fields it does not know and about a password in the text, without repeating the password', () => {
    const r = parseImport(ok('colour = "red"\n'));
    const w = r.cameras[0]?.warnings ?? [];
    expect(w).toContain('colour is not a known field and is ignored.');
    expect(w.some((m) => m.includes('password is in the text'))).toBe(true);
    expect(JSON.stringify(r)).not.toContain(SECRET);
  });
});

describe('buildPlan', () => {
  const existing: ExistingCamera[] = [
    { id: 'cam01', name: 'Front door', profile: 'sub' },
    { id: 'cam09', name: 'Old', profile: 'main' },
  ];
  const opt = (over: Partial<PlanOptions> = {}): PlanOptions => ({ mode: 'merge', updateAddresses: false, defaultNode: 'storage-1', sharedLogin: null, ...over });
  const text = `${ok()}\n[[camera]]\nid = "new1"\nname = "New one"\nonvif = "192.0.2.30"\nuse_login_of = "cam01"\n`;
  const cams = () => parseImport(text).cameras;

  it('merges: adds new cameras, leaves an unchanged one alone and keeps cameras that are not in the text', () => {
    const plan = buildPlan(cams(), existing, opt());
    expect(plan.map((p) => [p.id, p.action])).toEqual([['cam01', 'unchanged'], ['new1', 'create']]);
    expect(planHasErrors(plan)).toBe(false);
  });

  it('updates what differs, and a profile the text does not name is not touched', () => {
    const c = parseImport('[[camera]]\nid = "cam01"\nname = "Porch"\nonvif = "192.0.2.1"\nvendor = "acme"\n').cameras;
    const [p] = buildPlan(c, existing, opt());
    expect(p?.action).toBe('update');
    expect(p?.patch).toEqual({ name: 'Porch', vendor: 'acme' });
    const withProfile = parseImport('[[camera]]\nid = "cam01"\nname = "Front door"\nonvif = "192.0.2.1"\nprofile = "main"\n').cameras;
    expect(buildPlan(withProfile, existing, opt())[0]?.patch).toEqual({ storage_profile: 'main' });
  });

  it('sends addresses of existing cameras only when asked', () => {
    const c = parseImport('[[camera]]\nid = "cam01"\nname = "Front door"\nonvif = "192.0.2.77:5000"\n').cameras;
    expect(buildPlan(c, existing, opt())[0]?.action).toBe('unchanged');
    const [p] = buildPlan(c, existing, opt({ updateAddresses: true }));
    expect(p?.action).toBe('update');
    expect(p?.patch).toEqual({ address: '192.0.2.77:5000' });
  });

  it('replaces: lists the cameras that are not in the text for removal', () => {
    const plan = buildPlan(cams(), existing, opt({ mode: 'replace' }));
    expect(plan.map((p) => [p.id, p.action])).toEqual([['cam01', 'unchanged'], ['new1', 'create'], ['cam09', 'remove']]);
  });

  it('refuses a new camera with no login or no storage node, and takes a shared login', () => {
    const c = parseImport('[[camera]]\nid = "n"\nname = "N"\nonvif = "192.0.2.1"\n').cameras;
    expect(buildPlan(c, [], opt())[0]?.errors[0]).toContain('No login');
    expect(buildPlan(c, [], opt({ sharedLogin: 'entered' }))[0]?.action).toBe('create');
    expect(buildPlan(c, [], opt({ sharedLogin: { reuse: 'cam01' }, defaultNode: '' }))[0]?.errors[0]).toContain('No storage node');
    expect(buildPlan(c, [], opt({ sharedLogin: 'entered' }))[0]?.warnings).toEqual([]);
  });

  it('warns that the login of a camera that exists is not changed, and that vendor is not sent for a new one', () => {
    const c = parseImport(`${ok('vendor = "acme"\n')}\n[[camera]]\nid = "n"\nname = "N"\nonvif = "192.0.2.1"\nvendor = "acme"\nuse_login_of = "cam01"\n`).cameras;
    const plan = buildPlan(c, existing, opt());
    expect(plan[0]?.warnings.join('|')).toContain('login is not changed');
    expect(plan[1]?.warnings).toContain('vendor is not sent for a new camera.');
  });

  it('marks a camera with errors as not applied and blocks the plan', () => {
    const plan = buildPlan(parseImport('[[camera]]\nid = "a"\n').cameras, [], opt());
    expect(plan[0]?.action).toBe('invalid');
    expect(planHasErrors(plan)).toBe(true);
  });
});

describe('applyPlan', () => {
  beforeEach(() => setCsrfToken(null));
  const existing: ExistingCamera[] = [{ id: 'old', name: 'Old', profile: 'sub' }, { id: 'keep', name: 'Keep', profile: 'sub' }];
  const o: PlanOptions = { mode: 'replace', updateAddresses: false, defaultNode: 'storage-1', sharedLogin: 'entered' };
  const text = `${ok()}
[[camera]]
id = "shared"
name = "Shared"
onvif = "192.0.2.40"
storage_node = "storage-2"
profile = "main"
verify = false

[[camera]]
id = "keep"
name = "Kept, renamed"
onvif = "192.0.2.41"
`;
  const node = (outcome = 'accepted') => ({ node_id: 'storage-1', role: 'storage', outcome });
  const done = (status = 'complete', outcome = 'accepted') => json(200, { status, camera: null, nodes: [node(outcome)] });

  function run(routes: Record<string, Handler>, shared = { username: 'shared-user', password: SECRET + '-shared' }) {
    const h = stubHub(routes);
    const parsed = parseImport(text);
    const plan = buildPlan(parsed.cameras, existing, o);
    const secrets = readSecrets(text, shared);
    const seen: ImportOutcome[] = [];
    return { h, plan, secrets, seen, go: () => applyPlan(plan, o, secrets, (r) => seen.push(r)) };
  }

  it('creates, then updates, then removes, each through its own route, and keeps the footage', async () => {
    const { h, go, seen } = run({
      'POST /cameras': () => json(201, { status: 'complete', camera: null, nodes: [node()] }),
      'PATCH /cameras/keep': () => json(200, {}),
      'DELETE /cameras/old': () => done(),
    });
    const out = await go();
    expect(h.calls.map((c) => `${c.method} ${c.path}`)).toEqual(['POST /cameras', 'POST /cameras', 'PATCH /cameras/keep', 'DELETE /cameras/old']);
    expect(out.map((r) => [r.id, r.status])).toEqual([['cam01', 'done'], ['shared', 'done'], ['keep', 'done'], ['old', 'done']]);
    expect(seen).toHaveLength(4);
    expect(h.calls[0]?.body).toEqual({
      id: 'cam01',
      name: 'Front door',
      connection: { address: '192.0.2.21:5000', username: 'viewer', password: SECRET },
      storage: { node_id: 'storage-1' },
    });
    expect(h.calls[1]?.body).toEqual({
      id: 'shared',
      name: 'Shared',
      connection: { address: '192.0.2.40', username: 'shared-user', password: `${SECRET}-shared` },
      storage: { node_id: 'storage-2', profile: 'main' },
      verify: false,
    });
    expect(h.calls[2]?.body).toEqual({ name: 'Kept, renamed' });
    expect(h.calls[3]?.body).toBeUndefined();
  });

  it('keeps going after one camera fails and shows a 207 as partial, never as done', async () => {
    let n = 0;
    const { go, h } = run({
      'POST /cameras': () => {
        n++;
        return n === 1
          ? json(207, { status: 'partial', camera: null, nodes: [node(), { node_id: 'vision-1', role: 'vision', outcome: 'unreachable', code: 'node_unreachable' }] })
          : apiError(409, 'camera_exists', 'a camera with this id exists');
      },
      'PATCH /cameras/keep': () => apiError(404, 'not_found'),
      'DELETE /cameras/old': () => json(207, { status: 'failed', camera: null, nodes: [node('refused')] }),
    });
    const out = await go();
    expect(out.map((r) => r.status)).toEqual(['partial', 'failed', 'failed', 'not-attempted']);
    expect(out[0]?.result?.nodes).toHaveLength(2);
    expect(out[1]?.message).toContain('already exists');
    expect(out[3]?.message).toContain('Refresh cameras');
    expect(h.calls.some((c) => c.method === 'DELETE')).toBe(false);
  });

  it.each(['failed-create', 'partial-create', 'failed-update', 'lost-response'])('preserves old cameras after %s', async (failure) => {
    const { h, go } = run({
      'POST /cameras': () => {
        if (failure === 'lost-response') throw new TypeError('connection lost');
        if (failure === 'failed-create') return apiError(503, 'node_unreachable');
        if (failure === 'partial-create') return done('partial', 'unreachable');
        return done();
      },
      'PATCH /cameras/keep': () => failure === 'failed-update' ? apiError(503, 'node_unreachable') : json(200, {}),
      'DELETE /cameras/old': () => done(),
    });
    const out = await go();
    expect(h.calls.some((c) => c.method === 'DELETE')).toBe(false);
    expect(out.find((r) => r.id === 'old')?.status).toBe('not-attempted');
  });

  it('sends nothing for an invalid replacement plan', async () => {
    const h = stubHub({});
    const parsed = parseImport(`${ok()}\n[[camera]]\nid = "keep"\n`);
    const plan = buildPlan(parsed.cameras, existing, o);
    expect(planHasErrors(plan)).toBe(true);
    expect(plan.some((item) => item.action === 'remove')).toBe(false);
    const out = await applyPlan(plan, o, readSecrets('', null), () => undefined);
    expect(out).toHaveLength(1);
    expect(out[0]?.status).toBe('not-attempted');
    expect(h.calls).toHaveLength(0);
  });

  it('stops after a refused sign-in confirmation instead of failing every camera', async () => {
    const { h, go } = run({ 'POST /cameras': () => apiError(403, 'recent_sign_in_required', 'confirm') });
    const out = await go();
    expect(out.map((r) => r.status)).toEqual(['failed', 'not-attempted', 'not-attempted', 'not-attempted']);
    expect(h.calls).toHaveLength(1);
  });

  it('drops every password it held, whatever happened', async () => {
    const { secrets, go } = run({ 'POST /cameras': () => apiError(500, 'internal', 'boom') });
    expect(secrets.own.size).toBe(1);
    await go();
    expect(secrets.own.size).toBe(0);
    expect(secrets.shared).toBeNull();
  });

  it('never puts a password in an outcome', async () => {
    const { go } = run({ 'POST /cameras': () => apiError(422, 'auth_failed', 'refused') });
    expect(JSON.stringify(await go())).not.toContain(SECRET);
  });
});

describe('camera import in pt-BR', () => {
  beforeEach(() => {
    setCsrfToken(null);
    setLocale('pt-BR');
  });
  afterEach(() => setLocale('en'));

  const o: PlanOptions = { mode: 'replace', updateAddresses: false, defaultNode: 'storage-1', sharedLogin: null };

  it('translates the file and field checks and keeps the TOML names', () => {
    expect(parseImport('x = 1\n').fileErrors).toEqual(['Nenhuma tabela [[camera]] encontrada. Cada câmera começa com uma linha [[camera]].']);
    expect(parseImport('[[camera]]\n').cameras[0]?.errors).toEqual([
      'id é obrigatório.',
      'name é obrigatório.',
      'onvif (o endereço da câmera, host ou host:porta) é obrigatório.',
    ]);
    expect(parseImport('[[camera]]\nid = "a"\nname = "A"\nonvif = "192.0.2.1"\nprofile = "high"\n').cameras[0]?.errors).toEqual([
      'profile deve ser main, sub, primary ou secondary.',
    ]);
  });

  it('translates the planned changes and the missing login', () => {
    const text = '[[camera]]\nid = "cam01"\nname = "Porch"\nonvif = "192.0.2.1"\nprofile = "main"\n[[camera]]\nid = "new1"\nname = "Nova"\nonvif = "192.0.2.2"\n';
    const plan = buildPlan(parseImport(text).cameras, [{ id: 'cam01', name: 'Front door', profile: 'sub' }], { ...o, mode: 'merge' });
    expect(plan[0]?.changes).toEqual(['nome para "Porch"', 'perfil 24/7 para main']);
    expect(plan[1]?.errors).toEqual(['Nenhum login: informe username e password, use_login_of ou escolha um login abaixo.']);
  });

  it('translates the outcome of a removal', async () => {
    const plan = buildPlan([], [{ id: 'old', name: 'Old', profile: 'sub' }], o);
    const h = stubHub({ 'DELETE /cameras/old': () => json(200, { status: 'complete', camera: null, nodes: [] }) });
    const out = await applyPlan(plan, o, readSecrets('', null), () => undefined);
    expect(h.calls.map((c) => `${c.method} ${c.path}`)).toEqual(['DELETE /cameras/old']);
    expect(out[0]?.message).toBe('Removida. As gravações dela continuam sob a política de retenção.');
  });

  it('translates a refused create and says that the removal was skipped', async () => {
    const text = '[[camera]]\nid = "new1"\nname = "Nova"\nonvif = "192.0.2.9"\nusername = "u"\npassword = "p"\nstorage_node = "storage-1"\n';
    const plan = buildPlan(parseImport(text).cameras, [{ id: 'old', name: 'Old', profile: 'sub' }], o);
    stubHub({ 'POST /cameras': () => apiError(409, 'camera_exists', 'a camera with this id exists') });
    const out = await applyPlan(plan, o, readSecrets(text, null), () => undefined);
    expect(out.map((r) => [r.id, r.status])).toEqual([['new1', 'failed'], ['old', 'not-attempted']]);
    expect(out[0]?.message).toBe('Já existe uma câmera com este ID. Escolha outro ID.');
    expect(out[1]?.message).toContain('Remoção ignorada');
  });
});
