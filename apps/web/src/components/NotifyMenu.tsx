import { useEffect, useId, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useT, type MessageKey } from '../i18n/index.ts';
import { CATEGORIES, type Category } from '../lib/notify/rules.ts';
import type { TurnOnResult } from '../lib/notify/device.ts';
import { useNotify } from '../notify.tsx';
import { Icon } from './Icon.tsx';

const ICON = { on: 'bell', off: 'bell-off', blocked: 'bell-off', unsupported: 'bell-off' } as const;

const STATUS: Record<'on' | 'off' | 'blocked' | 'unsupported', MessageKey> = {
  on: 'notify.status.on',
  off: 'notify.status.off',
  blocked: 'notify.status.blocked',
  unsupported: 'notify.status.unsupported',
};

const RESULT: Partial<Record<TurnOnResult, MessageKey>> = {
  denied: 'notify.result.denied',
  dismissed: 'notify.result.dismissed',
  unsupported: 'notify.status.unsupported',
};

/** The device switch and the category list, shared by the header menu and the settings page. */
export function NotifyControls({ compact = false }: { compact?: boolean }) {
  const t = useT();
  const n = useNotify();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<MessageKey | null>(null);
  const [failed, setFailed] = useState(false);
  const switchId = useId();

  async function toggle() {
    setMessage(null);
    if (n.device === 'on' || n.device === 'blocked') {
      n.turnOff();
      return;
    }
    setBusy(true);
    try {
      const result = await n.turnOn();
      setMessage(RESULT[result] ?? null);
    } finally {
      setBusy(false);
    }
  }

  async function choose(key: Category, on: boolean) {
    setFailed(false);
    try {
      await n.setCategory(key, on);
    } catch {
      setFailed(true);
    }
  }

  async function test() {
    setMessage((await n.test()) ? null : 'notify.result.testFailed');
  }

  const editable = n.prefs.status === 'ready';
  const shown = CATEGORIES.filter((c) => !c.adminOnly || n.isAdmin);
  const on = n.device === 'on' || n.device === 'blocked';

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <label htmlFor={switchId} className="font-medium">{t('notify.deviceSwitch')}</label>
        <input
          id={switchId}
          type="checkbox"
          role="switch"
          className="mt-1 h-4 w-4"
          checked={on}
          disabled={busy || n.device === 'unsupported'}
          onChange={() => void toggle()}
        />
      </div>
      <p className={`text-xs ${n.device === 'blocked' ? 'text-danger' : 'text-muted'}`}>{t(STATUS[n.device])}</p>
      {message && <p role="alert" className="text-xs text-danger">{t(message)}</p>}
      <fieldset className="space-y-2" disabled={!editable}>
        <legend className="text-xs font-medium uppercase tracking-wide text-muted">{t('notify.categories')}</legend>
        {shown.map((c) => (
          <label key={c.key} className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={n.categories[c.key]} onChange={(e) => void choose(c.key, e.target.checked)} />
            <span>
              {t(c.labelKey)}
              {!compact && <span className="block text-xs text-muted">{t(c.hintKey)}</span>}
            </span>
          </label>
        ))}
      </fieldset>
      {n.prefs.status === 'unavailable' && <p className="text-xs text-muted">{t('notify.prefsUnavailable')}</p>}
      {failed && <p role="alert" className="text-xs text-danger">{t('notify.saveFailed')}</p>}
      {n.device === 'on' && (
        <button type="button" className="btn" onClick={() => void test()}>{t('notify.test')}</button>
      )}
    </div>
  );
}

/** The bell in the header: shows the device state and opens the quick settings. */
export function NotifyMenu() {
  const t = useT();
  const n = useNotify();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const label = t('notify.bell', { state: t(STATUS[n.device]) });
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        className={`btn !px-2 ${n.device === 'on' ? 'text-accent' : ''} ${n.device === 'blocked' ? 'text-danger' : ''}`}
        aria-label={label}
        title={label}
        aria-expanded={open}
        aria-controls={panelId}
        data-notify={n.device}
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name={ICON[n.device]} />
      </button>
      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label={t('notify.title')}
          className="absolute right-0 top-10 z-30 w-72 max-w-[calc(100vw-1.5rem)] rounded-md border border-line bg-panel p-3 text-sm shadow-lg"
        >
          <p className="mb-2 font-medium">{t('notify.title')}</p>
          <NotifyControls compact />
          <Link to="/settings/notifications" className="mt-3 block text-accent hover:underline" onClick={() => setOpen(false)}>
            {t('notify.more')}
          </Link>
        </div>
      )}
    </div>
  );
}
