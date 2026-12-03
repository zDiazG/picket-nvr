import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { deviceState, enabledFor, readEnabled, readPermission, resetDeviceForTests, turnOff, turnOn, writeEnabled } from './device.ts';

const USER = 'user-a';
const OTHER = 'user-b';

/**
 * A stand-in for the browser's Notification. `answer` is what requestPermission resolves to and
 * becomes the new permission, as a browser does. A dismissed prompt answers 'default'.
 */
function stubNotification(permission: NotificationPermission, answer: NotificationPermission = 'granted') {
  const notification = {
    permission,
    requestPermission: vi.fn(async () => {
      notification.permission = answer;
      return answer;
    }),
  };
  vi.stubGlobal('Notification', notification);
  return notification;
}

beforeEach(() => {
  vi.stubGlobal('isSecureContext', true);
  // jsdom has no Notification; the tests add one only where they need it.
  expect('Notification' in window).toBe(false);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  resetDeviceForTests();
});

describe('device switch', () => {
  it('is off by default, before anything is stored', () => {
    stubNotification('default');
    expect(enabledFor(USER)).toBe(false);
    expect(readEnabled(USER)).toBe(false);
    expect(deviceState(enabledFor(USER), readPermission())).toBe('off');
  });

  it("asks once when the permission is 'default', and stores enabled when granted", async () => {
    const notification = stubNotification('default', 'granted');
    await expect(turnOn(USER)).resolves.toBe('on');
    expect(notification.requestPermission).toHaveBeenCalledTimes(1);
    expect(readEnabled(USER)).toBe(true);
    expect(enabledFor(USER)).toBe(true);
  });

  it("does not ask again when the permission is already 'granted'", async () => {
    const notification = stubNotification('default', 'granted');
    await turnOn(USER);
    turnOff(USER);
    expect(readEnabled(USER)).toBe(false);

    await expect(turnOn(USER)).resolves.toBe('on');
    expect(notification.requestPermission).toHaveBeenCalledTimes(1);
    expect(readEnabled(USER)).toBe(true);
  });

  it("returns 'denied' and stays off without asking when the permission is 'denied'", async () => {
    const notification = stubNotification('denied');
    await expect(turnOn(USER)).resolves.toBe('denied');
    expect(notification.requestPermission).not.toHaveBeenCalled();
    expect(readEnabled(USER)).toBe(false);
  });

  it("returns 'denied' when the browser refuses the prompt", async () => {
    const notification = stubNotification('default', 'denied');
    await expect(turnOn(USER)).resolves.toBe('denied');
    expect(notification.requestPermission).toHaveBeenCalledTimes(1);
    expect(readEnabled(USER)).toBe(false);
  });

  it("returns 'dismissed' and stays off when the prompt is closed without an answer", async () => {
    const notification = stubNotification('default', 'default');
    await expect(turnOn(USER)).resolves.toBe('dismissed');
    expect(notification.requestPermission).toHaveBeenCalledTimes(1);
    expect(readEnabled(USER)).toBe(false);
  });

  it("returns 'unsupported' when the browser has no Notification", async () => {
    await expect(turnOn(USER)).resolves.toBe('unsupported');
    expect(readPermission()).toBe('unsupported');
    expect(readEnabled(USER)).toBe(false);
  });

  it("returns 'unsupported' in an insecure context, without asking", async () => {
    vi.stubGlobal('isSecureContext', false);
    const notification = stubNotification('default');
    await expect(turnOn(USER)).resolves.toBe('unsupported');
    expect(notification.requestPermission).not.toHaveBeenCalled();
    expect(readEnabled(USER)).toBe(false);
  });

  it('keeps the switch per user', () => {
    stubNotification('granted');
    writeEnabled(USER, true);
    expect(enabledFor(USER)).toBe(true);
    expect(enabledFor(OTHER)).toBe(false);
    expect(readEnabled(OTHER)).toBe(false);
    expect(enabledFor(null)).toBe(false);

    turnOff(USER);
    expect(enabledFor(USER)).toBe(false);
  });
});

describe('deviceState', () => {
  it.each<[boolean, NotificationPermission | 'unsupported' | 'insecure', string]>([
    [false, 'granted', 'off'],
    [false, 'default', 'off'],
    [true, 'granted', 'on'],
    [true, 'default', 'blocked'],
    [true, 'denied', 'blocked'],
    [true, 'unsupported', 'unsupported'],
    [false, 'insecure', 'unsupported'],
  ])('enabled %s with permission %s shows %s', (enabled, permission, state) => {
    expect(deviceState(enabled, permission)).toBe(state);
  });
});
