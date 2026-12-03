import type { UserNotifySettings, UserNotifySettingsWrite } from '../../api/types.ts';

/** The stored settings as a write: the delivery status and the ntfy server are read-only. */
export function toWrite(doc: UserNotifySettings): UserNotifySettingsWrite {
  return {
    ntfy: { enabled: doc.ntfy.enabled, thumbnails: doc.ntfy.thumbnails },
    browser: { toast: doc.browser.toast, thumbnails: doc.browser.thumbnails },
    categories: { ...doc.categories },
    camera_ids: [...doc.camera_ids],
    labels: [...doc.labels],
    zones: [...doc.zones],
    quiet_hours: { ...doc.quiet_hours },
  };
}
