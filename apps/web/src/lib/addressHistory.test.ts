import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HISTORY_KEY, HISTORY_LIMIT, addAddress, loadAddresses, rememberAddress } from './addressHistory.ts';

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

const stored = () => JSON.parse(localStorage.getItem(HISTORY_KEY) ?? 'null') as unknown[];

describe('camera address history', () => {
  it('keeps the newest ten addresses and drops the older ones', () => {
    for (let i = 1; i <= HISTORY_LIMIT + 2; i++) addAddress(`cam-${i}`, 554, i);
    const list = loadAddresses();
    expect(list).toHaveLength(HISTORY_LIMIT);
    expect(list[0]?.host).toBe(`cam-${HISTORY_LIMIT + 2}`);
    expect(list.at(-1)?.host).toBe('cam-3');
    expect(list.map((e) => e.host)).not.toContain('cam-1');
    expect(stored()).toHaveLength(HISTORY_LIMIT);
  });

  it('lists the newest address first, whatever order the entries were stored in', () => {
    addAddress('old', 554, 100);
    addAddress('new', 554, 300);
    addAddress('middle', 8000, 200);
    expect(loadAddresses().map((e) => e.host)).toEqual(['new', 'middle', 'old']);
  });

  it('keeps one entry per host and port, moved to the top with its new time', () => {
    addAddress('192.0.2.10', 554, 100);
    addAddress('192.0.2.11', 554, 200);
    addAddress('192.0.2.10', 554, 300);
    expect(loadAddresses()).toEqual([
      { host: '192.0.2.10', port: 554, savedAt: 300 },
      { host: '192.0.2.11', port: 554, savedAt: 200 },
    ]);
  });

  it('treats the same host on another port as another address', () => {
    addAddress('192.0.2.10', 554, 100);
    addAddress('192.0.2.10', 5000, 200);
    expect(loadAddresses().map((e) => e.port)).toEqual([5000, 554]);
  });

  it('stores host, port and time only, never a login, path or other field', () => {
    addAddress('192.0.2.10', 554, 100);
    localStorage.setItem(
      HISTORY_KEY,
      JSON.stringify([{ host: '192.0.2.10', port: 554, savedAt: 100, username: 'viewer', password: 'x', path: '/live' }]),
    );
    addAddress('192.0.2.11', 554, 200);
    for (const entry of stored() as Record<string, unknown>[]) {
      expect(Object.keys(entry).sort()).toEqual(['host', 'port', 'savedAt']);
    }
    expect(localStorage.getItem(HISTORY_KEY)).not.toContain('viewer');
    expect(localStorage.getItem(HISTORY_KEY)).not.toContain('"x"');
  });

  it('ignores stored JSON that does not parse, and the next add replaces it', () => {
    localStorage.setItem(HISTORY_KEY, '{not json');
    expect(loadAddresses()).toEqual([]);
    expect(addAddress('192.0.2.10', 554, 100)).toEqual([{ host: '192.0.2.10', port: 554, savedAt: 100 }]);
    expect(loadAddresses()).toEqual([{ host: '192.0.2.10', port: 554, savedAt: 100 }]);
  });

  it('ignores stored values that are not a list, and invalid entries in a list', () => {
    localStorage.setItem(HISTORY_KEY, '{"host":"192.0.2.10","port":554,"savedAt":1}');
    expect(loadAddresses()).toEqual([]);
    localStorage.setItem(
      HISTORY_KEY,
      JSON.stringify([
        { host: '192.0.2.10', port: 554, savedAt: 2 },
        { host: 'bad host', port: 554, savedAt: 3 },
        { host: '192.0.2.12', port: '80', savedAt: 4 },
        { host: '192.0.2.13', port: 70000, savedAt: 5 },
        { host: '192.0.2.14', port: 554 },
        null,
      ]),
    );
    expect(loadAddresses()).toEqual([{ host: '192.0.2.10', port: 554, savedAt: 2 }]);
  });

  it('keeps working when storage throws on read and write', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    expect(loadAddresses()).toEqual([]);
    expect(() => addAddress('192.0.2.10', 554, 100)).not.toThrow();
    expect(addAddress('192.0.2.10', 554, 100)).toEqual([{ host: '192.0.2.10', port: 554, savedAt: 100 }]);
    expect(() => rememberAddress('192.0.2.11:554', 200)).not.toThrow();
  });

  it('records only host:port addresses and skips a bare host', () => {
    expect(rememberAddress('192.0.2.10')).toBeNull();
    expect(rememberAddress('rtsp://192.0.2.10:554/stream')).toBeNull();
    expect(rememberAddress('192.0.2.10:0')).toBeNull();
    expect(rememberAddress('192.0.2.10:65536')).toBeNull();
    expect(loadAddresses()).toEqual([]);
    expect(rememberAddress('cam.local:8554', 100)).toEqual([{ host: 'cam.local', port: 8554, savedAt: 100 }]);
  });
});
