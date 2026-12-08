#!/usr/bin/env node
/**
 * Checks what `electron-vite build` wrote to out/ against package.json.
 *
 * electron-builder copies every `dependencies` package, with its whole tree,
 * into app.asar, while Vite already inlines everything the renderer uses. So
 * `dependencies` must hold exactly the packages the packaged main and preload
 * load at runtime, and everything else belongs in `devDependencies`:
 *
 *   - a package main/preload import that is not in `dependencies` would be
 *     missing from the packaged app (it fails at launch, or at the first
 *     update check for electron-updater, which main loads lazily);
 *   - a `dependencies` entry main/preload never import ships for nothing.
 *
 * It also keeps the renderer's entry script, which every window parses at
 * startup, under RENDERER_ENTRY_BUDGET. Raise the budget in the same change
 * that needs it, and say why in the pull request.
 *
 *   node scripts/check-bundle.mjs [root]   # root defaults to desktop/
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { builtinModules } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

/** Bytes; the minified entry was 3,289,782 bytes when this was set. */
export const RENDERER_ENTRY_BUDGET = 3_400_000

const builtins = new Set(builtinModules)

/**
 * Module specifiers a bundle loads at runtime: static and dynamic imports,
 * `require()`, and calls through a `createRequire(import.meta.url)` result
 * (how main loads electron-updater, and the require electron-vite injects into
 * ESM main bundles), minified or not.
 */
export function runtimeSpecifiers(code) {
  const patterns = [
    /(?:^|[\s;})])(?:import|export)\b[^;'"`]*?\bfrom\s*["']([^"']+)["']/g,
    /(?:^|[\s;})])import\s*["']([^"']+)["']/g,
    /\bimport\s*\(\s*["']([^"']+)["']\s*\)/g,
    /\brequire\s*\(\s*["']([^"']+)["']\s*\)/g,
    /\(\s*import\.meta\.url\s*\)\s*\(\s*["']([^"']+)["']\s*\)/g,
  ]
  // `const req = createRequire(import.meta.url)` (or `mod.createRequire(...)`),
  // then `req("pkg")` anywhere in the file.
  for (const [, name] of code.matchAll(
    /\b([\w$]+)\s*=\s*(?:[\w$]+\.)?createRequire\s*\(\s*import\.meta\.url\s*\)/g,
  )) {
    const escaped = name.replace(/\$/g, '\\$')
    patterns.push(new RegExp(`(?<![\\w$.])${escaped}\\s*\\(\\s*["']([^"']+)["']\\s*\\)`, 'g'))
  }
  const found = new Set()
  for (const pattern of patterns) {
    for (const [, specifier] of code.matchAll(pattern)) found.add(specifier)
  }
  return [...found].sort()
}

/**
 * The npm package a specifier loads, or null for relative paths, Node
 * built-ins and Electron itself (which the runtime provides).
 */
export function packageOf(specifier) {
  if (/^[./]/.test(specifier) || /^[a-z]+:/.test(specifier)) return null
  const parts = specifier.split('/')
  const name = specifier.startsWith('@') ? parts.slice(0, 2).join('/') : parts[0]
  if (name === 'electron' || builtins.has(name)) return null
  return name
}

/** The script index.html loads as the renderer's entry, relative to out/renderer. */
export function rendererEntry(html) {
  const match = /<script\b[^>]*\btype=["']module["'][^>]*\bsrc=["']([^"']+)["']/.exec(html)
  return match ? match[1].replace(/^\.\//, '') : null
}

function filesUnder(dir) {
  return readdirSync(dir, { recursive: true })
    .map((name) => path.join(dir, String(name)))
    .filter((file) => /\.[cm]?js$/.test(file) && statSync(file).isFile())
}

/** Runs every check against `root` (a desktop/ checkout after a build). */
export function checkBundle(root, budget = RENDERER_ENTRY_BUDGET) {
  const pkg = JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'))
  const declared = new Set(Object.keys(pkg.dependencies ?? {}))
  const errors = []

  const imported = new Map()
  for (const target of ['main', 'preload']) {
    for (const file of filesUnder(path.join(root, 'out', target))) {
      for (const specifier of runtimeSpecifiers(readFileSync(file, 'utf8'))) {
        const name = packageOf(specifier)
        if (name && !imported.has(name)) imported.set(name, path.relative(root, file))
      }
    }
  }
  for (const [name, file] of imported) {
    if (!declared.has(name)) {
      errors.push(
        `${file} loads "${name}" at runtime, but it is not in package.json dependencies, so the packaged app would not have it.`,
      )
    }
  }
  for (const name of declared) {
    if (!imported.has(name)) {
      errors.push(
        `"${name}" is in package.json dependencies, but neither out/main nor out/preload loads it: electron-builder would ship it in app.asar for nothing. Move it to devDependencies (Vite bundles what the renderer uses).`,
      )
    }
  }

  const rendererDir = path.join(root, 'out', 'renderer')
  const entry = rendererEntry(readFileSync(path.join(rendererDir, 'index.html'), 'utf8'))
  let entryBytes = null
  if (!entry) {
    errors.push('out/renderer/index.html loads no module script.')
  } else {
    entryBytes = statSync(path.join(rendererDir, entry)).size
    if (entryBytes > budget) {
      errors.push(
        `The renderer entry out/renderer/${entry} is ${entryBytes} bytes, over the ${budget}-byte budget (scripts/check-bundle.mjs RENDERER_ENTRY_BUDGET). Load the new code lazily, or raise the budget and say why.`,
      )
    }
  }
  return { errors, imported: [...imported.keys()].sort(), entry, entryBytes, budget }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const root = path.resolve(
    process.argv[2] ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..'),
  )
  const result = checkBundle(root)
  console.log(`main/preload load: ${result.imported.join(', ') || '(no packages)'}`)
  if (result.entryBytes !== null) {
    console.log(
      `renderer entry: ${result.entry} ${result.entryBytes} bytes (budget ${result.budget})`,
    )
  }
  for (const error of result.errors) console.error(`error: ${error}`)
  process.exit(result.errors.length ? 1 : 0)
}
