import { useId, useState, type FormEvent, type ReactNode } from 'react';
import { HubError } from '../api/client.ts';
import { Brand } from '../components/Brand.tsx';
import { t, useT } from '../i18n/index.ts';
import { describeHubError } from '../lib/errors.ts';

/** NewUserName in the contract: 3 to 32 characters, lowercase. */
export const NEW_USER_NAME_PATTERN = '[a-z0-9][a-z0-9._\\-]{2,31}';
/** UserName for sign-in also accepts older, longer names. */
export const USER_NAME_PATTERN = '[a-z0-9][a-z0-9._\\-]{0,63}';
export const MIN_NEW_PASSWORD = 12;

/** Plain-language text for the hub's account error codes. */
export function describeAuthError(err: unknown): string {
  if (!(err instanceof HubError)) return t('auth.err.unreachable');
  switch (err.code) {
    case 'setup_token_invalid':
      return t('auth.err.setupTokenInvalid');
    case 'setup_complete':
      return t('auth.err.setupComplete');
    case 'registration_disabled':
      return t('auth.err.registrationDisabled');
    case 'password_too_common':
      return t('auth.err.passwordTooCommon');
    case 'user_name_taken':
      return t('auth.err.userNameTaken');
    case 'email_taken':
      return t('auth.err.emailTaken');
    case 'last_admin':
      return t('auth.err.lastAdmin');
    case 'user_pending':
    case 'not_pending':
      return t('auth.err.userNotPending');
    case 'unknown_camera':
      return t('auth.err.unknownCamera');
    case 'unsupported_action':
      return t('auth.err.unsupportedAction');
    case 'recent_sign_in_required':
      return t('auth.err.recentSignInRequired');
  }
  if (err.status === 401) return t('auth.err.unauthorized');
  if (err.status === 429) {
    return err.retryAfter ? t('auth.err.rateLimitedFor', { seconds: err.retryAfter }) : t('auth.err.rateLimited');
  }
  return describeHubError(err);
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
  const t = useT();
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
            {busy ? t('common.pleaseWait') : submitLabel}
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
