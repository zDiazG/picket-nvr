import { useState } from 'react';
import { describeAuthError } from '../AuthForm.tsx';
import { Card } from '../../components/ResourceView.tsx';
import { LOCALES, useT, type Locale } from '../../i18n/index.ts';
import { useMotion } from '../../motion.tsx';

/** The option that clears the user's choice, so the instance default applies again. */
const FOLLOW_INSTANCE = '';

/** The signed-in user's language. It is saved to the account, so it follows the user to other browsers. */
export function LanguageSetting() {
  const t = useT();
  const { userLanguage, saveUserLanguage } = useMotion();
  const [error, setError] = useState<string | null>(null);
  const choose = async (value: string) => {
    setError(null);
    try {
      await saveUserLanguage(value === FOLLOW_INSTANCE ? null : (value as Locale));
    } catch (err) {
      setError(describeAuthError(err));
    }
  };
  return (
    <Card title={t('settings.language.title')}>
      <label className="flex items-center gap-2">
        <span className="sr-only">{t('settings.language.label')}</span>
        <select
          className="field !w-auto"
          value={userLanguage ?? FOLLOW_INSTANCE}
          onChange={(e) => void choose(e.target.value)}
          aria-label={t('settings.language.label')}
        >
          <option value={FOLLOW_INSTANCE}>{t('settings.language.instance')}</option>
          {LOCALES.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">{t('settings.language.hint')}</p>
      {error && <p role="alert" className="text-danger">{error}</p>}
    </Card>
  );
}

/** The instance default language, for users who have not chosen one. An admin sets it; others see nothing here. */
export function InstanceLanguageSetting() {
  const t = useT();
  const { isAdmin, instanceLanguage, saveInstanceLanguage } = useMotion();
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return null;
  const choose = async (value: string) => {
    setError(null);
    try {
      await saveInstanceLanguage(value === FOLLOW_INSTANCE ? null : (value as Locale));
    } catch (err) {
      setError(describeAuthError(err));
    }
  };
  return (
    <Card title={t('settings.instanceLanguage.title')}>
      <label className="flex flex-wrap items-center gap-2">
        <span className="w-40 text-muted">{t('settings.instanceLanguage.label')}</span>
        <select
          className="field !w-auto"
          value={instanceLanguage ?? FOLLOW_INSTANCE}
          onChange={(e) => void choose(e.target.value)}
          aria-label={t('settings.instanceLanguage.label')}
        >
          <option value={FOLLOW_INSTANCE}>{t('settings.instanceLanguage.browser')}</option>
          {LOCALES.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">{t('settings.instanceLanguage.hint')}</p>
      {error && <p role="alert" className="text-danger">{error}</p>}
    </Card>
  );
}
