/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { availableParallelism } from 'node:os'
import path from 'node:path'

// Dev gateway target: override with AGENTOS_GATEWAY (e.g. http://127.0.0.1:18999)
// when the default gateway port is taken by another instance.
const gateway = process.env.AGENTOS_GATEWAY ?? 'http://127.0.0.1:18791'
const gatewayWs = gateway.replace(/^http/, 'ws')

// Prod build uses relative asset URLs. The gateway supplies a runtime <base>
// whose href points at {base_path}/static/dist/ and whose
// data-agentos-control-base value supplies React Router's mount path.
// Dev server: serve under /control/ so the router basename (/control) and the
// bootstrap URL (/control/api/bootstrap) line up exactly like production.
export default defineConfig(({ command }) => ({
  plugins: [react(), tailwindcss()],
  base: command === 'serve' ? '/control/' : './',
  resolve: { alias: { '@': path.resolve(__dirname, 'src') } },
  build: {
    outDir: path.resolve(__dirname, '../src/agentos/gateway/static/dist'),
    emptyOutDir: true,
  },
  server: {
    proxy: {
      '/ws': { target: gatewayWs, ws: true },
      '/control/api': { target: gateway, changeOrigin: true },
      // Approval REST routes are registered at the gateway ROOT (app.py:535-537),
      // NOT under /control — the approval-monitor service polls GET /api/approvals
      // and POSTs /api/approvals/resolve. Without this the dev server 404s them
      // and the approvals view / global prompt appear broken.
      '/api': { target: gateway, changeOrigin: true },
      // The truth badge reads the gateway's readiness probe (root-absolute too).
      '/ready': { target: gateway, changeOrigin: true },
    },
  },
  test: {
    environment: 'jsdom',
    // Concurrent jsdom suites can exhaust memory and stall unrelated UI waits.
    maxWorkers: Math.min(3, Math.max(1, availableParallelism() - 1)),
    setupFiles: ['src/test/setup.ts'],
    globals: false,
    passWithNoTests: true,
  },
}))
