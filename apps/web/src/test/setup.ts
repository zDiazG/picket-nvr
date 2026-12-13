import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { afterEach } from 'vitest';

afterEach(() => cleanup());

// Route pages load on first visit. The first findBy in a file waits for that import, which takes
// longer than the 1 s default when the whole suite runs in parallel.
configure({ asyncUtilTimeout: 5000 });

// jsdom does not implement media loading. Components call load() on mount; the tests check
// behaviour, not playback, so an empty implementation keeps the run quiet.
if (typeof HTMLMediaElement !== 'undefined') {
  HTMLMediaElement.prototype.load = () => {};
}
