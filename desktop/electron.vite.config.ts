import { defineConfig } from 'electron-vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'
import { licenseBundle } from './scripts/license-bundle.mjs'

const shared = path.resolve(__dirname, 'src/shared')
const rendererSrc = path.resolve(__dirname, 'src/renderer/src')
// The web console's source. The desktop renderer is a second frontend on the
// same gateway: it imports the console's transport, transcript and chat logic
// from here (alias `@/`, the console's own alias) and keeps its UI under `~/`.
const webSrc = path.resolve(__dirname, '../frontend/src')

/**
 * Packages the web modules import that must resolve to ONE copy from this
 * project, never from frontend/node_modules: React (hooks break with two
 * copies), stores, and everything with module-level singletons.
 */
const dedupe = [
  'react',
  'react-dom',
  'react-router',
  'zustand',
  'sonner',
  '@tanstack/react-query',
  'motion',
  'lucide-react',
  'marked',
  'dompurify',
  'highlight.js',
  'lightweight-charts',
  'class-variance-authority',
  '@radix-ui/react-slot',
  'clsx',
  'tailwind-merge',
]

/** Writes out/LICENSES.txt: one instance, so it sees what all three targets ship. */
const licenses = licenseBundle(__dirname)

/**
 * react-router's export map points every condition at its development build,
 * so a production bundle would ship its dev-only checks and warnings. Built
 * apps take the production build it ships beside it; `npm run dev` keeps the
 * development one. Exact match only: subpaths keep their own resolution.
 * The path is react-router's internal layout: re-check it when upgrading
 * (a moved file fails the build).
 */
const reactRouterProduction = {
  find: /^react-router$/,
  replacement: path.resolve(__dirname, 'node_modules/react-router/dist/production/index.mjs'),
}

// electron-vite turns minification off for every target by default. The
// release ships what `electron-vite build` writes, so minify it all (the
// renderer's CSS follows `minify`). No source maps: nothing collects stack
// traces from installed apps, and maps under out/ would be packaged into
// app.asar; reproduce a stack with `npm run dev` instead.
export default defineConfig(({ command }) => ({
  main: {
    plugins: [licenses],
    resolve: { alias: { '@shared': shared } },
    // Main loads its `dependencies` from app.asar at runtime, so they stay
    // external (scripts/check-bundle.mjs checks the two lists agree).
    build: { minify: true, externalizeDeps: true },
  },
  preload: {
    plugins: [licenses],
    resolve: { alias: { '@shared': shared } },
    // The window runs with `sandbox: true`, and sandboxed preload scripts must
    // be CommonJS: Electron will not load an ESM preload into a sandboxed
    // renderer. Keep the package ESM and emit just this bundle as .cjs.
    // Its require() cannot reach node_modules either, so packages are bundled
    // in rather than externalised like main's (scripts/check-bundle.mjs
    // fails on anything but electron and the sandbox's polyfills).
    build: {
      minify: true,
      externalizeDeps: false,
      rollupOptions: { output: { format: 'cjs' } },
    },
  },
  renderer: {
    plugins: [react(), tailwindcss(), licenses],
    resolve: {
      alias: [
        ...(command === 'build' ? [reactRouterProduction] : []),
        { find: '~', replacement: rendererSrc },
        { find: '@', replacement: webSrc },
        { find: '@shared', replacement: shared },
      ],
      dedupe,
    },
    build: { minify: true },
    // Vite refuses to serve files outside the project root in dev unless the
    // directory is allow-listed.
    server: { fs: { allow: [path.resolve(__dirname, '..')] } },
  },
}))
