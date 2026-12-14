import { useState } from 'react';
import { listCameras } from '../../api/client.ts';
import type { UserNotifySettings } from '../../api/types.ts';
import { Card } from '../../components/ResourceView.tsx';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';
import { NotifyControls } from '../../components/NotifyMenu.tsx';
import { toWrite } from '../../lib/notify/settings.ts';
import { useNotify } from '../../notify.tsx';

export function NotificationsSettings() {
  const t = useT();
  const n = useNotify();
  return (
    <div className="space-y-3">
      <Card title={t('notify.title')}>
        <NotifyControls />
        <p className="mt-3 text-xs text-muted">{t('notify.pageOpenNote')}</p>
      </Card>
      {n.prefs.status === 'ready' && <NotifyDelivery doc={n.prefs.doc} />}
      <Card title={t('settings.ntfy.title')}>
        <p className="text-muted">{t('notify.ntfyLater')}</p>
      </Card>
    </div>
  );
}
const browserZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

/** Camera filter, quiet hours and in-page messages: saved together. */
export function NotifyDelivery({ doc }: { doc: UserNotifySettings }) {
  const t = useT();
  const n = useNotify();
  const cameras = useResource(listCameras);
  const [draft, setDraft] = useState(() => toWrite(doc));
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'failed'>('idle');
  const quiet = draft.quiet_hours;

  function edit(change: Partial<typeof draft>) {
    setDraft((d) => ({ ...d, ...change }));
    setState('idle');
  }

  function toggleCamera(id: string, on: boolean) {
    const ids = on ? [...draft.camera_ids, id] : draft.camera_ids.filter((x) => x !== id);
    edit({ camera_ids: ids });
  }

  async function save() {
    setState('saving');
    try {
      // Categories are saved as they change; a write without them leaves them as stored.
      const write = { ...draft };
      delete write.categories;
      await n.save(write);
      setState('saved');
    } catch {
      setState('failed');
    }
  }

  return (
    <Card title={t('notify.delivery')}>
      <div className="space-y-4">
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">{t('notify.cameras')}</legend>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={draft.camera_ids.length === 0} onChange={(e) => e.target.checked && edit({ camera_ids: [] })} />
            {t('notify.allCameras')}
          </label>
          {cameras.status === 'ready' &&
            cameras.data.map((c) => (
              <label key={c.id} className="flex items-center gap-2 pl-5">
                <input type="checkbox" checked={draft.camera_ids.includes(c.id)} onChange={(e) => toggleCamera(c.id, e.target.checked)} />
                {c.name}
              </label>
            ))}
        </fieldset>
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">{t('notify.quiet')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={quiet.enabled}
              onChange={(e) => edit({ quiet_hours: { ...quiet, enabled: e.target.checked, timezone: quiet.enabled ? quiet.timezone : browserZone() } })}
            />
            {t('notify.quietOn')}
          </label>
          <div className="flex flex-wrap items-center gap-2 pl-5">
            <label className="flex items-center gap-1">
              {t('notify.quietFrom')}
              <input type="time" className="field !w-auto" value={quiet.start} disabled={!quiet.enabled} onChange={(e) => edit({ quiet_hours: { ...quiet, start: e.target.value } })} />
            </label>
            <label className="flex items-center gap-1">
              {t('notify.quietTo')}
              <input type="time" className="field !w-auto" value={quiet.end} disabled={!quiet.enabled} onChange={(e) => edit({ quiet_hours: { ...quiet, end: e.target.value } })} />
            </label>
            <span className="text-xs text-muted">{t('notify.quietZone', { zone: quiet.timezone })}</span>
          </div>
        </fieldset>
        <label className="flex items-start gap-2">
          <input type="checkbox" className="mt-1" checked={draft.browser.toast} onChange={(e) => edit({ browser: { ...draft.browser, toast: e.target.checked } })} />
          <span>
            {t('notify.toast')}
            <span className="block text-xs text-muted">{t('notify.toastHint')}</span>
          </span>
        </label>
        <div className="flex items-center gap-3">
          <button type="button" className="btn btn-primary" disabled={state === 'saving'} onClick={() => void save()}>
            {t('notify.save')}
          </button>
          {state === 'saved' && <span role="status" className="text-xs text-muted">{t('notify.saved')}</span>}
          {state === 'failed' && <span role="alert" className="text-xs text-danger">{t('notify.saveFailed')}</span>}
        </div>
      </div>
    </Card>
  );
}
