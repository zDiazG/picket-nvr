import { useState } from 'react';
import { getLivePools, getLiveSettings, putLiveSettings } from '../../api/client.ts';
import type { LivePool, LiveSettings as LiveSettingsValue } from '../../api/types.ts';
import type { MessageKey } from '../../i18n/index.ts';
import { Card, ResourceView } from '../../components/ResourceView.tsx';
import { formatDateTime } from '../../lib/format.ts';
import { useResource } from '../../lib/resource.ts';
import { useT } from '../../i18n/index.ts';

const PRESETS = [3600, 10800, 21600, 28800, 43200] as const;
const STATE_KEYS: Record<LivePool['sd_state'], MessageKey> = {
  idle: 'settings.live.state.idle',
  starting: 'settings.live.state.starting',
  ready: 'settings.live.state.ready',
  unavailable: 'settings.live.state.unavailable',
};

function PoolState({ value }: { value: LivePool['sd_state'] }) {
  const t = useT();
  return <span>{t(STATE_KEYS[value])}</span>;
}

export function LiveSettings() {
  const t = useT();
  const settings = useResource(getLiveSettings);
  const pools = useResource(getLivePools);
  const [saved, setSaved] = useState<LiveSettingsValue | null>(null);
  const [draft, setDraft] = useState<number | null>(null);
  const [custom, setCustom] = useState('');
  const [customMode, setCustomMode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function save(value: number) {
    if (!(value === 0 || (Number.isInteger(value) && value >= 300 && value <= 604800))) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const next = await putLiveSettings({ hd_idle_seconds: value });
      setSaved(next);
      setDraft(null);
      setCustomMode(false);
      setNotice(t('settings.live.saved'));
      pools.reload(); // the new idle time moves every HD deadline in the table
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  }

  const renderPools = (list: LivePool[]) => list.length === 0 ? (
    <p className="text-muted">{t('settings.live.noPools')}</p>
  ) : (
    <div className="overflow-x-auto rounded-card border border-line bg-panel">
      <table className="w-full text-left table-stack">
        <caption className="sr-only">{t('settings.live.poolStatus')}</caption>
        <thead className="text-xs uppercase text-muted">
          <tr>
            <th className="p-2">{t('settings.live.camera')}</th>
            <th className="p-2">{t('settings.live.sd')}</th>
            <th className="p-2">{t('settings.live.viewers')}</th>
            <th className="p-2">{t('settings.live.hd')}</th>
            <th className="p-2">{t('settings.live.viewers')}</th>
            <th className="p-2">{t('settings.live.lastViewer')}</th>
            <th className="p-2">{t('settings.live.idleDeadline')}</th>
          </tr>
        </thead>
        <tbody>
          {list.map((pool) => (
            <tr key={pool.camera_id} className="border-t border-line">
              <td data-label={t('settings.live.camera')} className="p-2 font-medium">{pool.camera_id}</td>
              <td data-label={t('settings.live.sd')} className="p-2"><PoolState value={pool.sd_state} /></td>
              <td data-label={t('settings.live.viewers')} className="p-2">{pool.sd_viewers}</td>
              <td data-label={t('settings.live.hd')} className="p-2"><PoolState value={pool.hd_state} /></td>
              <td data-label={t('settings.live.viewers')} className="p-2">{pool.hd_viewers}</td>
              <td data-label={t('settings.live.lastViewer')} className="p-2">{formatDateTime(pool.hd_last_viewer_utc)}</td>
              <td data-label={t('settings.live.idleDeadline')} className="p-2">{formatDateTime(pool.hd_idle_deadline_utc)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );

  return (
    <div className="stack-3">
      <Card title={t('settings.live.title')}>
        <ResourceView resource={settings} title={t('settings.live.title')} what={t('settings.live.what')}>
          {(value) => {
            const current = draft ?? saved?.hd_idle_seconds ?? value.hd_idle_seconds;
            const selected = customMode || (!PRESETS.includes(current as (typeof PRESETS)[number]) && current !== 0) ? 'custom' : String(current);
            const customValid = /^\d+$/.test(custom) && Number(custom) >= 300 && Number(custom) <= 604800;
            return (
              <div className="stack-2">
                <label className="flex flex-wrap items-center gap-2">
                  {t('settings.live.idle')}
                  <select
                    className="field"
                    aria-label={t('settings.live.idle')}
                    disabled={busy}
                    value={selected}
                    onChange={(event) => {
                      if (event.target.value === 'custom') {
                        setCustomMode(true);
                        setDraft(current);
                        setCustom(String(current >= 300 ? current : 10800));
                      } else {
                        const next = Number(event.target.value);
                        setCustomMode(false);
                        setDraft(next);
                      }
                    }}
                  >
                    {PRESETS.map((seconds) => <option key={seconds} value={seconds}>{t('settings.live.hours', { hours: seconds / 3600 })}</option>)}
                    <option value="0">{t('settings.live.never')}</option>
                    <option value="custom">{t('settings.live.custom')}</option>
                  </select>
                </label>
                {selected === 'custom' && (
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="grid gap-1 text-sm">
                      {t('settings.live.customSeconds')}
                      <input
                        className="field w-48"
                        aria-label={t('settings.live.customSeconds')}
                        type="number"
                        min={300}
                        max={604800}
                        step={1}
                        value={custom}
                        disabled={busy}
                        onChange={(event) => setCustom(event.target.value)}
                      />
                    </label>
                  </div>
                )}
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy || (selected === 'custom' ? !customValid : !(current === 0 || (Number.isInteger(current) && current >= 300 && current <= 604800)))}
                  onClick={() => void save(selected === 'custom' ? Number(custom) : current)}
                >
                  {t('settings.live.save')}
                </button>
                <p className="text-xs text-muted">{t('settings.live.idleHint')}</p>
                {error && <p role="alert" className="text-danger">{error}</p>}
                {notice && <p role="status" className="text-ok">{notice}</p>}
              </div>
            );
          }}
        </ResourceView>
      </Card>
      <Card title={t('settings.live.poolStatus')}>
        <ResourceView resource={pools} title={t('settings.live.poolStatus')} what={t('settings.live.what')}>
          {(value) => renderPools(value.pools)}
        </ResourceView>
      </Card>
    </div>
  );
}
