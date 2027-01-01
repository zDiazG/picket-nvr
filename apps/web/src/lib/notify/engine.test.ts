import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { startEngine, type Watch } from './engine.ts';
import type { Snapshot } from './rules.ts';

const INTERVAL = 1_000;
const WATCH: Watch = { captures: false, admin: false };

const snap = (capture: string): Snapshot => ({
  cameras: { cam01: { name: 'Front door', capture, recording: 'recording', nodeReachable: true } },
});
const UP = snap('capturing');
const DOWN = snap('unreachable');

/**
 * A fetch that answers the steps in order: a Snapshot is returned, an Error is thrown. The last
 * step repeats once the list runs out.
 */
function fetchSteps(steps: (Snapshot | Error)[]) {
  let i = 0;
  return vi.fn(async (_watch: Watch, _signal: AbortSignal): Promise<Snapshot> => {
    const step = steps[Math.min(i, steps.length - 1)]!;
    i += 1;
    if (step instanceof Error) throw step;
    return step;
  });
}

const setLocks = (value: unknown) => Object.defineProperty(navigator, 'locks', { value, configurable: true });

beforeEach(() => {
  vi.useFakeTimers();
  // Without the Web Locks API every page polls; that is the deterministic path.
  setLocks(undefined);
});

afterEach(() => {
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, 'locks');
});

describe('startEngine', () => {
  it('delivers once a camera has stayed down for two polls', async () => {
    const deliver = vi.fn();
    const fetch = fetchSteps([UP, DOWN, DOWN]);
    const stop = startEngine({ watch: () => WATCH, deliver, fetch, intervalMs: INTERVAL });

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(deliver).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(deliver).toHaveBeenCalledTimes(1);
    expect(deliver).toHaveBeenCalledWith([expect.objectContaining({ category: 'camera_offline', tag: 'camera:cam01' })]);

    stop();
  });

  it('keeps polling after a rejected fetch and keeps the last snapshot', async () => {
    const deliver = vi.fn();
    // The rejected poll must not reset the baseline: the next down poll is still the first down
    // poll after UP, so the notice comes after the second down, not the first.
    const fetch = fetchSteps([UP, new Error('hub unreachable'), DOWN, DOWN]);
    const stop = startEngine({ watch: () => WATCH, deliver, fetch, intervalMs: INTERVAL });

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(deliver).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(deliver).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(INTERVAL);
    expect(fetch).toHaveBeenCalledTimes(4);
    expect(deliver).toHaveBeenCalledTimes(1);

    stop();
  });

  it('delivers nothing while every fetch is rejected', async () => {
    const deliver = vi.fn();
    const fetch = fetchSteps([new Error('down')]);
    const stop = startEngine({ watch: () => WATCH, deliver, fetch, intervalMs: INTERVAL });

    await vi.advanceTimersByTimeAsync(3 * INTERVAL);
    expect(fetch).toHaveBeenCalledTimes(4);
    expect(deliver).not.toHaveBeenCalled();

    stop();
  });

  it('stops polling when stopped', async () => {
    const deliver = vi.fn();
    const fetch = fetchSteps([UP, DOWN, DOWN]);
    const stop = startEngine({ watch: () => WATCH, deliver, fetch, intervalMs: INTERVAL });

    await vi.advanceTimersByTimeAsync(INTERVAL);
    stop();
    const calls = fetch.mock.calls.length;

    await vi.advanceTimersByTimeAsync(10 * INTERVAL);
    expect(fetch).toHaveBeenCalledTimes(calls);
    expect(deliver).not.toHaveBeenCalled();
  });

  it('takes the Web Lock and releases it when stopped', async () => {
    let held: Promise<void> | undefined;
    const request = vi.fn((_name: string, callback: () => Promise<void>) => {
      held = callback();
      return held;
    });
    setLocks({ request });

    const fetch = fetchSteps([UP]);
    const stop = startEngine({ watch: () => WATCH, deliver: vi.fn(), fetch, intervalMs: INTERVAL });

    expect(request).toHaveBeenCalledWith('picket-notify', expect.any(Function));
    expect(fetch).toHaveBeenCalledTimes(1);

    let released = false;
    held!.then(() => {
      released = true;
    });
    expect(released).toBe(false);

    stop();
    await vi.advanceTimersByTimeAsync(0);
    expect(released).toBe(true);
  });
});
