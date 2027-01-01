import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { afterEach } from 'vitest';
import { forgetNotBuilt } from '../api/client.ts';
import { clearLiveSessionCache } from '../lib/liveSessionCache.ts';

// Each test starts with no remembered 501: the memo is per session, and a session is per test.
afterEach(() => {
  cleanup();
  clearLiveSessionCache();
  forgetNotBuilt();
});

// Route pages load on first visit. The first findBy in a file waits for that import, which takes
// longer than the 1 s default when the whole suite runs in parallel.
configure({ asyncUtilTimeout: 5000 });

// jsdom does not implement media loading. Components call load() on mount; the tests check
// behaviour, not playback, so an empty implementation keeps the run quiet.
if (typeof HTMLMediaElement !== 'undefined') {
  HTMLMediaElement.prototype.load = () => {};
}

// The player loads hls.js only where Media Source Extensions exist (the check is for
// ManagedMediaSource, which the MSE live path does not look at, so MediaSource stays absent here).
// Tests that play HLS through hls.js rely on that check passing; hls-native.test.tsx removes it.
Object.defineProperty(window, 'ManagedMediaSource', { value: class {}, configurable: true, writable: true });
