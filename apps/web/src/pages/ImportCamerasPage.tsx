import { useMemo, useState, type ChangeEvent } from 'react';
import { Link } from 'react-router-dom';
import { listCameras, listNodes } from '../api/client.ts';
import type { CameraCredentials } from '../api/types.ts';
import { ApplyResult } from '../components/ApplyResult.tsx';
import { EMPTY_LOGIN, LoginFields, loginBody, loginReady, type LoginInput } from '../components/LoginFields.tsx';
import { Card } from '../components/ResourceView.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { tp, useT, type MessageKey } from '../i18n/index.ts';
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

const ACTION_TEXT: Record<PlanAction, MessageKey> = {
  create: 'import.action.create',
  update: 'import.action.update',
  unchanged: 'import.action.unchanged',
  remove: 'import.action.remove',
  invalid: 'import.action.invalid',
};

const STATUS_TEXT: Record<ImportOutcome['status'], MessageKey> = {
  done: 'import.status.done',
  partial: 'import.status.partial',
  failed: 'import.status.failed',
  'not-attempted': 'import.status.notAttempted',
  'login-required': 'import.status.loginRequired',
};

type SharedMode = 'none' | 'enter' | 'reuse';

/**
 * Import of cameras from TOML: paste or upload a whole configuration or only [[camera]]
 * tables, read the parsed view and apply it through the camera routes, one camera at a
 * time. Passwords from the text or the form are sent once and then dropped.
 */
