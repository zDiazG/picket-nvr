import { getAbout } from '../../api/client.ts';
import { useAuth } from '../../auth.tsx';
import { Card, ResourceView } from '../../components/ResourceView.tsx';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';
import { ROLE, labelFor } from '../../i18n/labels.ts';
import { InstanceTimeSettings } from '../InstanceTimeSettings.tsx';
import { InstanceLanguageSetting } from './LanguageSettings.tsx';

export function GeneralSettings() {
  const t = useT();
  const { state } = useAuth();
  const about = useResource(getAbout);
  const me = state.status === 'ready' ? state.me : null;
  return (
    <div className="space-y-3">
      <Card title={t('settings.section.account')}>
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
          <dt className="text-muted">{t('settings.user')}</dt><dd>{me?.display_name ?? me?.user_name}</dd>
          <dt className="text-muted">{t('settings.roles')}</dt><dd>{me?.roles.map((r) => labelFor(t, ROLE, r)).join(', ')}</dd>
          <dt className="text-muted">{t('settings.oneTimeCode')}</dt><dd>{me?.totp_enabled ? t('common.on') : t('common.off')}</dd>
        </dl>
      </Card>
      <InstanceTimeSettings />
      <InstanceLanguageSetting />
      <Card title={t('settings.about')}>
        <ResourceView resource={about} title={t('settings.versionInfo')} what={t('settings.versionWhat')}>
          {(a) => (
            <p>
              {a.name} {a.version}
              {a.commit ? ` (${a.commit.slice(0, 7)})` : ''}. {t('settings.license', { license: a.license })}{' '}
              <a className="text-accent hover:underline" href={a.source_url} rel="noreferrer">{t('settings.source')}</a>
            </p>
          )}
        </ResourceView>
      </Card>
    </div>
  );
}
