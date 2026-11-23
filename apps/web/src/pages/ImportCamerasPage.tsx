import { useMemo, useState, type ChangeEvent } from 'react';
import { Link } from 'react-router-dom';
import { listCameras, listNodes } from '../api/client.ts';
import { ApplyResult } from '../components/ApplyResult.tsx';
import { Card, PageTitle } from '../components/ResourceView.tsx';
import { canonicalProfile } from '../lib/camera-admin.ts';
import {
  MAX_TEXT_BYTES,
  actionable,
  applyPlan,
  buildPlan,
  parseImport,
  planHasErrors,
  readSecrets,
  type ImportMode,
  type ImportOutcome,
  type PlanAction,
  type PlanItem,
  type PlanOptions,
} from '../lib/camera-import.ts';
import { useResource } from '../lib/resource.ts';

const EXAMPLE = `[[camera]]
id = "front-door"
name = "Front door"
onvif = "192.0.2.10:5000"
profile = "sub"
username = "viewer"
password = "change-me"

[[camera]]
id = "garage"
name = "Garage"
onvif = "192.0.2.11:5000"
use_login_of = "front-door"
`;

const ACTION_TEXT: Record<PlanAction, string> = {
  create: 'Add',
  update: 'Update',
  unchanged: 'No change',
  remove: 'Remove',
  invalid: 'Not applied',
};

const STATUS_TEXT: Record<ImportOutcome['status'], string> = {
  done: 'Done',
  partial: 'Partly done',
  failed: 'Failed',
  'not-attempted': 'Not attempted',
};

type SharedMode = 'none' | 'enter' | 'reuse';

/**
 * Import of cameras from TOML: paste or upload a whole configuration or only [[camera]]
 * tables, read the parsed view and apply it through the camera routes, one camera at a
 * time. Passwords from the text or the form are sent once and then dropped.
 */
