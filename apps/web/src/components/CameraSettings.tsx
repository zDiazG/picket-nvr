import { useState, type FormEvent } from 'react';
import { HubError, listCameras, patchCamera, putCameraCredentials } from '../api/client.ts';
import type { Camera, CameraApplyResult, CameraPatch } from '../api/types.ts';
import { canonicalProfile, describeCameraError, type Profile } from '../lib/camera-admin.ts';
import { t, useT, type MessageKey } from '../i18n/index.ts';
import { useResource } from '../lib/resource.ts';
import { ApplyResult, isComplete } from './ApplyResult.tsx';
import { EMPTY_LOGIN, LoginFields, loginBody, loginReady, type LoginInput } from './LoginFields.tsx';
import { Card } from './ResourceView.tsx';

type Note = { kind: 'ok' | 'error'; text: string } | null;
/** '' keeps the stored PTZ behavior. The form sends a choice only when it differs from the stored one. */
type PtzChoice = '' | NonNullable<CameraPatch['ptz_profile']>;

const PROFILE_TEXT: Record<Profile, MessageKey> = { sub: 'camera.profile.sub', main: 'camera.profile.main' };

/** Admin-only edit of a camera: name, 24/7 profile and address (PATCH), and the camera login (PUT credentials). */
export function CameraSettings({ camera, onChanged }: { camera: Camera; onChanged: () => void }) {
  const cameras = useResource(listCameras);
  const others = cameras.status === 'ready' ? cameras.data.filter((c) => c.id !== camera.id) : [];
  return (
    <div className="mt-3 grid gap-3 md:grid-cols-2">
      <DetailsForm camera={camera} others={others} onChanged={onChanged} />
      <LoginForm camera={camera} others={others} onChanged={onChanged} />
    </div>
  );
}

