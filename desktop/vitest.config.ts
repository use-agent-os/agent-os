/// <reference types="vitest/config" />
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import { availableParallelism } from 'node:os'
import path from 'node:path'

// Same alias map as electron.vite.config.ts (renderer target).
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '~': path.resolve(__dirname, 'src/renderer/src'),
      '@': path.resolve(__dirname, '../frontend/src'),
      '@shared': path.resolve(__dirname, 'src/shared'),
    },
    dedupe: [
      'react',
      'react-dom',
      'zustand',
      'sonner',
      '@tanstack/react-query',
      'motion',
      'lucide-react',
    ],
  },
  test: {
    environment: 'jsdom',
    maxWorkers: Math.min(3, Math.max(1, availableParallelism() - 1)),
    setupFiles: ['src/renderer/src/test/setup.ts'],
    globals: false,
    // No passWithNoTests: CI's desktop job is a required check, so an
    // `include` glob that matches nothing must fail it, not pass with 0 tests.
    include: ['src/**/*.test.{ts,tsx}'],
  },
})