export function ImportCamerasPage() {
  const [text, setText] = useState('');
  const [fileNote, setFileNote] = useState<string | null>(null);
  const [mode, setMode] = useState<ImportMode>('merge');
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [updateAddresses, setUpdateAddresses] = useState(false);
  const [nodeChoice, setNodeChoice] = useState('');
  const [sharedMode, setSharedMode] = useState<SharedMode>('none');
  const [sharedUser, setSharedUser] = useState('');
  const [sharedPass, setSharedPass] = useState('');
  const [sharedReuse, setSharedReuse] = useState('');
  const [busy, setBusy] = useState(false);
  const [outcomes, setOutcomes] = useState<ImportOutcome[] | null>(null);
  const [cleared, setCleared] = useState(false);

  const cameras = useResource(listCameras);
  const nodes = useResource(listNodes);
  const existing = useMemo(
    () => (cameras.status === 'ready' ? cameras.data.map((c) => ({ id: c.id, name: c.name, profile: canonicalProfile(c.storage_profile) })) : []),
    [cameras],
  );
  const storageNodes = nodes.status === 'ready' ? nodes.data.nodes.filter((n) => n.role === 'storage' && n.enabled) : [];
  const defaultNode = nodeChoice || storageNodes[0]?.node_id || '';
  const hasExisting = existing.length > 0;
  const effectiveMode: ImportMode = hasExisting ? mode : 'merge';

  const parsed = useMemo(() => parseImport(text), [text]);
  const sharedLogin: PlanOptions['sharedLogin'] =
    sharedMode === 'enter' && sharedUser.trim() !== '' && sharedPass !== '' ? 'entered' : sharedMode === 'reuse' && sharedReuse ? { reuse: sharedReuse } : null;
  const options: PlanOptions = { mode: effectiveMode, updateAddresses, defaultNode, sharedLogin };
  const plan = useMemo(
    () => buildPlan(parsed.cameras, existing, { mode: effectiveMode, updateAddresses, defaultNode, sharedLogin }),
    // The plan only needs to know whether a shared login exists, never its value.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [parsed, existing, effectiveMode, updateAddresses, defaultNode, sharedLogin === null ? null : typeof sharedLogin === 'string' ? sharedLogin : sharedLogin.reuse],
  );
  const todo = actionable(plan);
  const removals = plan.filter((p) => p.action === 'remove');
  const blocked = parsed.syntax !== null || parsed.fileErrors.length > 0 || planHasErrors(plan);
  const readyToApply =
    cameras.status === 'ready' && !busy && outcomes === null && !blocked && todo.length > 0 && (removals.length === 0 || confirmReplace);
  const needsLogin = parsed.cameras.some((c) => c.login.kind === 'none' && !existing.some((e) => e.id === c.id));
  const needsNode = parsed.cameras.some((c) => c.storageNode === null && !existing.some((e) => e.id === c.id));
  const hasPassword = /(^|\n)\s*password\s*=/.test(text);

  async function loadFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (file.size > MAX_TEXT_BYTES) {
      setFileNote(`${file.name} is larger than ${MAX_TEXT_BYTES / 1024} KiB. Pick a smaller file.`);
      return;
    }
    setFileNote(`Loaded ${file.name}.`);
    setText(await file.text());
    setOutcomes(null);
    setCleared(false);
  }

  async function apply() {
    setBusy(true);
    setOutcomes([]);
    const secrets = readSecrets(text, sharedMode === 'enter' ? { username: sharedUser.trim(), password: sharedPass } : null);
    const hadSecrets = hasPassword || (sharedMode === 'enter' && sharedPass !== '');
    try {
      await applyPlan(plan, options, secrets, (r) => setOutcomes((o) => [...(o ?? []), r]));
    } finally {
      // Sent, or refused: the passwords are not kept either way. A retry asks for them again.
      setSharedPass('');
      if (hasPassword) setText('');
      setCleared(hadSecrets);
      setBusy(false);
      cameras.reload();
    }
  }

  const countOf = (a: PlanAction) => plan.filter((p) => p.action === a).length;

  return (
    <>
      <PageTitle actions={<Link to="/cameras" className="btn">{outcomes ? 'Back to cameras' : 'Cancel'}</Link>}>Import configuration</PageTitle>

      <div className="max-w-4xl space-y-3">
        <Card title="1. The text">
          <div className="space-y-2">
            <label className="block space-y-1">
              <span className="text-muted">Paste a whole configuration or only [[camera]] tables (TOML)</span>
              <textarea
                className="field !h-auto font-mono text-xs"
                rows={12}
                value={text}
                spellCheck={false}
                autoComplete="off"
                onChange={(e) => {
                  setText(e.target.value);
                  setOutcomes(null);
                  setCleared(false);
                }}
                aria-invalid={parsed.syntax !== null || parsed.fileErrors.length > 0}
              />
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <label className="btn cursor-pointer">
                Choose a .toml file
                <input type="file" accept=".toml,text/plain,application/toml" className="sr-only" onChange={(e) => void loadFile(e)} />
              </label>
              {fileNote && <span role="status" className="text-muted">{fileNote}</span>}
              {text !== '' && (
                <button type="button" className="btn" onClick={() => { setText(''); setFileNote(null); setOutcomes(null); }}>Clear text</button>
              )}
            </div>
            <details>
              <summary className="cursor-pointer text-accent">Example</summary>
              <pre className="mt-1 overflow-x-auto rounded border border-line bg-panel2 p-2 text-xs">{EXAMPLE}</pre>
            </details>
            <p className="text-xs text-muted">
              A password in the text is sent once to the hub and the text is cleared afterwards. Prefer the login fields below
              for several cameras that share one.
            </p>
          </div>
        </Card>

        {cleared && (
          <p role="status" className="text-muted">The passwords were sent and dropped. If something failed, paste the text again to retry.</p>
        )}

        {parsed.syntax && (
          <p role="alert" className="text-danger">
            Not valid TOML at line {parsed.syntax.line}, column {parsed.syntax.column}: {parsed.syntax.message}
          </p>
        )}
        {parsed.fileErrors.map((m) => (
          <p key={m} role="alert" className="text-danger">{m}</p>
        ))}
        {parsed.ignoredSections.length > 0 && parsed.cameras.length > 0 && (
          <p className="text-muted" role="status">
            Only the [[camera]] tables are read. Not read: {parsed.ignoredSections.join(', ')}.
          </p>
        )}

        {parsed.cameras.length > 0 && (
          <>
            <Card title="2. Options">
              <div className="space-y-3">
                {cameras.status === 'loading' && <p className="text-muted">Loading the cameras the hub has</p>}
                {cameras.status !== 'ready' && cameras.status !== 'loading' && (
                  <p role="alert" className="text-danger">The cameras on the hub could not be read, so nothing can be applied safely.</p>
                )}
                {hasExisting && (
                  <fieldset className="space-y-2">
                    <legend className="mb-1 text-muted">The hub already has {existing.length} camera{existing.length === 1 ? '' : 's'}</legend>
                    <label className="flex items-start gap-2">
                      <input type="radio" name="import-mode" checked={mode === 'merge'} onChange={() => setMode('merge')} />
                      <span>
                        Merge with the existing cameras <span className="rounded bg-panel2 px-1.5 py-0.5 text-xs">Recommended</span>
                        <span className="block text-xs text-muted">Adds cameras that are new and updates the ones with the same ID. Cameras that are not in the text stay as they are.</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <input type="radio" name="import-mode" checked={mode === 'replace'} onChange={() => setMode('replace')} />
                      <span>
                        Replace the existing cameras
                        <span className="block text-xs text-muted">Cameras that are not in the text are removed from the hub and the storage node.</span>
                      </span>
                    </label>
                    {mode === 'replace' && (
                      <div role="alert" className="space-y-2 rounded border border-danger p-2">
                        <p className="font-semibold text-danger">This removes {removals.length === 0 ? 'no camera' : `${removals.length} camera${removals.length === 1 ? '' : 's'}`}.</p>
                        {removals.length > 0 && (
                          <>
                            <p>{removals.map((r) => `${r.name} (${r.id})`).join(', ')}</p>
                            <p className="text-muted">Their live view, grants and settings go. Footage already recorded stays under retention.</p>
                            <label className="flex items-center gap-2">
                              <input type="checkbox" checked={confirmReplace} onChange={(e) => setConfirmReplace(e.target.checked)} />
                              I understand these cameras will be removed
                            </label>
                          </>
                        )}
                      </div>
                    )}
                  </fieldset>
                )}

                {needsNode && (
                  <label className="block space-y-1">
                    <span className="text-muted">Storage node for cameras that name none</span>
                    <select className="field" value={defaultNode} onChange={(e) => setNodeChoice(e.target.value)}>
                      {storageNodes.length === 0 && <option value="">No storage node</option>}
                      {storageNodes.map((n) => <option key={n.node_id} value={n.node_id}>{n.node_id}</option>)}
                    </select>
                  </label>
                )}

                {needsLogin && (
                  <fieldset className="space-y-2">
                    <legend className="mb-1 text-muted">Login for new cameras whose text has none</legend>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'none'} onChange={() => setSharedMode('none')} />None</label>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'enter'} onChange={() => setSharedMode('enter')} />Enter one login</label>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'reuse'} onChange={() => setSharedMode('reuse')} />Use the login of a camera that exists</label>
                    {sharedMode === 'enter' && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        <label className="block space-y-1"><span className="text-muted">User name</span>
                          <input className="field" value={sharedUser} onChange={(e) => setSharedUser(e.target.value)} autoComplete="off" /></label>
                        <label className="block space-y-1"><span className="text-muted">Password</span>
                          <input className="field" type="password" value={sharedPass} onChange={(e) => setSharedPass(e.target.value)} autoComplete="new-password" /></label>
                      </div>
                    )}
                    {sharedMode === 'reuse' && (
                      <select className="field" aria-label="Camera whose login to use" value={sharedReuse} onChange={(e) => setSharedReuse(e.target.value)}>
                        <option value="">Choose a camera</option>
                        {existing.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                      </select>
                    )}
                  </fieldset>
                )}

                {hasExisting && (
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={updateAddresses} onChange={(e) => setUpdateAddresses(e.target.checked)} />
                    <span>
                      Also update the address of cameras that already exist
                      <span className="block text-xs text-muted">The hub does not show addresses, so a difference cannot be seen. A changed address restarts the storage node's stream relay for a few seconds.</span>
                    </span>
                  </label>
                )}
              </div>
            </Card>

            <Card title="3. Preview">
              <p className="mb-2 text-xs text-muted">
                A parsed view of the text, not the file a node will hold. The hub sends the node what it needs and the node
                writes its own managed file.
              </p>
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="w-full text-left">
                  <caption className="sr-only">Cameras in the text and what applying it would do</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr>
                      <th className="p-2">Camera</th><th className="p-2">Address</th><th className="p-2">24/7 profile</th>
                      <th className="p-2">Login</th><th className="p-2">Action</th><th className="p-2">Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {plan.map((p) => <PreviewRow key={`${p.action}-${p.id}`} item={p} sharedLogin={sharedLogin !== null} />)}
                  </tbody>
                </table>
              </div>
              <p className="mt-2" role="status">
                {countOf('create')} to add, {countOf('update')} to update, {countOf('unchanged')} unchanged, {countOf('remove')} to remove
                {countOf('invalid') > 0 && `, ${countOf('invalid')} with errors`}.
              </p>
              {blocked && <p className="text-danger">Fix the errors above to apply. Nothing is sent while any camera has an error.</p>}
            </Card>

            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className="btn btn-primary" disabled={!readyToApply} onClick={() => void apply()}>
                {busy ? 'Applying' : `Apply ${todo.length} change${todo.length === 1 ? '' : 's'}`}
              </button>
              {effectiveMode === 'replace' && removals.length > 0 && !confirmReplace && <span className="text-muted">Tick the box to confirm the removals.</span>}
              {todo.length === 0 && !blocked && <span className="text-muted">Nothing to change.</span>}
            </div>
          </>
        )}

        {outcomes && outcomes.length > 0 && (
          <Card title="Result">
            <ul aria-label="Results" className="space-y-2">
              {outcomes.map((r) => (
                <li key={`${r.action}-${r.id}`} className="rounded border border-line p-2">
                  <p>
                    <span className="font-medium">{r.name || r.id}</span> <span className="text-muted">({ACTION_TEXT[r.action]})</span>:{' '}
                    <span className={r.status === 'done' ? 'text-ok' : 'text-danger'}>{STATUS_TEXT[r.status]}</span>
                    {r.message && <span className="text-muted"> {r.message}</span>}
                  </p>
                  {r.result && r.status !== 'done' && <ApplyResult result={r.result} doing={`${ACTION_TEXT[r.action]} ${r.name || r.id}`} />}
                </li>
              ))}
            </ul>
            {!busy && (
              <p className="mt-2" role="status">
                {outcomes.filter((r) => r.status === 'done').length} of {outcomes.length} applied.
              </p>
            )}
          </Card>
        )}
      </div>
    </>
  );
}

