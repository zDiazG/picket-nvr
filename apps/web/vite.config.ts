import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { mockHub } from './mock/plugin.ts';

const HUB = process.env.PICKET_HUB ?? 'http://127.0.0.1:18800';
const mock = process.env.PICKET_MOCK === '1';

export default defineConfig({
  plugins: [react(), tailwindcss(), ...(mock ? [mockHub()] : [])],
  server: {
    host: '127.0.0.1',
    port: 5173,
    // In mock mode the plugin answers /api/v1 itself; otherwise proxy to the hub.
    proxy: mock ? undefined : { '/api': { target: HUB, changeOrigin: false, ws: true } },
  },
  build: {
    sourcemap: false,
    target: 'es2022',
    chunkSizeWarningLimit: 1000,
    // Vendor chunks keep hls.js and React cacheable across app releases. hls.js is still
    // needed by the landing page, so it stays on the initial path.
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            { name: 'vendor-hls', test: /node_modules[\\/]hls\.js[\\/]/, priority: 20 },
            { name: 'vendor-react', test: /node_modules[\\/](react|react-dom|react-router|scheduler|react-router-dom)[\\/]/, priority: 10 },
          ],
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    env: { TZ: 'UTC' },
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
