import { AvatarPicker } from '../../components/AvatarPicker.tsx';
import { ChangePasswordForm } from '../ChangePasswordPage.tsx';
import { Card } from '../../components/ResourceView.tsx';
import { useT } from '../../i18n/index.ts';

export function AccountSettings() {
  const t = useT();
  return (
    <div className="max-w-md stack-3">
      <Card title={t('avatar.title')}>
        <AvatarPicker />
      </Card>
      <Card title={t('settings.changePassword')}>
        <ChangePasswordForm />
      </Card>
    </div>
  );
}
