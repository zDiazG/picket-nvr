import { useState } from 'react';
import { useAuth } from '../auth.tsx';
import { useT } from '../i18n/index.ts';
import { AuthLayout, Field, USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';
import { SignUpPage } from './SignUpPage.tsx';

export function SignInPage({ registration }: { registration: 'approval' | 'disabled' }) {
  const t = useT();
  const { signIn } = useAuth();
  const { busy, error, run } = useSubmit();
  const [userName, setUserName] = useState('');
  const [password, setPassword] = useState('');
  const [signingUp, setSigningUp] = useState(false);

  if (signingUp) return <SignUpPage onBack={() => setSigningUp(false)} />;

  return (
    <AuthLayout
      title={t('auth.signIn.title')}
      submitLabel={t('auth.signIn.title')}
      busy={busy}
      error={error}
      onSubmit={() => void run(() => signIn(userName.trim(), password))}
      footer={
        registration === 'approval' && (
          <p>
            {t('auth.signIn.noAccount')}{' '}
            <button type="button" className="hit text-accent hover:underline" onClick={() => setSigningUp(true)}>
              {t('auth.signUp.link')}
            </button>
          </p>
        )
      }
    >
      <Field label={t('field.userName')} name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={USER_NAME_PATTERN} />
      <Field label={t('field.password')} name="password" type="password" value={password} onChange={setPassword} autoComplete="current-password" maxLength={256} />
    </AuthLayout>
  );
}