function PreviewRow({ item, sharedLogin }: { item: PlanItem; sharedLogin: boolean }) {
  const c = item.camera;
  const login = !c
    ? '-'
    : c.login.kind === 'own'
      ? 'Username and password in the text'
      : c.login.kind === 'reuse'
        ? `Login of ${c.login.from}`
        : sharedLogin
          ? 'The login entered above'
          : 'None';
  return (
    <tr className="border-t border-line align-top">
      <td className="p-2">
        <span className="font-medium">{item.name || '(no name)'}</span>
        <span className="block font-mono text-xs text-muted">{item.id}</span>
      </td>
      <td className="p-2 font-mono text-xs">{c?.address || '-'}</td>
      <td className="p-2">{c ? (c.profile ?? 'sub (default)') : '-'}</td>
      <td className="p-2">{login}</td>
      <td className="p-2">
        <span className={item.action === 'invalid' ? 'text-danger' : item.action === 'remove' ? 'text-danger' : ''}>{ACTION_TEXT[item.action]}</span>
        {item.changes.length > 0 && <span className="block text-xs text-muted">{item.changes.join(', ')}</span>}
      </td>
      <td className="p-2">
        {item.errors.length + item.warnings.length === 0 ? (
          <span className="text-muted">-</span>
        ) : (
          <ul className="space-y-1 text-xs">
            {item.errors.map((m) => <li key={m} className="text-danger"><strong>Error:</strong> {m}</li>)}
            {item.warnings.map((m) => <li key={m} className="text-muted"><strong>Warning:</strong> {m}</li>)}
          </ul>
        )}
      </td>
    </tr>
  );
}
