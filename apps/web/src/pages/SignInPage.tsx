import { useState } from 'react';
import { useAuth } from '../auth.tsx';
import { AuthLayout, Field, USER_NAME_PATTERN, useSubmit } from './AuthForm.tsx';
import { SignUpPage } from './SignUpPage.tsx';

export function SignInPage({ registration }: { registration: 'approval' | 'disabled' }) {
  const { signIn } = useAuth();
  const { busy, error, run } = useSubmit();
  const [userName, setUserName] = useState('');
  const [password, setPassword] = useState('');
  const [signingUp, setSigningUp] = useState(false);

  if (signingUp) return <SignUpPage onBack={() => setSigningUp(false)} />;

  return (
    <AuthLayout
      title="Sign in"
      submitLabel="Sign in"
      busy={busy}
      error={error}
      onSubmit={() => void run(() => signIn(userName.trim(), password))}
      footer={
        registration === 'approval' && (
          <p>
            No account?{' '}
            <button type="button" className="text-accent hover:underline" onClick={() => setSigningUp(true)}>
              Sign up
            </button>
          </p>
        )
      }
    >
      <Field label="User name" name="user_name" value={userName} onChange={setUserName} autoComplete="username" pattern={USER_NAME_PATTERN} />
      <Field label="Password" name="password" type="password" value={password} onChange={setPassword} autoComplete="current-password" maxLength={256} />
    </AuthLayout>
  );
}
