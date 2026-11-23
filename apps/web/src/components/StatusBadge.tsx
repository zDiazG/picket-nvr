const GOOD = new Set(['reachable', 'recording', 'capturing', 'running', 'ready', 'ok']);

export function StatusBadge({ value }: { value: string }) {
  const ok = GOOD.has(value);
  return (
    <span className={`inline-flex items-center gap-1 text-xs ${ok ? 'text-ok' : 'text-danger'}`}>
      <span aria-hidden="true" className={`h-2 w-2 rounded-full ${ok ? 'bg-ok' : 'bg-danger'}`} />
      {value.replaceAll('_', ' ')}
    </span>
  );
}

export function ReserveBar({ free, reserve }: { free: number; reserve: number }) {
  // The bar shows free space against the reserve line: full means twice the reserve or more.
  const pct = reserve > 0 ? Math.min(100, Math.round((free / (reserve * 2)) * 100)) : 100;
  const low = free < reserve;
  return (
    <div
      role="meter"
      aria-label="Free space against the reserve"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
      className="h-2 w-full overflow-hidden rounded bg-panel2"
    >
      <div className={`h-full ${low ? 'bg-danger' : 'bg-ok'}`} style={{ width: `${pct}%` }} />
    </div>
  );
}
