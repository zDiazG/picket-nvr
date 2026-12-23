import { useAuth } from '../auth.tsx';
import type { Role } from '../api/types.ts';
import type { MessageKey } from '../i18n/index.ts';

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
  /** Catalog key of the label shown in the menu. */
  labelKey: MessageKey;
  access: Access;
  /** Extra path prefixes that keep this item highlighted (the camera page belongs to Live). */
  also?: readonly string[];
}

// Role rules follow x-access in the hub contract. Pages the contract leaves to every
// session (events, exports) stay visible to all and rely on the hub's grant filter.
export const NAV: readonly NavItem[] = [
  // The camera page (recordings and live) sits under Live.
  { id: 'live', to: '/', labelKey: 'nav.live', access: 'any', also: ['/camera/'] },
  { id: 'media', to: '/media', labelKey: 'nav.media', access: 'any' },
  { id: 'events', to: '/events', labelKey: 'nav.events', access: 'any' },
  { id: 'exports', to: '/exports', labelKey: 'nav.exports', access: 'any' },
  { id: 'cameras', to: '/cameras', labelKey: 'nav.cameras', access: ['admin', 'operator'] },
  { id: 'users', to: '/users', labelKey: 'nav.users', access: ['admin'] },
  { id: 'settings', to: '/settings', labelKey: 'nav.settings', access: 'any' },
  { id: 'system', to: '/system', labelKey: 'nav.system', access: ['admin', 'operator'] },
];

export interface SettingsSection {
  id: string;
  labelKey: MessageKey;
  access: Access;
}

export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { id: 'general', labelKey: 'settings.section.general', access: ['admin', 'operator'] },
  { id: 'storage', labelKey: 'settings.section.storage', access: ['admin', 'operator'] },
  { id: 'notifications', labelKey: 'settings.section.notifications', access: 'any' },
  { id: 'appearance', labelKey: 'settings.section.appearance', access: 'any' },
  { id: 'account', labelKey: 'settings.section.account', access: 'any' },
  { id: 'sign-up', labelKey: 'settings.section.signUp', access: ['admin'] },
  { id: 'nodes', labelKey: 'settings.section.nodes', access: ['admin'] },
  { id: 'live', labelKey: 'settings.section.live', access: ['admin'] },
];

export function isNavActive(item: NavItem, pathname: string): boolean {
  const own = item.to === '/' ? pathname === '/' : pathname === item.to || pathname.startsWith(`${item.to}/`);
  if (own) return true;
  return (item.also ?? []).some((p) => pathname.startsWith(p));
}
