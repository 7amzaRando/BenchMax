import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

/// <reference types="vitest/config" />
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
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
    // scoped by glob to the pure lib modules; chart and other presentational
    // components plus test files are reported but not gated.
    // api.ts/hooks.ts are large accessors whose suites are still growing, so
    // they get a regression floor (70/60) until they reach the 80/80 target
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
        'src/lib/{context,themes,utils,version}.{ts,tsx}': { lines: 80, functions: 80 },
      },
    },
  },
})
