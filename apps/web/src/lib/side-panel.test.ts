import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SIDE_PANEL_OPEN_MIN_PX, readSidePanel, writeSidePanel } from './side-panel.ts';

/** A window that is or is not at least the open width. */
function atWidth(wide: boolean) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: wide && query === `(min-width: ${SIDE_PANEL_OPEN_MIN_PX}px)` }));
}

describe('side panel default', () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it('opens by width when the user has made no choice: wide screens open, 1024 px collapses', () => {
    atWidth(true);
    expect(readSidePanel('u1')).toBe(true);
    atWidth(false);
    expect(readSidePanel('u1')).toBe(false);
  });

  it('keeps a stored choice over the width, both ways', () => {
    atWidth(false);
    writeSidePanel('u1', true);
    expect(readSidePanel('u1')).toBe(true);
    atWidth(true);
    writeSidePanel('u1', false);
    expect(readSidePanel('u1')).toBe(false);
  });

  it('keeps each user choice apart', () => {
    atWidth(false);
    writeSidePanel('u1', true);
    expect(readSidePanel('u2')).toBe(false);
  });
});
