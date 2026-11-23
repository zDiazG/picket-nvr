import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { mockHub } from './mock/plugin.ts';

const HUB = process.env.WATCHPOST_HUB ?? 'http://127.0.0.1:18800';
const mock = process.env.WATCHPOST_MOCK === '1';

export default defineConfig({
  plugins: [react(), tailwindcss(), ...(mock ? [mockHub()] : [])],
  server: {
    host: '127.0.0.1',
    port: 5173,
    // In mock mode the plugin answers /api/v1 itself; otherwise proxy to the hub.
    proxy: mock ? undefined : { '/api': { target: HUB, changeOrigin: false, ws: true } },
  },
  // hls.js alone is about 500 kB; the page needs it to show anything, so one bundle is fine.
  build: { sourcemap: false, target: 'es2022', chunkSizeWarningLimit: 1000 },
  test: {
    environment: 'jsdom',
    env: { TZ: 'UTC' },
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
