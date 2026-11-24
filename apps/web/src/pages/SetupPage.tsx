import { useState } from 'react';
import { useAuth } from '../auth.tsx';
import { useT } from '../i18n/index.ts';
import { AuthLayout, Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/** First run: the setup token from the hub's data directory plus the first admin's account. */
export function SetupPage() {
  const t = useT();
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
      title={t('auth.setup.title')}
      intro={<p>{t('auth.setup.intro')}</p>}
      submitLabel={t('auth.setup.submit')}
      busy={busy}
      error={error}
      onSubmit={submit}
    >
      <Field label={t('field.setupToken')} name="setup_token" value={token} onChange={setToken} autoComplete="off" maxLength={128} />
      <Field label={t('field.userName')} name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={NEW_USER_NAME_PATTERN} hint={t('field.userNameHint')} />
      <Field label={t('field.email')} name="email" type="email" value={email} onChange={setEmail} autoComplete="email" />
      <Field label={t('field.displayName')} name="display_name" value={displayName} onChange={setDisplayName} autoComplete="name" required={false} maxLength={100} />
      <Field label={t('field.password')} name="password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={t('field.passwordHint', { min: MIN_NEW_PASSWORD })} />
    </AuthLayout>
  );
}
