import { vi } from 'vitest';

export const loaded: string[] = [];
export const configs: unknown[] = [];

/** Stand-in for hls.js: records what the player loads, never touches media. */
export class FakeHls {
  static isSupported = () => true;
  static Events = { ERROR: 'hlsError', MANIFEST_PARSED: 'hlsManifestParsed', LEVEL_LOADED: 'hlsLevelLoaded', BUFFER_CODECS: 'hlsBufferCodecs' };
  static ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError' };
  playingDate: Date | null = null;
  handlers = new Map<string, (e: string, d: unknown) => void>();
  constructor(config: unknown) {
    configs.push(config);
    instances.push(this);
  }
  on(ev: string, fn: (e: string, d: unknown) => void) {
    this.handlers.set(ev, fn);
  }
  emit(ev: string, data: unknown) {
    this.handlers.get(ev)?.(ev, data);
  }
  loadSource(src: string) {
    loaded.push(src);
  }
  attachMedia() {}
  recoverMediaError = vi.fn();
  destroy = vi.fn();
}
export const instances: FakeHls[] = [];

export function resetHls() {
  loaded.length = 0;
  configs.length = 0;
  instances.length = 0;
}
