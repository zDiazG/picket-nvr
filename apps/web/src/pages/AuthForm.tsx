import { useId, useState, type FormEvent, type ReactNode } from 'react';
import { HubError } from '../api/client.ts';
import { Brand } from '../components/Brand.tsx';

/** NewUserName in the contract: 3 to 32 characters, lowercase. */
export const NEW_USER_NAME_PATTERN = '[a-z0-9][a-z0-9._\\-]{2,31}';
/** UserName for sign-in also accepts older, longer names. */
export const USER_NAME_PATTERN = '[a-z0-9][a-z0-9._\\-]{0,63}';
export const MIN_NEW_PASSWORD = 12;

/** Plain-language text for the hub's account error codes. */
export function describeAuthError(err: unknown): string {
  if (!(err instanceof HubError)) return 'The hub cannot be reached.';
  switch (err.code) {
    case 'setup_token_invalid':
      return 'The setup token is not accepted. Copy it again from the token file the hub names in its log.';
    case 'setup_complete':
      return 'Setup is already done. Sign in instead.';
    case 'registration_disabled':
      return 'Sign-up is turned off on this hub. Ask an admin for an account.';
    case 'password_too_common':
      return 'This password is too common. Choose a longer or less usual one.';
    case 'user_name_taken':
      return 'Another account already uses this user name.';
    case 'email_taken':
      return 'Another account already uses this e-mail address.';
    case 'last_admin':
      return 'This is the last active admin. Make another account an admin first.';
    case 'user_pending':
    case 'not_pending':
      return 'This account is no longer waiting for approval. Reload the list.';
    case 'unknown_camera':
      return 'One of the chosen cameras no longer exists. Reload and try again.';
    case 'unsupported_action':
      return 'The hub does not support one of the chosen permissions.';
    case 'recent_sign_in_required':
      return 'Confirm your password to do this.';
  }
  if (err.status === 401) return 'User name or password not accepted.';
  if (err.status === 429) return `Too many attempts. Try again${err.retryAfter ? ` in ${err.retryAfter} s` : ' later'}.`;
  return err.message;
}

/** Runs an async submit with busy and error state. */
export function useSubmit() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(fn: () => Promise<void>): Promise<boolean> {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setBusy(false);
      return true;
    } catch (err) {
      setError(describeAuthError(err));
      setBusy(false);
      return false;
    }
  }
  return { busy, error, run };
}

interface FieldProps {
  label: string;
  name: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  autoComplete?: string;
  required?: boolean;
  pattern?: string;
  minLength?: number;
  maxLength?: number;
  hint?: string;
}

export function Field({ label, name, value, onChange, type = 'text', required = true, hint, ...rest }: FieldProps) {
  const hintId = useId();
  const lower = type === 'email' || (type === 'text' && (name === 'user_name' || name === 'setup_token'));
  return (
    <div className="space-y-1">
      <label className="block space-y-1">
        <span className="text-muted">{label}</span>
        <input
          className="field"
          name={name}
          type={type}
          required={required}
          autoCapitalize={lower ? 'none' : undefined}
          spellCheck={lower ? false : undefined}
          aria-describedby={hint ? hintId : undefined}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          {...rest}
        />
      </label>
      {hint && <p id={hintId} className="text-xs text-muted">{hint}</p>}
    </div>
  );
}

interface LayoutProps {
  title: string;
  intro?: ReactNode;
  submitLabel: string;
  busy: boolean;
  error: string | null;
  onSubmit: () => void;
  children: ReactNode;
  footer?: ReactNode;
}

/** Centered card used by setup, sign-in, sign-up and the forced password change. */
export function AuthLayout({ title, intro, submitLabel, busy, error, onSubmit, children, footer }: LayoutProps) {
  function submit(e: FormEvent) {
    e.preventDefault();
    onSubmit();
  }
  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-8">
      <div className="w-full max-w-sm space-y-3">
        <form onSubmit={submit} className="space-y-4 rounded-lg border border-line bg-panel p-5" aria-labelledby="auth-title">
          <div className="text-lg">
            <Brand />
          </div>
          <h1 id="auth-title" className="text-base font-semibold">
            {title}
          </h1>
          {intro && <div className="text-muted">{intro}</div>}
          {children}
          {error && (
            <p role="alert" className="text-danger">
              {error}
            </p>
          )}
          <button type="submit" className="btn btn-primary w-full" disabled={busy}>
            {busy ? 'Please wait' : submitLabel}
          </button>
        </form>
        {footer && <div className="text-center text-muted">{footer}</div>}
      </div>
    </main>
  );
}

/** Shown in place of a form once it has done its job (sign-up sent). */
export function AuthMessage({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="flex min-h-screen items-center justify-center px-4 py-8">
      <section className="w-full max-w-sm space-y-4 rounded-lg border border-line bg-panel p-5" aria-labelledby="auth-title">
        <div className="text-lg">
          <Brand />
        </div>
        <h1 id="auth-title" className="text-base font-semibold">
          {title}
        </h1>
        {children}
      </section>
    </main>
  );
}
