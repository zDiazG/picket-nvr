import type { SelectHTMLAttributes } from 'react';

/** A small select: no wide native arrow, a thin chevron instead, and where the browser supports it the width of the chosen option, so there is no empty gap before the arrow. */
export function MiniSelect({ className = '', ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <span className="relative inline-flex items-center">
      <select {...props} className={`field !w-auto !min-h-7 field-sizing-content appearance-none !pl-1.5 !pr-4 text-sm ${className}`} />
      <svg aria-hidden="true" viewBox="0 0 24 24" width="10" height="10" className="pointer-events-none absolute right-1 text-muted" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
        <path d="M6 9l6 6 6-6" />
      </svg>
    </span>
  );
}
