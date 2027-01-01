import { describe, expect, it } from 'vitest';
import { DOCK_NARROW_PX, defaultDockSide, effectiveDockSide, isDockSide, nextDockSide, readDockSide, writeDockSide, type DockSide } from './ptz-dock.ts';

/** A storage that keeps its entries in memory, or refuses every call. */
function memory(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear: () => map.clear(),
    getItem: (k: string) => map.get(k) ?? null,
    key: (i: number) => [...map.keys()][i] ?? null,
    removeItem: (k: string) => void map.delete(k),
    setItem: (k: string, v: string) => void map.set(k, String(v)),
  } as Storage;
}

const blocked = {
  getItem: () => {
    throw new Error('blocked');
  },
  setItem: () => {
    throw new Error('blocked');
  },
} as unknown as Storage;

describe('docked pad cycle', () => {
  it('goes right, centre, left and back to right', () => {
    expect(nextDockSide('right')).toBe('centre');
    expect(nextDockSide('centre')).toBe('left');
    expect(nextDockSide('left')).toBe('right');
  });

  it('three presses bring the pad back where it started', () => {
    for (const start of ['right', 'centre', 'left'] as DockSide[]) {
      let side = start;
      for (let i = 0; i < 3; i++) side = nextDockSide(side);
      expect(side).toBe(start);
    }
  });
});

describe('docked pad default', () => {
  it('starts on the right when there is room, and in the centre when the space is narrow', () => {
    expect(defaultDockSide(false)).toBe('right');
    expect(defaultDockSide(true)).toBe('centre');
    expect(DOCK_NARROW_PX).toBe(310);
    // The measured free widths: 300 px (360 screen) is narrow, 315 px (375) and 330 px (390) are not.
    expect(300 < DOCK_NARROW_PX).toBe(true);
    expect(315 < DOCK_NARROW_PX).toBe(false);
  });

  it('a stored choice wins over the width, both ways', () => {
    expect(effectiveDockSide('left', true)).toBe('left');
    expect(effectiveDockSide('right', true)).toBe('right');
    expect(effectiveDockSide(null, true)).toBe('centre');
    expect(effectiveDockSide(null, false)).toBe('right');
  });
});

describe('docked pad persistence', () => {
  it('reads nothing before a choice is written', () => {
    expect(readDockSide('u1', memory())).toBeNull();
  });

  it('keeps the written position, per user', () => {
    const storage = memory();
    writeDockSide('u1', 'left', storage);
    writeDockSide('u2', 'centre', storage);
    expect(readDockSide('u1', storage)).toBe('left');
    expect(readDockSide('u2', storage)).toBe('centre');
    writeDockSide('u1', 'right', storage);
    expect(readDockSide('u1', storage)).toBe('right');
  });

  it('stores the position as JSON, and ignores a stored value that is not a position', () => {
    const storage = memory();
    writeDockSide('u1', 'centre', storage);
    expect(storage.getItem('picket.ptz.dock.u1')).toBe('"centre"');
    storage.setItem('picket.ptz.dock.u2', '"top"');
    storage.setItem('picket.ptz.dock.u3', '{"side":"left"}');
    storage.setItem('picket.ptz.dock.u4', 'left');
    expect(readDockSide('u2', storage)).toBeNull();
    expect(readDockSide('u3', storage)).toBeNull();
    expect(readDockSide('u4', storage)).toBeNull();
    expect(isDockSide('top')).toBe(false);
    expect(isDockSide('centre')).toBe(true);
  });

  it('falls back to no choice when storage is blocked, and does not throw', () => {
    expect(readDockSide('u1', blocked)).toBeNull();
    expect(() => writeDockSide('u1', 'left', blocked)).not.toThrow();
    expect(readDockSide('u1', null)).toBeNull();
  });
});