export function ImportCamerasPage() {
  const t = useT();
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
  // Logins typed for cameras whose address change the hub refused, by camera ID. Cleared once sent.
  const [retryLogins, setRetryLogins] = useState<Record<string, LoginInput>>({});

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
      setFileNote(t('import.tooLarge', { name: file.name, size: MAX_TEXT_BYTES / 1024 }));
      return;
    }
    setFileNote(t('import.loaded', { name: file.name }));
    setText(await file.text());
    setOutcomes(null);
    setRetryLogins({});
    setCleared(false);
  }

  async function apply() {
    setBusy(true);
    setOutcomes([]);
    setRetryLogins({});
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
  const needLogin = outcomes?.filter((r) => r.status === 'login-required') ?? [];

  /** Sends the address with each camera's login, for the cameras the hub refused without one. Nothing else is sent. */
  async function applyWithLogins() {
    const ids = new Set(needLogin.map((r) => r.id));
    const logins = new Map<string, CameraCredentials>();
    for (const id of ids) logins.set(id, loginBody(retryLogins[id] ?? EMPTY_LOGIN));
    setBusy(true);
    try {
      await applyPlan(
        plan.filter((p) => ids.has(p.id)),
        options,
        readSecrets('', null),
        (r) => setOutcomes((o) => [...(o ?? []).filter((x) => !(x.id === r.id && x.status === 'login-required')), r]),
        logins,
      );
    } finally {
      // The logins have been sent or refused; nothing keeps them.
      setRetryLogins({});
      setBusy(false);
      cameras.reload();
    }
  }

  return (
    <>
      <PageHeader actions={<Link to="/cameras" className="btn">{outcomes ? t('import.backToCameras') : t('common.cancel')}</Link>}>{t('cameras.import')}</PageHeader>

      <div className="max-w-4xl stack-3">
        <Card title={t('import.step1')}>
          <div className="stack-2">
            <label className="block stack-1">
              <span className="text-muted">{t('import.paste')}</span>
              <textarea
                className="field !h-auto font-mono text-xs"
                rows={12}
                value={text}
                spellCheck={false}
                autoComplete="off"
                onChange={(e) => {
                  setText(e.target.value);
                  setOutcomes(null);
                  setRetryLogins({});
                  setCleared(false);
                }}
                aria-invalid={parsed.syntax !== null || parsed.fileErrors.length > 0}
              />
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <label className="btn cursor-pointer">
                {t('import.chooseFile')}
                <input type="file" accept=".toml,text/plain,application/toml" className="sr-only" onChange={(e) => void loadFile(e)} />
              </label>
              {fileNote && <span role="status" className="text-muted">{fileNote}</span>}
              {text !== '' && (
                <button type="button" className="btn" onClick={() => { setText(''); setFileNote(null); setOutcomes(null); setRetryLogins({}); }}>{t('import.clearText')}</button>
              )}
            </div>
            <details>
              <summary className="cursor-pointer text-accent">{t('import.example')}</summary>
              <pre className="mt-1 overflow-x-auto rounded-control border border-line bg-panel2 p-2 text-xs">{EXAMPLE}</pre>
            </details>
            <p className="text-xs text-muted">
              {t('import.passwordNote')}
            </p>
          </div>
        </Card>

        {cleared && (
          <p role="status" className="text-muted">{t('import.sentDropped')}</p>
        )}

        {parsed.syntax && (
          <p role="alert" className="text-danger">
            {t('import.syntax', { line: parsed.syntax.line, column: parsed.syntax.column, message: parsed.syntax.message })}
          </p>
        )}
        {parsed.fileErrors.map((m) => (
          <p key={m} role="alert" className="text-danger">{m}</p>
        ))}
        {parsed.ignoredSections.length > 0 && parsed.cameras.length > 0 && (
          <p className="text-muted" role="status">
            {t('import.ignored', { sections: parsed.ignoredSections.join(', ') })}
          </p>
        )}

        {parsed.cameras.length > 0 && (
          <>
            <Card title={t('import.step2')}>
              <div className="stack-3">
                {cameras.status === 'loading' && <p className="text-muted">{t('import.loadingCameras')}</p>}
                {cameras.status !== 'ready' && cameras.status !== 'loading' && (
                  <p role="alert" className="text-danger">{t('import.cameraReadFail')}</p>
                )}
                {hasExisting && (
                  <fieldset className="stack-2">
                    <legend className="mb-1 text-muted">{tp('import.hubHas', existing.length)}</legend>
                    <label className="flex items-start gap-2">
                      <input type="radio" name="import-mode" checked={mode === 'merge'} onChange={() => setMode('merge')} />
                      <span>
                        {t('import.merge')} <span className="rounded-control bg-panel2 px-1.5 py-0.5 text-xs">{t('import.recommended')}</span>
                        <span className="block text-xs text-muted">{t('import.mergeHint')}</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <input type="radio" name="import-mode" checked={mode === 'replace'} onChange={() => setMode('replace')} />
                      <span>
                        {t('import.replace')}
                        <span className="block text-xs text-muted">{t('import.replaceHint')}</span>
                      </span>
                    </label>
                    {mode === 'replace' && (
                      <div role="alert" className="stack-2 rounded-control border border-danger p-2">
                        <p className="font-semibold text-danger">{t('import.removes', { what: removals.length === 0 ? t('import.noCamera') : tp('import.removeCount', removals.length) })}</p>
                        {removals.length > 0 && (
                          <>
                            <p>{removals.map((r) => `${r.name} (${r.id})`).join(', ')}</p>
                            <p className="text-muted">{t('import.removeNote')}</p>
                            <label className="flex items-center gap-2">
                              <input type="checkbox" checked={confirmReplace} onChange={(e) => setConfirmReplace(e.target.checked)} />
                              {t('import.confirmRemove')}
                            </label>
                          </>
                        )}
                      </div>
                    )}
                  </fieldset>
                )}

                {needsNode && (
                  <label className="block stack-1">
                    <span className="text-muted">{t('import.storageNode')}</span>
                    <select className="field" value={defaultNode} onChange={(e) => setNodeChoice(e.target.value)}>
                      {storageNodes.length === 0 && <option value="">{t('import.noStorageNode')}</option>}
                      {storageNodes.map((n) => <option key={n.node_id} value={n.node_id}>{n.node_id}</option>)}
                    </select>
                  </label>
                )}

                {needsLogin && (
                  <fieldset className="stack-2">
                    <legend className="mb-1 text-muted">{t('import.loginNew')}</legend>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'none'} onChange={() => setSharedMode('none')} />{t('import.loginNone')}</label>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'enter'} onChange={() => setSharedMode('enter')} />{t('import.loginEnter')}</label>
                    <label className="flex items-center gap-2"><input type="radio" name="shared" checked={sharedMode === 'reuse'} onChange={() => setSharedMode('reuse')} />{t('import.loginReuse')}</label>
                    {sharedMode === 'enter' && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        <label className="block stack-1"><span className="text-muted">{t('field.userName')}</span>
                          <input className="field" value={sharedUser} onChange={(e) => setSharedUser(e.target.value)} autoComplete="off" /></label>
                        <label className="block stack-1"><span className="text-muted">{t('field.password')}</span>
                          <input className="field" type="password" value={sharedPass} onChange={(e) => setSharedPass(e.target.value)} autoComplete="new-password" /></label>
                      </div>
                    )}
                    {sharedMode === 'reuse' && (
                      <select className="field" aria-label={t('import.reuseAria')} value={sharedReuse} onChange={(e) => setSharedReuse(e.target.value)}>
                        <option value="">{t('camera.login.choose')}</option>
                        {existing.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                      </select>
                    )}
                  </fieldset>
                )}

                {hasExisting && (
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={updateAddresses} onChange={(e) => setUpdateAddresses(e.target.checked)} />
                    <span>
                      {t('import.updateAddress')}
                      <span className="block text-xs text-muted">{t('import.updateAddressHint')}</span>
                    </span>
                  </label>
                )}
              </div>
            </Card>

            <Card title={t('import.step3')}>
              <p className="mb-2 text-xs text-muted">
                {t('import.previewNote')}
              </p>
              <div className="overflow-x-auto rounded-card border border-line">
                <table className="w-full text-left table-stack">
                  <caption className="sr-only">{t('import.previewCaption')}</caption>
                  <thead className="text-xs uppercase text-muted">
                    <tr>
                      <th className="p-2">{t('camera.login.camera')}</th><th className="p-2">{t('import.address')}</th><th className="p-2">{t('import.profile247')}</th>
                      <th className="p-2">{t('import.login')}</th><th className="p-2">{t('import.action')}</th><th className="p-2">{t('import.notes')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {plan.map((p) => <PreviewRow key={`${p.action}-${p.id}`} item={p} sharedLogin={sharedLogin !== null} />)}
                  </tbody>
                </table>
              </div>
              <p className="mt-2" role="status">
                {t('import.summary', { add: countOf('create'), update: countOf('update'), same: countOf('unchanged'), remove: countOf('remove'), errors: countOf('invalid') > 0 ? t('import.summaryErrors', { count: countOf('invalid') }) : '' })}
              </p>
              {blocked && <p className="text-danger">{t('import.blocked')}</p>}
            </Card>

            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className="btn btn-primary" disabled={!readyToApply} onClick={() => void apply()}>
                {busy ? t('import.applying') : tp('import.apply', todo.length)}
              </button>
              {effectiveMode === 'replace' && removals.length > 0 && !confirmReplace && <span className="text-muted">{t('import.tickRemovals')}</span>}
              {todo.length === 0 && !blocked && <span className="text-muted">{t('import.nothing')}</span>}
            </div>
          </>
        )}

        {outcomes && outcomes.length > 0 && (
          <Card title={t('import.result')}>
            <ul aria-label={t('import.resultsAria')} className="stack-2">
              {outcomes.map((r) => (
                <li key={`${r.action}-${r.id}`} className="rounded-control border border-line p-2">
                  <p>
                    <span className="font-medium">{r.name || r.id}</span> <span className="text-muted">({t(ACTION_TEXT[r.action])})</span>:{' '}
                    <span className={r.status === 'done' ? 'text-ok' : 'text-danger'}>{t(STATUS_TEXT[r.status])}</span>
                    {r.message && <span className="text-muted"> {r.message}</span>}
                  </p>
                  {r.result && r.status !== 'done' && <ApplyResult result={r.result} doing={`${t(ACTION_TEXT[r.action])} ${r.name || r.id}`} />}
                </li>
              ))}
            </ul>
            {needLogin.length > 0 && !busy && (
              <div className="mt-3 stack-3">
                {needLogin.map((r) => (
                  <fieldset key={r.id} className="stack-2 rounded-control border border-line p-2">
                    <legend className="px-1 text-muted">{r.name || r.id}</legend>
                    <LoginFields
                      name={`retry-${r.id}`}
                      value={retryLogins[r.id] ?? EMPTY_LOGIN}
                      onChange={(v) => setRetryLogins((prev) => ({ ...prev, [r.id]: v }))}
                      others={existing.filter((e) => e.id !== r.id)}
                    />
                  </fieldset>
                ))}
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={!needLogin.every((r) => loginReady(retryLogins[r.id] ?? EMPTY_LOGIN))}
                  onClick={() => void applyWithLogins()}
                >
                  {t('import.applyWithLogin')}
                </button>
              </div>
            )}
            {!busy && (
              <p className="mt-2" role="status">
                {t('import.applied', { done: outcomes.filter((r) => r.status === 'done').length, total: outcomes.length })}
              </p>
            )}
          </Card>
        )}
      </div>
    </>
  );
}

