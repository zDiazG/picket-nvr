import { useState } from 'react';
import { getRegistration, putRegistration } from '../../api/client.ts';
import type { Registration } from '../../api/types.ts';
import { describeAuthError } from '../AuthForm.tsx';
import { Card, ResourceView } from '../../components/ResourceView.tsx';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';

export function SignUpSettings() {
  const t = useT();
  const setting = useResource(getRegistration);
  const [saved, setSaved] = useState<Registration | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function choose(value: Registration) {
    setBusy(true);
    setError(null);
    try {
      setSaved((await putRegistration({ registration: value })).registration);
    } catch (err) {
      setError(describeAuthError(err));
    }
    setBusy(false);
  }

  return (
    <Card title={t('settings.section.signUp')}>
      <ResourceView resource={setting} title={t('settings.signUpSetting')} what={t('settings.signUpWhat')}>
        {(s) => {
          const value = saved ?? s.registration;
          return (
            <div className="space-y-2">
              <fieldset className="space-y-2" disabled={busy}>
                <legend className="sr-only">{t('settings.section.signUp')}</legend>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'approval'} onChange={() => void choose('approval')} />
                  <span>{t('settings.signUp.approval')}</span>
                </label>
                <label className="flex items-start gap-2">
                  <input type="radio" name="registration" checked={value === 'disabled'} onChange={() => void choose('disabled')} />
                  <span>{t('settings.signUp.disabled')}</span>
                </label>
              </fieldset>
              {error && <p role="alert" className="text-danger">{error}</p>}
            </div>
          );
        }}
      </ResourceView>
    </Card>
  );
}
