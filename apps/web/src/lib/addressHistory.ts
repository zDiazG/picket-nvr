/**
 * Camera addresses this browser used recently, shown under the host field of the add-camera
 * wizard. The list lives in this browser only: the hub keeps no camera addresses between
 * calls. localStorage is already scoped to the web app's origin, so one list per browser is
 * one list per instance.
 *
 * An entry holds the host and port and nothing else. Usernames, passwords, paths and any
 * other credential field never reach storage.
 */

export interface AddressEntry {
  host: string;
  port: number;
  /** Epoch milliseconds of the add or probe that recorded the address. */
  savedAt: number;
}

export const HISTORY_KEY = 'picket.cameraAddresses';
export const HISTORY_LIMIT = 10;

const HOST = /^[A-Za-z0-9.-]{1,253}$/;
const PORT = /^[0-9]{1,5}$/;

function isEntry(v: unknown): v is AddressEntry {
  if (typeof v !== 'object' || v === null) return false;
  const e = v as Record<string, unknown>;
  return (
    typeof e.host === 'string' &&
    HOST.test(e.host) &&
    typeof e.port === 'number' &&
    Number.isInteger(e.port) &&
    e.port >= 1 &&
    e.port <= 65535 &&
    typeof e.savedAt === 'number' &&
    Number.isFinite(e.savedAt)
  );
}

/** Keeps valid entries only, one per host and port, newest first, at most HISTORY_LIMIT. */
function normalize(list: unknown[]): AddressEntry[] {
  const seen = new Set<string>();
  const out: AddressEntry[] = [];
  for (const item of list) {
    if (!isEntry(item)) continue;
    const key = `${item.host}:${item.port}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ host: item.host, port: item.port, savedAt: item.savedAt });
  }
  // A stable sort keeps the stored order for entries saved in the same millisecond.
  out.sort((a, b) => b.savedAt - a.savedAt);
  return out.slice(0, HISTORY_LIMIT);
}

/** The recent addresses, newest first. Blocked storage or unreadable JSON gives an empty list. */
export function loadAddresses(): AddressEntry[] {
  let raw: string | null;
  try {
    raw = localStorage.getItem(HISTORY_KEY);
  } catch {
    return [];
  }
  if (raw === null) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return [];
  }
  return Array.isArray(parsed) ? normalize(parsed) : [];
}

/**
 * Puts host and port first in the list and returns the new list. A full or blocked storage
 * does not stop the page: the returned list still shows the address for this page view.
 */
export function addAddress(host: string, port: number, now: number = Date.now()): AddressEntry[] {
  const next = normalize([{ host, port, savedAt: now }, ...loadAddresses()]);
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(next));
  } catch {
    // Blocked, full or private storage: the list lasts for this page view only.
  }
  return next;
}

/**
 * Records a typed or resolved address of the form host:port. A bare host has no known port,
 * so nothing is recorded and the function returns null.
 */
export function rememberAddress(address: string, now: number = Date.now()): AddressEntry[] | null {
  const cut = address.lastIndexOf(':');
  if (cut < 0) return null;
  const host = address.slice(0, cut);
  const portText = address.slice(cut + 1);
  if (!HOST.test(host) || !PORT.test(portText)) return null;
  const port = Number(portText);
  if (port < 1 || port > 65535) return null;
  return addAddress(host, port, now);
}
