export function Brand() {
  return (
    <span className="inline-flex items-center gap-2 font-semibold tracking-tight">
      <svg width="20" height="20" viewBox="0 0 32 32" aria-hidden="true">
        <circle cx="16" cy="16" r="9" fill="none" stroke="var(--accent)" strokeWidth="3.5" />
        <circle cx="16" cy="16" r="3" fill="var(--accent)" />
      </svg>
      Watchpost
    </span>
  );
}
