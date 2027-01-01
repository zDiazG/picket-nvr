import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MAX_WAITING, MOVE_MS, PRESS_EXPIRES_MS, PRESS_SPEED, createPtzPulse, readPtzView, writePtzView, type PtzCommandDraft } from './ptz.ts';

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('createPtzPulse', () => {
  it('sends one short move per press, with the vector and the move time', () => {
    const send = vi.fn((_cmd: PtzCommandDraft, _keepalive: boolean) => Promise.resolve());
    const pulse = createPtzPulse(send, () => {});
    pulse.press({ pan: -PRESS_SPEED, tilt: 0, zoom: 0 });
    expect(send).toHaveBeenCalledTimes(1);
    const [cmd, keepalive] = send.mock.calls[0] ?? [];
    expect(cmd).toMatchObject({ action: 'move', pan: -0.25, tilt: 0, zoom: 0, duration_ms: MOVE_MS });
    expect(keepalive).toBe(false);
  });

  it('never renews a move or stops on its own: the camera stops when the time is up', () => {
    const send = vi.fn((_cmd: PtzCommandDraft, _keepalive: boolean) => Promise.resolve());
    const pulse = createPtzPulse(send, () => {});
    pulse.press({ pan: 0, tilt: PRESS_SPEED, zoom: 0 });
    vi.advanceTimersByTime(5_000);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('sends a keepalive stop when asked to halt', () => {
    const send = vi.fn((_cmd: PtzCommandDraft, _keepalive: boolean) => Promise.resolve());
    const pulse = createPtzPulse(send, () => {});
    pulse.halt();
    expect(send).toHaveBeenCalledTimes(1);
    const [cmd, keepalive] = send.mock.calls[0] ?? [];
    expect(cmd).toMatchObject({ action: 'stop' });
    expect(keepalive).toBe(true);
  });

  it('retries a failed stop once, then reports it', async () => {
    const failure = new Error('node down');
    const send = vi.fn((_cmd: PtzCommandDraft, _keepalive: boolean) => Promise.reject(failure));
    const onError = vi.fn();
    const pulse = createPtzPulse(send, onError);
    pulse.halt();
    await vi.advanceTimersByTimeAsync(0);
    expect(send).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(300);
    expect(send).toHaveBeenCalledTimes(2);
    expect(onError).toHaveBeenCalledWith(failure);
  });

  describe('presses faster than the camera', () => {
    const LEFT = { pan: -PRESS_SPEED, tilt: 0, zoom: 0 };
    const RIGHT = { pan: PRESS_SPEED, tilt: 0, zoom: 0 };
    /** A sender whose answers the test gives one by one. */
    function slow() {
      const calls: { cmd: PtzCommandDraft; ok: () => Promise<void>; fail: (e: unknown) => Promise<void> }[] = [];
      const send = (cmd: PtzCommandDraft) =>
        new Promise<void>((ok, fail) => {
          calls.push({
            cmd,
            ok: async () => { ok(); await vi.advanceTimersByTimeAsync(0); },
            fail: async (e) => { fail(e); await vi.advanceTimersByTimeAsync(0); },
          });
        });
      return { calls, send, pans: () => calls.map((c) => (c.cmd.action === 'move' ? c.cmd.pan : c.cmd.action)) };
    }

    it('sends them one at a time, so none overtakes and cancels the one before', async () => {
      const { calls, send, pans } = slow();
      const pulse = createPtzPulse(send, () => {});
      pulse.press(LEFT);
      pulse.press(LEFT);
      expect(pans()).toEqual([-0.25]);
      await calls[0]?.ok();
      expect(pans()).toEqual([-0.25, -0.25]);
    });

    it('keeps only a few waiting, however often the button is tapped', async () => {
      const { calls, send } = slow();
      const pulse = createPtzPulse(send, () => {});
      for (let i = 0; i < 10; i++) pulse.press(LEFT);
      for (let i = 0; i < 10; i++) await calls[i]?.ok();
      expect(calls).toHaveLength(1 + MAX_WAITING);
    });

    it('turns at once: a press the other way replaces the waiting ones', async () => {
      const { calls, send, pans } = slow();
      const pulse = createPtzPulse(send, () => {});
      pulse.press(LEFT);
      pulse.press(LEFT);
      pulse.press(LEFT);
      pulse.press(RIGHT);
      await calls[0]?.ok();
      await calls[1]?.ok();
      expect(pans()).toEqual([-0.25, 0.25]);
    });

    it('drops a press that waited too long behind a slow one', async () => {
      const { calls, send, pans } = slow();
      const pulse = createPtzPulse(send, () => {});
      pulse.press(LEFT);
      pulse.press(LEFT);
      await vi.advanceTimersByTimeAsync(PRESS_EXPIRES_MS + 1);
      await calls[0]?.ok();
      expect(pans()).toEqual([-0.25]);
      pulse.press(RIGHT);
      expect(pans()).toEqual([-0.25, 0.25]);
    });

    it('Stop goes out at once, drops the waiting presses and hides the refusal of the overtaken move', async () => {
      const { calls, send, pans } = slow();
      const onError = vi.fn();
      const pulse = createPtzPulse(send, onError);
      pulse.press(LEFT);
      pulse.press(LEFT);
      pulse.halt();
      expect(pans()).toEqual([-0.25, 'stop']);
      await calls[0]?.fail(new Error('stale'));
      expect(pans()).toEqual([-0.25, 'stop']);
      expect(onError).not.toHaveBeenCalled();
    });

    it('a failed move is reported once and drops the waiting ones', async () => {
      const { calls, send } = slow();
      const onError = vi.fn();
      const pulse = createPtzPulse(send, onError);
      pulse.press(LEFT);
      pulse.press(LEFT);
      await calls[0]?.fail(new Error('down'));
      expect(calls).toHaveLength(1);
      expect(onError).toHaveBeenCalledTimes(1);
    });
  });

  it('reports a failed move', async () => {
    const failure = new Error('busy');
    const send = vi.fn((_cmd: PtzCommandDraft, _keepalive: boolean) => Promise.reject(failure));
    const onError = vi.fn();
    createPtzPulse(send, onError).press({ pan: 0.25, tilt: 0, zoom: 0 });
    await vi.advanceTimersByTimeAsync(0);
    expect(onError).toHaveBeenCalledWith(failure);
  });
});

describe('PTZ view preference', () => {
  it('defaults to floating and not pinned, with no position yet', () => {
    expect(readPtzView()).toEqual({ floating: true, box: null, pinned: false });
  });

  it('keeps docked and pinned choices', () => {
    writePtzView({ floating: false, box: null, pinned: true });
    expect(readPtzView()).toEqual({ floating: false, box: null, pinned: true });
  });

  it('keeps floating and where the pad was left, with the width kept inside the allowed range', () => {
    writePtzView({ floating: true, box: { x: 40, y: 80, w: 240 }, pinned: false });
    expect(readPtzView()).toEqual({ floating: true, box: { x: 40, y: 80, w: 240 }, pinned: false });
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: true, box: { x: 1, y: 2, w: 9999 } }));
    expect(readPtzView().box?.w).toBe(360);
  });

  it('falls back to the default when storage holds something unreadable', () => {
    localStorage.setItem('picket.ptz.view', '{not json');
    expect(readPtzView()).toEqual({ floating: true, box: null, pinned: false });
    localStorage.setItem('picket.ptz.view', JSON.stringify({ floating: false, box: { x: 'a' } }));
    expect(readPtzView()).toEqual({ floating: false, box: null, pinned: false });
  });
});
