import { useState } from 'react';
import { signUp } from '../api/client.ts';
import { AuthLayout, AuthMessage, Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/**
 * Asks the hub for an account. The hub gives the same answer whether or not the name or
 * e-mail is free, so the page never says which; an admin approves the account later.
 */
export function SignUpPage({ onBack }: { onBack: () => void }) {
  const { busy, error, run } = useSubmit();
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [sent, setSent] = useState(false);

  const back = (
    <button type="button" className="text-accent hover:underline" onClick={onBack}>
      Back to sign-in
    </button>
  );

  if (sent) {
    return (
      <AuthMessage title="Waiting for approval">
        <p>
          Your request has been sent. An admin of this hub has to approve the account and choose which cameras it may
          see. Until then, signing in does not work.
        </p>
        <p className="text-muted">If the user name or e-mail was already in use, no account was created.</p>
        <p>{back}</p>
      </AuthMessage>
    );
  }

  const submit = () =>
    void run(async () => {
      await signUp({
        user_name: userName.trim(),
        email: email.trim(),
        password,
        ...(displayName.trim() ? { display_name: displayName.trim() } : {}),
      });
      setPassword('');
      setSent(true);
    });

  return (
    <AuthLayout
      title="Sign up"
      intro={<p>An admin approves new accounts before they can sign in.</p>}
      submitLabel="Ask for an account"
      busy={busy}
      error={error}
      onSubmit={submit}
      footer={<p>Have an account? {back}</p>}
    >
      <Field label="User name" name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={NEW_USER_NAME_PATTERN} hint="3 to 32 characters: lowercase letters, digits, dot, dash, underscore." />
      <Field label="E-mail" name="email" type="email" value={email} onChange={setEmail} autoComplete="email" />
      <Field label="Display name" name="display_name" value={displayName} onChange={setDisplayName} autoComplete="name" required={false} maxLength={100} />
      <Field label="Password" name="password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={`At least ${MIN_NEW_PASSWORD} characters.`} />
    </AuthLayout>
  );
}
