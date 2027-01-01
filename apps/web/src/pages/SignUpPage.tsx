import { useState } from 'react';
import { signUp } from '../api/client.ts';
import { useT } from '../i18n/index.ts';
import { AuthLayout, AuthMessage, Field, MIN_NEW_PASSWORD, NEW_USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';

/**
 * Asks the hub for an account. The hub gives the same answer whether or not the name or
 * e-mail is free, so the page never says which; an admin approves the account later.
 */
export function SignUpPage({ onBack }: { onBack: () => void }) {
  const t = useT();
  const { busy, error, run } = useSubmit();
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [sent, setSent] = useState(false);

  const back = (
    <button type="button" className="text-accent hover:underline" onClick={onBack}>
      {t('auth.signUp.backToSignIn')}
    </button>
  );

  if (sent) {
    return (
      <AuthMessage title={t('auth.signUp.sentTitle')}>
        <p>{t('auth.signUp.sentBody')}</p>
        <p className="text-muted">{t('auth.signUp.sentTaken')}</p>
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
      title={t('auth.signUp.title')}
      intro={<p>{t('auth.signUp.intro')}</p>}
      submitLabel={t('auth.signUp.submit')}
      busy={busy}
      error={error}
      onSubmit={submit}
      footer={<p>{t('auth.signUp.haveAccount')} {back}</p>}
    >
      <Field label={t('field.userName')} name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={NEW_USER_NAME_PATTERN} hint={t('field.userNameHint')} />
      <Field label={t('field.email')} name="email" type="email" value={email} onChange={setEmail} autoComplete="email" />
      <Field label={t('field.displayName')} name="display_name" value={displayName} onChange={setDisplayName} autoComplete="name" required={false} maxLength={100} />
      <Field label={t('field.password')} name="password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={MIN_NEW_PASSWORD} maxLength={256} hint={t('field.passwordHint', { min: MIN_NEW_PASSWORD })} />
    </AuthLayout>
  );
}
