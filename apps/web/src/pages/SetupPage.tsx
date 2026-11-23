import { useState } from 'react';
import { useAuth } from '../auth.tsx';
import { AuthLayout, Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/** First run: the setup token from the hub's data directory plus the first admin's account. */
export function SetupPage() {
  const { setupAdmin } = useAuth();
  const { busy, error, run } = useSubmit();
  const [token, setToken] = useState('');
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');

  const submit = () =>
    void run(() =>
      setupAdmin({
        setup_token: token.trim(),
        user_name: userName.trim(),
        email: email.trim(),
        password,
        ...(displayName.trim() ? { display_name: displayName.trim() } : {}),
      }),
    );

  return (
    <AuthLayout
      title="Create the first admin"
      intro={
        <p>
          This hub has no users yet. Paste the setup token from the file the hub wrote to its data directory (the hub
          logs the path at start). The account you create here can add cameras and other users.
        </p>
      }
      submitLabel="Create admin"
      busy={busy}
      error={error}
      onSubmit={submit}
    >
      <Field label="Setup token" name="setup_token" value={token} onChange={setToken} autoComplete="off" maxLength={128} />
      <Field label="User name" name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={NEW_USER_NAME_PATTERN} hint="3 to 32 characters: lowercase letters, digits, dot, dash, underscore." />
      <Field label="E-mail" name="email" type="email" value={email} onChange={setEmail} autoComplete="email" />
      <Field label="Display name" name="display_name" value={displayName} onChange={setDisplayName} autoComplete="name" required={false} maxLength={100} />
      <Field label="Password" name="password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={`At least ${MIN_NEW_PASSWORD} characters.`} />
    </AuthLayout>
  );
}