function DetailsForm({ camera, others, onChanged }: { camera: Camera; others: Camera[]; onChanged: () => void }) {
  const tr = useT();
  const current = canonicalProfile(camera.storage_profile);
  const [name, setName] = useState(camera.name);
  const [profile, setProfile] = useState<Profile | null>(current);
  const [address, setAddress] = useState('');
  const [ptz, setPtz] = useState<PtzChoice>('');
  // The hub never returns the address, so the form cannot tell a host change from a port change. The hub
  // refuses a host change without a login (422 login_required) and writes nothing; then the login
  // fields appear and the next save sends them in the same PATCH as the address.
  const [needsLogin, setNeedsLogin] = useState(false);
  const [login, setLogin] = useState<LoginInput>(EMPTY_LOGIN);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note>(null);

  const patch: CameraPatch = {};
  if (name.trim() !== camera.name) patch.name = name.trim();
  if (profile && profile !== current) patch.storage_profile = profile;
  if (address.trim() !== '') patch.address = address.trim();
  const storedPtz = camera.ptz_profile;
  if (ptz && ptz !== storedPtz) patch.ptz_profile = ptz;
  const changed = Object.keys(patch).length > 0;
  const missingLogin = needsLogin && !loginReady(login);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!changed || name.trim() === '' || missingLogin) return;
    setBusy(true);
    setNote(null);
    try {
      await patchCamera(camera.id, needsLogin ? { ...patch, ...loginBody(login) } : patch);
      setNote({ kind: 'ok', text: t('camera.saved') });
      setAddress('');
      setPtz('');
      setNeedsLogin(false);
      onChanged();
    } catch (err) {
      if (err instanceof HubError && err.code === 'login_required') {
        setNeedsLogin(true);
        setNote({ kind: 'error', text: t('camera.address.loginRequired') });
      } else {
        // A refused profile or address change is rolled back by the node; the stored settings are unchanged.
        setNote({ kind: 'error', text: describeCameraError(err) });
      }
    } finally {
      // The login has been sent or refused; nothing keeps it.
      setLogin(EMPTY_LOGIN);
      setBusy(false);
    }
  }

  return (
    <Card title={tr('camera.settings.title')}>
      <form onSubmit={(e) => void submit(e)} className="stack-3">
        <label className="block stack-1">
          <span className="text-muted">{tr('camera.field.name')}</span>
          <input className="field" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} autoComplete="off" />
        </label>
        <div className="stack-1">
          <label className="block stack-1">
            <span className="text-muted">{tr('addCamera.addressLabel')}</span>
            <input className="field" value={address} onChange={(e) => setAddress(e.target.value)} autoComplete="off" />
          </label>
          <p className="text-xs text-muted">{tr('camera.address.hint')}</p>
        </div>
        {needsLogin && (
          <fieldset className="stack-2">
            <legend className="mb-1 text-muted">{tr('camera.login.title')}</legend>
            <LoginFields name="address-login-mode" value={login} onChange={setLogin} others={others} />
          </fieldset>
        )}
        <fieldset className="stack-1">
          <legend className="mb-1 text-muted">{tr('camera.profile.legend')}</legend>
          {(['sub', 'main'] as const).map((k) => (
            <label key={k} className="flex items-center gap-2">
              <input type="radio" name="edit-profile" checked={profile === k} onChange={() => setProfile(k)} />
              {tr(PROFILE_TEXT[k])}
            </label>
          ))}
          <p className="text-xs text-muted">{tr('camera.profile.hint')}</p>
        </fieldset>
        <label className="block stack-1">
          <span className="text-muted">{tr('camera.ptz.legend')}</span>
          {/* The stored behavior is the selected option when the node reports one; "No change" is offered only without it. */}
          <select className="field" value={ptz || storedPtz || ''} onChange={(e) => setPtz(e.target.value as PtzChoice)}>
            {!storedPtz && <option value="">{tr('camera.ptz.keep')}</option>}
            <option value="standard">{tr('camera.ptz.standard')}</option>
            <option value="timed-step-ptz">{tr('camera.ptz.timed')}</option>
          </select>
          <span className="text-xs text-muted">{tr('camera.ptz.hint')}</span>
        </label>
        <button type="submit" className="btn btn-primary" disabled={busy || !changed || name.trim() === '' || missingLogin}>
          {busy ? tr('camera.save.busy') : tr('camera.save')}
        </button>
        <NoteLine note={note} />
      </form>
    </Card>
  );
}

function LoginForm({ camera, others, onChanged }: { camera: Camera; others: Camera[]; onChanged: () => void }) {
  const tr = useT();
  const [login, setLogin] = useState<LoginInput>(EMPTY_LOGIN);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CameraApplyResult | null>(null);
  const [note, setNote] = useState<Note>(null);

  const ready = loginReady(login);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setNote(null);
    setResult(null);
    try {
      const r = await putCameraCredentials(camera.id, loginBody(login));
      setResult(r);
      if (isComplete(r)) onChanged();
    } catch (err) {
      setNote({ kind: 'error', text: describeCameraError(err) });
    } finally {
      // The login has been sent; nothing keeps it.
      setLogin(EMPTY_LOGIN);
      setBusy(false);
    }
  }

  return (
    <Card title={tr('camera.login.title')}>
      <form onSubmit={(e) => void submit(e)} className="stack-3">
        <p className="text-xs text-muted">{tr('camera.login.note')}</p>
        <LoginFields name="cred-mode" value={login} onChange={setLogin} others={others} />
        <button type="submit" className="btn btn-primary" disabled={busy || !ready}>
          {busy ? tr('camera.login.changing') : tr('camera.login.change')}
        </button>
        <NoteLine note={note} />
        {result && <ApplyResult result={result} doing={tr('camera.login.changed')} />}
      </form>
    </Card>
  );
}

function NoteLine({ note }: { note: Note }) {
  if (!note) return null;
  return note.kind === 'ok' ? (
    <p role="status" className="text-ok">{note.text}</p>
  ) : (
    <p role="alert" className="text-danger">{note.text}</p>
  );
}
