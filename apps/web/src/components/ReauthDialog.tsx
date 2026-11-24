import { useEffect, useRef, useState, type FormEvent } from 'react';
import { HubError, reauth, setReauthHandler } from '../api/client.ts';
import { describeAuthError } from '../pages/AuthForm.tsx';
import { t, useT } from '../i18n/index.ts';

/**
 * Admin changes need a recent sign-in. When the hub refuses one with
 * recent_sign_in_required, the client calls the handler registered here; this dialog
 * asks for the password, confirms it with POST /session/reauth and the client repeats
 * the refused request once.
 */
export function ReauthDialog() {
  const tr = useT();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const resolver = useRef<((ok: boolean) => void) | null>(null);
  const pending = useRef<Promise<boolean> | null>(null);

  useEffect(() => {
    setReauthHandler(() => {
      // Several refused requests at once share one dialog.
      if (pending.current) return pending.current;
      pending.current = new Promise<boolean>((resolve) => {
        resolver.current = resolve;
      });
      setPassword('');
      setError(null);
      setOpen(true);
      return pending.current;
    });
    return () => setReauthHandler(null);
  }, []);

  function finish(ok: boolean) {
    resolver.current?.(ok);
    resolver.current = null;
    pending.current = null;
    setPassword('');
    setOpen(false);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await reauth(password);
      setBusy(false);
      finish(true);
    } catch (err) {
      setBusy(false);
      setError(err instanceof HubError && err.status === 401 ? t('reauth.wrong') : describeAuthError(err));
    }
  }

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby="reauth-title"
        onSubmit={submit}
        onKeyDown={(e) => e.key === 'Escape' && finish(false)}
        className="w-full max-w-sm space-y-3 rounded-lg border border-line bg-panel p-5"
      >
        <h2 id="reauth-title" className="text-base font-semibold">{tr('reauth.title')}</h2>
        <p className="text-muted">{tr('reauth.body')}</p>
        <label className="block space-y-1">
          <span className="text-muted">{tr('field.password')}</span>
          <input
            className="field"
            type="password"
            name="password"
            autoComplete="current-password"
            required
            maxLength={256}
            autoFocus
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && <p role="alert" className="text-danger">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn" onClick={() => finish(false)}>{tr('common.cancel')}</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? tr('common.pleaseWait') : tr('reauth.confirm')}</button>
        </div>
      </form>
    </div>
  );
}
