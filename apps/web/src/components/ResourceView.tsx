import type { ReactNode } from 'react';
import type { Resource } from '../lib/resource.ts';

/** Calm placeholder for a hub feature that answers 501. Never implies success. */
export function Unavailable({ title, what }: { title: string; what: string }) {
  return (
    <section role="status" aria-label={`${title}: not available yet`} className="rounded-lg border border-dashed border-line bg-panel p-4">
      <h2 className="text-sm font-semibold">Not available yet</h2>
      <p className="mt-1 text-muted">
        This hub does not offer {title.toLowerCase()} yet. When it does, this page will {what}
      </p>
    </section>
  );
}

interface Props<T> {
  resource: Resource<T>;
  /** What the page is, lower-case friendly ("Events"). */
  title: string;
  /** Finishes "this page will ..." for the 501 state. */
  what: string;
  children: (data: T) => ReactNode;
}

export function ResourceView<T>({ resource, title, what, children }: Props<T>) {
  switch (resource.status) {
    case 'loading':
      return <p className="text-muted">Loading</p>;
    case 'unavailable':
      return <Unavailable title={title} what={what} />;
    case 'forbidden':
      return <p role="alert" className="text-danger">Your account may not open this page.</p>;
    case 'error':
      return <p role="alert" className="text-danger">{resource.message}</p>;
    case 'ready':
      return <>{children(resource.data)}</>;
  }
}

export function PageTitle({ children, actions }: { children: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <h1 className="mr-auto text-lg font-semibold">{children}</h1>
      {actions}
    </div>
  );
}

export function Card({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-panel p-3">
      {title && <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">{title}</h2>}
      {children}
    </section>
  );
}
