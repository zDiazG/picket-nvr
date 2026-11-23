import { useAuth } from '../auth.tsx';
import type { Role } from '../api/types.ts';

/** Who may see an area. `any` means every signed-in user; the hub still filters by grants. */
export type Access = readonly Role[] | 'any';

export function allowed(roles: readonly Role[], access: Access): boolean {
  return access === 'any' || access.some((r) => roles.includes(r));
}

/** Roles of the signed-in user. Empty while nobody is signed in. */
export function useRoles(): readonly Role[] {
  const { state } = useAuth();
  return state.status === 'ready' ? state.me.roles : [];
}

export interface NavItem {
  id: string;
  to: string;
  label: string;
  access: Access;
  /** Extra path prefixes that keep this item highlighted (the camera page belongs to Recordings). */
  also?: readonly string[];
}

// Role rules follow x-access in the hub contract. Pages the contract leaves to every
// session (events, exports) stay visible to all and rely on the hub's grant filter.
export const NAV: readonly NavItem[] = [
  { id: 'live', to: '/', label: 'Live', access: 'any' },
  { id: 'recordings', to: '/recordings', label: 'Recordings', access: 'any', also: ['/camera/'] },
  { id: 'media', to: '/media', label: 'Media', access: 'any' },
  { id: 'events', to: '/events', label: 'Events', access: 'any' },
  { id: 'exports', to: '/exports', label: 'Exports', access: 'any' },
  { id: 'cameras', to: '/cameras', label: 'Cameras', access: ['admin', 'operator'] },
  { id: 'users', to: '/users', label: 'Users', access: ['admin'] },
  { id: 'settings', to: '/settings', label: 'Settings', access: 'any' },
  { id: 'system', to: '/system', label: 'System', access: ['admin', 'operator'] },
];

export interface SettingsSection {
  id: string;
  label: string;
  access: Access;
}

export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { id: 'general', label: 'General', access: ['admin', 'operator'] },
  { id: 'storage', label: 'Storage and retention', access: ['admin', 'operator'] },
  { id: 'notifications', label: 'Notifications', access: 'any' },
  { id: 'appearance', label: 'Appearance', access: 'any' },
  { id: 'account', label: 'Account', access: 'any' },
  { id: 'sign-up', label: 'Sign-up', access: ['admin'] },
  { id: 'nodes', label: 'Nodes', access: ['admin'] },
];

export function isNavActive(item: NavItem, pathname: string): boolean {
  if (item.to === '/') return pathname === '/';
  if (pathname === item.to || pathname.startsWith(`${item.to}/`)) return true;
  return (item.also ?? []).some((p) => pathname.startsWith(p));
}
