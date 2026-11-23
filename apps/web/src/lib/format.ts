/** Local date and time of a UTC timestamp from the hub; a dash when there is none. */
export function formatDateTime(utc: string | null | undefined): string {
  if (!utc) return '-';
  const t = Date.parse(utc);
  return Number.isNaN(t) ? utc : new Date(t).toLocaleString();
}

export function formatBytes(n: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let v = n;
  let i = 0;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000;
    i++;
  }
  return `${i === 0 ? v : v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}
