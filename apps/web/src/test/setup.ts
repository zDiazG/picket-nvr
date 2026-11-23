import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

afterEach(() => cleanup());

// jsdom does not implement media loading. Components call load() on mount; the tests check
// behaviour, not playback, so an empty implementation keeps the run quiet.
if (typeof HTMLMediaElement !== 'undefined') {
  HTMLMediaElement.prototype.load = () => {};
}
