/// <reference types="vitest/config" />
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      // ESM-safe (the package is "type": "module"): no __dirname, which the
      // config's native loader does not provide.
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://localhost:8000',
      '/mcp': 'http://localhost:8000',
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: true,
    // Each jsdom environment is memory-hungry; the default worker count on a
    // many-core machine exhausts the V8 heap. 4 keeps the suite reliable and
    // still parallel (CI runners have fewer cores anyway).
    maxWorkers: 4,
    // Coverage thresholds run in CI via `npm run test:coverage`; they are
    // scoped by glob so a whole area cannot silently lose its tests while the
    // global average stays green. Every floor sits a few points below the
    // measured value (see frontend coverage report) so CI is not flaky.
    // api.ts/hooks.ts are large accessors whose suites are still growing, so
    // they get a regression floor (70/58) until they reach the 80/80 target
    // already held by the small, fully covered modules.
    coverage: {
      provider: 'v8',
      reporter: ['text', 'html'],
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/test/**', 'src/**/*.test.{ts,tsx}'],
      thresholds: {
        // Ratchet: api/hooks function coverage currently sits just under 60%,
        // so the floor is pinned at the measured level until its suites grow.
        'src/lib/{api,hooks}.ts': { lines: 70, functions: 58 },
        'src/lib/{context,themes,utils,version,motion}.{ts,tsx}': { lines: 80, functions: 80 },
        // Directory floors: measured 73.4% lines / 67.3% functions across all
        // of components (incl. history/settings/ui), and 59.2% / 45.8% for pages.
        'src/components/**': { lines: 70, functions: 64 },
        'src/pages/**': { lines: 56, functions: 43 },
      },
    },
  },
})
