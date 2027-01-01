import { useT, type MessageKey } from '../i18n/index.ts';

const GOOD = new Set(['reachable', 'recording', 'capturing', 'running', 'ready', 'ok']);

/** Shown labels for the state words the hub sends; other words are shown as they are. */
const LABEL: Partial<Record<string, MessageKey>> = {
  reachable: 'status.reachable',
  recording: 'status.recording',
  capturing: 'status.capturing',
  running: 'status.running',
  ready: 'status.ready',
  ok: 'status.ok',
  'not ready': 'status.notReady',
  unreachable: 'status.unreachable',
  refused: 'status.refused',
  stalled: 'status.stalled',
  stopped: 'status.stopped',
  unknown: 'status.unknown',
  stale: 'status.stale',
  offline: 'status.offline',
  caching: 'status.caching',
  spooling: 'status.spooling',
  off: 'status.off',
  unavailable: 'status.unavailable',
  degraded: 'status.degraded',
  disabled: 'status.disabled',
};

export function StatusBadge({ value }: { value: string }) {
  const t = useT();
  const ok = GOOD.has(value);
  const text = value.replaceAll('_', ' ');
  return (
    <span className={`inline-flex items-center gap-1 text-xs ${ok ? 'text-ok' : 'text-danger'}`}>
      <span aria-hidden="true" className={`h-2 w-2 rounded-full ${ok ? 'bg-ok' : 'bg-danger'}`} />
      {LABEL[text] ? t(LABEL[text]) : text}
    </span>
  );
}

export function ReserveBar({ free, reserve }: { free: number; reserve: number }) {
  const t = useT();
  // The bar shows free space against the reserve line: full means twice the reserve or more.
  const pct = reserve > 0 ? Math.min(100, Math.round((free / (reserve * 2)) * 100)) : 100;
  const low = free < reserve;
  return (
    <div
      role="meter"
      aria-label={t('reserve.freeAria')}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
      className="h-2 w-full overflow-hidden rounded-control bg-panel2"
    >
      <div className={`h-full ${low ? 'bg-danger' : 'bg-ok'}`} style={{ width: `${pct}%` }} />
    </div>
  );
}