function PreviewRow({ item, sharedLogin }: { item: PlanItem; sharedLogin: boolean }) {
  const t = useT();
  const c = item.camera;
  const login = !c
    ? '-'
    : c.login.kind === 'own'
      ? t('import.loginOwn')
      : c.login.kind === 'reuse'
        ? t('import.loginFrom', { name: c.login.from })
        : sharedLogin
          ? t('import.loginAbove')
          : t('import.loginNone');
  return (
    <tr className="border-t border-line align-top">
      <td data-label={t('camera.login.camera')} className="p-2">
        <span className="font-medium">{item.name || t('import.noName')}</span>
        <span className="block font-mono text-xs text-muted">{item.id}</span>
      </td>
      <td data-label={t('import.address')} className="p-2 font-mono text-xs">{c?.address || '-'}</td>
      <td data-label={t('import.profile247')} className="p-2">{c ? (c.profile ?? t('import.profileDefault')) : '-'}</td>
      <td data-label={t('import.login')} className="p-2">{login}</td>
      <td data-label={t('import.action')} className="p-2">
        <span className={item.action === 'invalid' ? 'text-danger' : item.action === 'remove' ? 'text-danger' : ''}>{t(ACTION_TEXT[item.action])}</span>
        {item.changes.length > 0 && <span className="block text-xs text-muted">{item.changes.join(', ')}</span>}
      </td>
      <td data-label={t('import.notes')} className="p-2">
        {item.errors.length + item.warnings.length === 0 ? (
          <span className="text-muted">-</span>
        ) : (
          <ul className="stack-1 text-xs">
            {item.errors.map((m) => <li key={m} className="text-danger"><strong>{t('import.error')}</strong> {m}</li>)}
            {item.warnings.map((m) => <li key={m} className="text-muted"><strong>{t('import.warning')}</strong> {m}</li>)}
          </ul>
        )}
      </td>
    </tr>
  );
}
