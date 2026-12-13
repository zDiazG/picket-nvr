import type { CameraCredentials } from '../api/types.ts';
import { useT } from '../i18n/index.ts';

/** A login typed in the form, or the choice to reuse another camera's login. Kept in memory only. */
export interface LoginInput {
  source: 'enter' | 'reuse';
  username: string;
  password: string;
  reuseId: string;
}
export const EMPTY_LOGIN: LoginInput = { source: 'enter', username: '', password: '', reuseId: '' };

export function loginReady(v: LoginInput): boolean {
  return v.source === 'enter' ? v.username.trim() !== '' && v.password !== '' : v.reuseId !== '';
}

export function loginBody(v: LoginInput): CameraCredentials {
  return v.source === 'enter' ? { username: v.username.trim(), password: v.password } : { use_login_of: v.reuseId };
}

/** The login inputs: a new user name and password, or the login of another camera. The password is never shown stored. */
export function LoginFields({ name, value, onChange, others }: { name: string; value: LoginInput; onChange: (next: LoginInput) => void; others: readonly { id: string; name: string }[] }) {
  const tr = useT();
  const set = (change: Partial<LoginInput>) => onChange({ ...value, ...change });
  return (
    <>
      <fieldset className="space-y-1">
        <legend className="sr-only">{tr('camera.login.sourceLegend')}</legend>
        <label className="flex items-center gap-2">
          <input type="radio" name={name} checked={value.source === 'enter'} onChange={() => set({ source: 'enter' })} />
          {tr('camera.login.enter')}
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" name={name} checked={value.source === 'reuse'} onChange={() => set({ source: 'reuse' })} />
          {tr('camera.login.reuse')}
        </label>
      </fieldset>
      {value.source === 'enter' ? (
        <>
          <label className="block space-y-1">
            <span className="text-muted">{tr('camera.login.user')}</span>
            <input className="field" value={value.username} onChange={(e) => set({ username: e.target.value })} autoComplete="off" />
          </label>
          <label className="block space-y-1">
            <span className="text-muted">{tr('camera.login.password')}</span>
            <input className="field" type="password" value={value.password} onChange={(e) => set({ password: e.target.value })} autoComplete="new-password" />
          </label>
        </>
      ) : (
        <label className="block space-y-1">
          <span className="text-muted">{tr('camera.login.camera')}</span>
          <select className="field" value={value.reuseId} onChange={(e) => set({ reuseId: e.target.value })}>
            <option value="">{tr('camera.login.choose')}</option>
            {others.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </label>
      )}
    </>
  );
}
