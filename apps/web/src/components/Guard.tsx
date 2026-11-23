import type { ReactNode } from 'react';
import { NotFoundPage } from '../pages/NotFoundPage.tsx';
import { allowed, useRoles, type Access } from '../lib/access.ts';

/** Renders the page only for the roles that may use it; anyone else sees "Not found". */
export function Guard({ access, children }: { access: Access; children: ReactNode }) {
  const roles = useRoles();
  return allowed(roles, access) ? <>{children}</> : <NotFoundPage />;
}
