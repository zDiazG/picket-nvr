import { locale } from '../i18n/index.ts';
import { displayTimeZone } from './time.ts';

/** Date and time of a UTC timestamp from the hub in the display zone; a dash when there is none. */
export function formatDateTime(utc: string | null | undefined, timeZone: string = displayTimeZone()): string {
  if (!utc) return '-';
  const t = Date.parse(utc);
  return Number.isNaN(t) ? utc : new Date(t).toLocaleString(locale(), { timeZone });
}

export function formatBytes(n: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let v = n;
  let i = 0;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000;
    i++;
  }
  // One decimal below 10 units, none above, as before; the decimal mark follows the language.
  const digits = i === 0 ? 0 : v < 10 ? 1 : 0;
  const number = new Intl.NumberFormat(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(v);
  return `${number} ${units[i]}`;
}
