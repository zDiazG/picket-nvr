import type { SelectHTMLAttributes } from 'react';
import { Icon } from './Icon.tsx';

/** A small select: no wide native arrow, a thin chevron instead, and where the browser supports it the width of the chosen option, so there is no empty gap before the arrow. */
export function MiniSelect({ className = '', ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <span className="relative inline-flex items-center">
      <select {...props} className={`field hit !w-auto field-sm field-sizing-content appearance-none !pl-1.5 !pr-4 text-sm ${className}`} />
      <Icon name="chevron-down" size={16} className="absolute right-1 h-2.5 w-2.5 text-muted pointer-events-none" />
    </span>
  );
}
