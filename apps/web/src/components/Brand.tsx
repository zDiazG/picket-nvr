export function Brand() {
  return (
    <span className="inline-flex items-center gap-2 font-semibold tracking-tight">
      <svg width="20" height="20" viewBox="0 0 32 32" aria-hidden="true">
        <g fill="var(--accent)">
          <rect x="7" y="9" width="3" height="16" rx="1.5" />
          <rect x="14.5" y="9" width="3" height="16" rx="1.5" />
          <rect x="22" y="9" width="3" height="16" rx="1.5" />
        </g>
        <rect x="5" y="13" width="22" height="2.5" rx="1.25" fill="var(--accent)" opacity="0.6" />
      </svg>
      Picket
    </span>
  );
}
