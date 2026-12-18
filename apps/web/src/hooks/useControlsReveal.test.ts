import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useControlsReveal } from './useControlsReveal.ts';

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe('useControlsReveal', () => {
  it('starts shown and hides after the idle time without pointer movement', () => {
    const { result } = renderHook(() => useControlsReveal(3000));
    expect(result.current.shown).toBe(true);
    act(() => vi.advanceTimersByTime(2999));
    expect(result.current.shown).toBe(true);
    act(() => vi.advanceTimersByTime(1));
    expect(result.current.shown).toBe(false);
  });

  it('show re-arms the timer', () => {
    const { result } = renderHook(() => useControlsReveal(3000));
    act(() => vi.advanceTimersByTime(2000));
    act(() => result.current.show());
    act(() => vi.advanceTimersByTime(2000));
    expect(result.current.shown).toBe(true);
    act(() => vi.advanceTimersByTime(1000));
    expect(result.current.shown).toBe(false);
  });

  it('stays shown while pinned by focus, and hides after the pin is released and the idle time passes', () => {
    const { result } = renderHook(() => useControlsReveal(3000));
    act(() => result.current.setPinned(true));
    act(() => vi.advanceTimersByTime(10_000));
    expect(result.current.shown).toBe(true);
    act(() => result.current.setPinned(false));
    act(() => vi.advanceTimersByTime(3000));
    expect(result.current.shown).toBe(false);
  });

  it('hide hides at once and cancels the pending timer', () => {
    const { result } = renderHook(() => useControlsReveal(3000));
    act(() => result.current.hide());
    expect(result.current.shown).toBe(false);
    act(() => result.current.show());
    expect(result.current.shown).toBe(true);
    act(() => vi.advanceTimersByTime(3000));
    expect(result.current.shown).toBe(false);
  });
});
