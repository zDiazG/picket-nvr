import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';

export interface Crumb {
  label: string;
  to: string;
}

/**
 * The title row of every page: optional breadcrumbs before the title, actions after it. The title
 * is the page's only h1. Breadcrumbs share the row, so a short trail costs no extra height.
 */
export function PageHeader({ children, actions, breadcrumbs }: { children: ReactNode; actions?: ReactNode; breadcrumbs?: Crumb[] }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {breadcrumbs?.map((c) => (
        <span key={c.to} className="flex items-center gap-2 text-sm">
          <Link to={c.to} className="text-accent hover:underline">{c.label}</Link>
          <span className="text-muted" aria-hidden="true">/</span>
        </span>
      ))}
      <h1 className="mr-auto text-lg font-semibold">{children}</h1>
      {actions}
    </div>
  );
}
