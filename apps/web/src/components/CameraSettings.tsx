import { useState, type FormEvent } from 'react';
import { listCameras, patchCamera, putCameraCredentials } from '../api/client.ts';
import type { Camera, CameraApplyResult, CameraCredentials, CameraPatch } from '../api/types.ts';
import { canonicalProfile, describeCameraError, type Profile } from '../lib/camera-admin.ts';
import { t, useT, type MessageKey } from '../i18n/index.ts';
import { useResource } from '../lib/resource.ts';
import { ApplyResult, isComplete } from './ApplyResult.tsx';
import { Card } from './ResourceView.tsx';

type Note = { kind: 'ok' | 'error'; text: string } | null;

const PROFILE_TEXT: Record<Profile, MessageKey> = { sub: 'camera.profile.sub', main: 'camera.profile.main' };

/** Admin-only edit of a camera: name and 24/7 profile (PATCH), and the camera login (PUT credentials). */
export function CameraSettings({ camera, onChanged }: { camera: Camera; onChanged: () => void }) {
  return (
    <div className="mt-3 grid gap-3 md:grid-cols-2">
      <DetailsForm camera={camera} onChanged={onChanged} />
      <LoginForm camera={camera} onChanged={onChanged} />
    </div>
  );
}

function DetailsForm({ camera, onChanged }: { camera: Camera; onChanged: () => void }) {
  const tr = useT();
  const current = canonicalProfile(camera.storage_profile);
  const [name, setName] = useState(camera.name);
  const [profile, setProfile] = useState<Profile | null>(current);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note>(null);

  const patch: CameraPatch = {};
  if (name.trim() !== camera.name) patch.name = name.trim();
  if (profile && profile !== current) patch.storage_profile = profile;
  const changed = Object.keys(patch).length > 0;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!changed || name.trim() === '') return;
    setBusy(true);
    setNote(null);
    try {
      await patchCamera(camera.id, patch);
      setNote({ kind: 'ok', text: t('camera.saved') });
      onChanged();
    } catch (err) {
      // A refused profile change is rolled back by the node; the stored settings are unchanged.
      setNote({ kind: 'error', text: describeCameraError(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={tr('camera.settings.title')}>
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <label className="block space-y-1">
          <span className="text-muted">{tr('camera.field.name')}</span>
          <input className="field" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} autoComplete="off" />
        </label>
        <fieldset className="space-y-1">
          <legend className="mb-1 text-muted">{tr('camera.profile.legend')}</legend>
          {(['sub', 'main'] as const).map((k) => (
            <label key={k} className="flex items-center gap-2">
              <input type="radio" name="edit-profile" checked={profile === k} onChange={() => setProfile(k)} />
              {tr(PROFILE_TEXT[k])}
            </label>
          ))}
          <p className="text-xs text-muted">{tr('camera.profile.hint')}</p>
        </fieldset>
        <button type="submit" className="btn btn-primary" disabled={busy || !changed || name.trim() === ''}>
          {busy ? tr('camera.save.busy') : tr('camera.save')}
        </button>
        <NoteLine note={note} />
      </form>
    </Card>
  );
}

function LoginForm({ camera, onChanged }: { camera: Camera; onChanged: () => void }) {
  const tr = useT();
  const [mode, setMode] = useState<'enter' | 'reuse'>('enter');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [reuseId, setReuseId] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CameraApplyResult | null>(null);
  const [note, setNote] = useState<Note>(null);
  const cameras = useResource(listCameras);
  const others = cameras.status === 'ready' ? cameras.data.filter((c) => c.id !== camera.id) : [];

  const ready = mode === 'enter' ? username.trim() !== '' && password !== '' : reuseId !== '';

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    const body: CameraCredentials = mode === 'enter' ? { username: username.trim(), password } : { use_login_of: reuseId };
    setBusy(true);
    setNote(null);
    setResult(null);
    try {
      const r = await putCameraCredentials(camera.id, body);
      setResult(r);
      if (isComplete(r)) onChanged();
    } catch (err) {
      setNote({ kind: 'error', text: describeCameraError(err) });
    } finally {
      // The login has been sent; nothing keeps it.
      setUsername('');
      setPassword('');
      setBusy(false);
    }
  }

  return (
    <Card title={tr('camera.login.title')}>
      <form onSubmit={(e) => void submit(e)} className="space-y-3">
        <p className="text-xs text-muted">{tr('camera.login.note')}</p>
        <fieldset className="space-y-1">
          <legend className="sr-only">{tr('camera.login.sourceLegend')}</legend>
          <label className="flex items-center gap-2">
            <input type="radio" name="cred-mode" checked={mode === 'enter'} onChange={() => setMode('enter')} />
            {tr('camera.login.enter')}
          </label>
          <label className="flex items-center gap-2">
            <input type="radio" name="cred-mode" checked={mode === 'reuse'} onChange={() => setMode('reuse')} />
            {tr('camera.login.reuse')}
          </label>
        </fieldset>
        {mode === 'enter' ? (
          <>
            <label className="block space-y-1">
              <span className="text-muted">{tr('camera.login.user')}</span>
              <input className="field" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">{tr('camera.login.password')}</span>
              <input className="field" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
            </label>
          </>
        ) : (
          <label className="block space-y-1">
            <span className="text-muted">{tr('camera.login.camera')}</span>
            <select className="field" value={reuseId} onChange={(e) => setReuseId(e.target.value)}>
              <option value="">{tr('camera.login.choose')}</option>
              {others.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
        )}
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
