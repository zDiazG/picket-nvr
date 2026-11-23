import { useState } from 'react';
import { useAuth } from '../auth.tsx';
import { AuthLayout, Field, MIN_NEW_PASSWORD, useSubmit } from './AuthForm.tsx';

function usePasswordFields() {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const mismatch = repeat.length > 0 && next !== repeat;
  const fields = (
    <>
      <Field label="Current password" name="current_password" type="password" value={current} onChange={setCurrent} autoComplete="current-password" maxLength={256} />
      <Field label="New password" name="new_password" type="password" value={next} onChange={setNext} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={`At least ${MIN_NEW_PASSWORD} characters.`} />
      <Field label="Repeat new password" name="repeat_password" type="password" value={repeat} onChange={setRepeat} autoComplete="new-password" maxLength={256} />
      {mismatch && <p className="text-danger">The new passwords do not match.</p>}
    </>
  );
  const clear = () => {
    setCurrent('');
    setNext('');
    setRepeat('');
  };
  return { current, next, ok: !mismatch && next === repeat, fields, clear };
}

/** Shown while the session is password_change_required: nothing else opens until it is done. */
export function ChangePasswordPage() {
  const { changePassword, signOut } = useAuth();
  const { busy, error, run } = useSubmit();
  const f = usePasswordFields();
  return (
    <AuthLayout
      title="Choose a new password"
      intro={<p>An admin set a temporary password for this account. Choose your own before you continue.</p>}
      submitLabel="Change password"
      busy={busy}
      error={error}
      onSubmit={() => f.ok && void run(() => changePassword(f.current, f.next))}
      footer={
        <button type="button" className="text-accent hover:underline" onClick={() => void signOut()}>
          Sign out
        </button>
      }
    >
      {f.fields}
    </AuthLayout>
  );
}

/** The same change from Settings, for an active session. */
export function ChangePasswordForm() {
  const { changePassword } = useAuth();
  const { busy, error, run } = useSubmit();
  const [done, setDone] = useState(false);
  const f = usePasswordFields();
  return (
    <form
      className="space-y-3"
      aria-label="Change password"
      onSubmit={(e) => {
        e.preventDefault();
        if (!f.ok) return;
        setDone(false);
        void run(() => changePassword(f.current, f.next)).then((ok) => {
          if (ok) {
            f.clear();
            setDone(true);
          }
        });
      }}
    >
      {f.fields}
      {error && <p role="alert" className="text-danger">{error}</p>}
      {done && <p role="status" className="text-ok">Password changed.</p>}
      <button type="submit" className="btn btn-primary" disabled={busy}>
        {busy ? 'Please wait' : 'Change password'}
      </button>
    </form>
  );
}
