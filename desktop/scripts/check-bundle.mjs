#!/usr/bin/env node
/**
 * Checks what `electron-vite build` wrote to out/ against package.json.
 *
 * electron-builder copies every `dependencies` package, with its whole tree,
 * into app.asar, while Vite already inlines everything the renderer uses. So
 * `dependencies` must hold exactly the packages the packaged main loads at
 * runtime, and everything else belongs in `devDependencies`:
 *
 *   - a package main imports that is not in `dependencies` would be missing
 *     from the packaged app (it fails at launch, or at the first update check
 *     for electron-updater, which main loads lazily);
 *   - a `dependencies` entry main never imports ships for nothing.
 *
 * The preload runs sandboxed (`sandbox: true`, src/main/window.ts): its
 * `require` knows only `electron` and a few Node polyfills, never
 * node_modules or a second file. So it may load nothing else at all.
 *
 * It also keeps what each HTML page under out/renderer loads at startup (its
 * entry script and every chunk that imports statically) under its budget in
 * RENDERER_BUDGETS, and fails when one of those files is not there. Raise a
 * budget in the same change that needs it, and say why in the pull request.
 *
 * And it fails when out/LICENSES.txt, the license texts the app carries, is
 * missing or incomplete (scripts/license-bundle.mjs).
 *
 *   node scripts/check-bundle.mjs [--budget=warn] [root]   # root defaults to desktop/
 *
 * --budget=warn (the release workflow) prints budget errors as GitHub Actions
 * warnings and exits 0 on them; every other error still fails.
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { builtinModules } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { checkLicenseBundle } from './license-bundle.mjs'

/**
 * Bytes of JavaScript each renderer page loads before it runs, keyed by the
 * HTML file under out/renderer. index.html loaded 3,289,782 bytes when this
 * was set: the budget leaves about 310 kB (9%) for growth, and still fails if
 * the lazy PdfView chunk (452 kB, pdfjs-dist) or a library that size ends up
 * in the startup closure.
 */
export const RENDERER_BUDGETS = { 'index.html': 3_600_000 }

/**
 * What a sandboxed preload's `require` provides: Electron's renderer modules
 * and the events, timers and url polyfills.
 */
const SANDBOX_PRELOAD_MODULES = new Set([
  'electron',
  'electron/common',
  'electron/renderer',
  ...['events', 'timers', 'url'].flatMap((name) => [name, `node:${name}`]),
])

const builtins = new Set(builtinModules)

// A string or template literal without substitutions; group 2 is its text.
const STRING = String.raw`(["'\`])((?:(?!\1)[^\\\n$]|\\.|\$(?!\{))*)\1`
const escape = (name) => name.replace(/\$/g, '\\$')

/**
 * A pattern for every expression that is `createRequire`: minifiers rename
 * the local binding (`import{createRequire as Ks}from"node:module"`,
 * `const{createRequire:Cr}=mod`), but never the imported name or the
 * property, so the aliases are read from there, and `mod.createRequire`
 * matches whatever `mod` is called.
 */
function createRequireCallee(code) {
  const callees = new Set(['createRequire'])
  for (const [, as, colon] of code.matchAll(
    /\bcreateRequire(?:\s+as\s+([\w$]+)|\s*:\s*([\w$]+))/g,
  )) {
    callees.add(as ?? colon)
  }
  const names = [...callees].map(escape).join('|')
  return String.raw`(?:(?<![\w$.])(?:${names})|[\w$]+\s*\.\s*createRequire)`
}

/**
 * Module specifiers a bundle loads at runtime: static and dynamic imports,
 * `require()`, and calls through a `createRequire(...)` result (how main
 * loads electron-updater, and the require electron-vite injects into ESM main
 * bundles), however the minifier named it. Also returns `computed`: loads
 * whose specifier is not a string literal, which no static check can follow.
 *
 * A createRequire result is followed when it is called inline or through the
 * variable it is first assigned to; passing it on (to a helper, another
 * variable) hides the calls from this check.
 */
export function analyzeRuntimeLoads(code) {
  const patterns = [
    /(?:^|[\s;})])(?:import|export)\b[^;'"`]*?\bfrom\s*["']([^"']+)["']/g,
    /(?:^|[\s;})])import\s*["']([^"']+)["']/g,
    /\bimport\s*\(\s*["']([^"']+)["']\s*\)/g,
    /\brequire\s*\(\s*["']([^"']+)["']\s*\)/g,
  ]
  const callee = createRequireCallee(code)
  const made = String.raw`${callee}\s*\([^()]*\)`
  // createRequire(...)("pkg"), any name, and anything called on import.meta.url.
  const inline = [String.raw`${made}\s*\(\s*`, String.raw`\(\s*import\.meta\.url\s*\)\s*\(\s*`]
  // `const req = createRequire(import.meta.url)`, then `req("pkg")` anywhere.
  const bound = [...code.matchAll(new RegExp(String.raw`([\w$]+)\s*=\s*${made}`, 'g'))].map(
    ([, name]) => String.raw`(?<![\w$.])${escape(name)}\s*\(\s*`,
  )
  for (const prefix of [...inline, ...bound]) {
    patterns.push(new RegExp(String.raw`${prefix}${STRING}\s*\)`, 'g'))
  }
  const found = new Set()
  for (const pattern of patterns) {
    for (const match of code.matchAll(pattern)) found.add(match.at(-1))
  }
  // Keyed by where the call's argument starts: both inline patterns can
  // match one call.
  const computed = new Map()
  for (const prefix of [...inline, String.raw`(?<![\w$.])import\s*\(\s*`]) {
    const pattern = new RegExp(String.raw`${prefix}(?![\s"']|\`[^\`$]*\`)`, 'g')
    for (const match of code.matchAll(pattern)) {
      const end = match.index + match[0].length
      const call = match[0].replace(/\s+/g, '')
      if (call.length > (computed.get(end)?.length ?? 0)) computed.set(end, call)
    }
  }
  return { specifiers: [...found].sort(), computed: [...computed.values()] }
}

/** The specifiers alone; see analyzeRuntimeLoads. */
export function runtimeSpecifiers(code) {
  return analyzeRuntimeLoads(code).specifiers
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

/**
 * The scripts an HTML page loads before it runs, relative to its directory:
 * module scripts and `<link rel="modulepreload">` targets.
 */
export function htmlScripts(html) {
  const scripts = []
  for (const [tag] of html.matchAll(/<(?:script|link)\b[^>]*>/g)) {
    const isModule = /^<script\b/.test(tag) && /\btype=["']module["']/.test(tag)
    const isPreload = /^<link\b/.test(tag) && /\brel=["']modulepreload["']/.test(tag)
    const src = /\b(?:src|href)=["']([^"']+)["']/.exec(tag)
    if ((isModule || isPreload) && src) scripts.push(src[1])
  }
  return scripts
}

/**
 * Every file `entries` load before the page runs: themselves and, through
 * static imports only, every chunk they pull in. `import()` stays lazy.
 * Entries resolve against `pageDir`, imports against the importing file, and
 * a leading `/` against `rendererDir`. `missing` lists what is loaded but not
 * there, as `[file, loaded by]`: a page that would fail to start.
 */
export function startupClosure(rendererDir, entries, pageDir = rendererDir) {
  const resolve = (from, specifier) => {
    const file = specifier.replace(/[?#].*$/, '')
    return file.startsWith('/') ? path.join(rendererDir, file.slice(1)) : path.resolve(from, file)
  }
  const seen = new Set()
  const files = []
  const missing = []
  const pending = entries.map((entry) => [resolve(pageDir, entry), null])
  while (pending.length) {
    const [file, loadedBy] = pending.pop()
    if (seen.has(file)) continue
    seen.add(file)
    if (!existsSync(file) || !statSync(file).isFile()) {
      missing.push([file, loadedBy])
      continue
    }
    files.push(file)
    const code = readFileSync(file, 'utf8')
    for (const pattern of [
      /(?:^|[\s;})])(?:import|export)\b[^;'"`]*?\bfrom\s*["']([^"']+)["']/g,
      /(?:^|[\s;})])import\s*["']([^"']+)["']/g,
    ]) {
      for (const [, specifier] of code.matchAll(pattern)) {
        if (/^[./]/.test(specifier)) pending.push([resolve(path.dirname(file), specifier), file])
      }
    }
  }
  return { files: files.sort(), missing }
}

function filesUnder(dir) {
  if (!existsSync(dir)) return []
  return readdirSync(dir, { recursive: true })
    .map((name) => path.join(dir, String(name)))
    .filter((file) => /\.[cm]?js$/.test(file) && statSync(file).isFile())
}

/** Runs every check against `root` (a desktop/ checkout after a build). */
export function checkBundle(root, budgets = RENDERER_BUDGETS) {
  const pkg = JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'))
  const declared = new Set(Object.keys(pkg.dependencies ?? {}))
  const errors = []
  const computedError = (file, call) =>
    `${file} loads a module through \`${call}…\` with a computed specifier, which this check cannot follow. Load it with a string literal.`

  const imported = new Map()
  for (const file of filesUnder(path.join(root, 'out', 'main'))) {
    const relative = path.relative(root, file)
    const { specifiers, computed } = analyzeRuntimeLoads(readFileSync(file, 'utf8'))
    for (const call of computed) errors.push(computedError(relative, call))
    for (const specifier of specifiers) {
      const name = packageOf(specifier)
      if (name && !imported.has(name)) imported.set(name, relative)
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
        `"${name}" is in package.json dependencies, but out/main never loads it: electron-builder would ship it in app.asar for nothing. Move it to devDependencies (Vite bundles what the renderer and preload use).`,
      )
    }
  }

  for (const file of filesUnder(path.join(root, 'out', 'preload'))) {
    const relative = path.relative(root, file)
    const { specifiers, computed } = analyzeRuntimeLoads(readFileSync(file, 'utf8'))
    for (const call of computed) errors.push(computedError(relative, call))
    for (const specifier of specifiers) {
      if (SANDBOX_PRELOAD_MODULES.has(specifier)) continue
      errors.push(
        `${relative} loads "${specifier}", but the preload runs sandboxed (src/main/window.ts), where require() has only electron, events, timers and url: no node_modules, no other built-in, no second file. Bundle it into the single preload file or drop it.`,
      )
    }
  }

  errors.push(...checkLicenseBundle(root))

  // Over a budget, or a page without one: fatal in PR CI, a warning in the
  // release (--budget=warn), which should not stop over a few kB.
  const budgetErrors = []
  const rendererDir = path.join(root, 'out', 'renderer')
  const posix = (file) => path.relative(rendererDir, file).split(path.sep).join('/')
  const pages = readdirSync(rendererDir, { recursive: true })
    .map((name) => String(name).split(path.sep).join('/'))
    .filter((name) => name.endsWith('.html'))
  const renderer = []
  for (const page of pages.sort()) {
    const pagePath = path.join(rendererDir, page)
    const entries = htmlScripts(readFileSync(pagePath, 'utf8'))
    if (!entries.length) {
      errors.push(`out/renderer/${page} loads no module script.`)
      continue
    }
    const { files, missing } = startupClosure(rendererDir, entries, path.dirname(pagePath))
    for (const [file, loadedBy] of missing) {
      const by = loadedBy ? `, imported by ${posix(loadedBy)}` : ''
      errors.push(
        `out/renderer/${page} loads ${posix(file)}${by}, which is not in out/renderer: the page would fail to start. Check the path the build wrote.`,
      )
    }
    const bytes = files.reduce((sum, file) => sum + statSync(file).size, 0)
    const budget = budgets[page]
    const chunks = files.map(posix)
    renderer.push({ page, chunks, bytes, budget })
    if (budget === undefined) {
      budgetErrors.push(
        `out/renderer/${page} has no startup budget. Add it to RENDERER_BUDGETS in scripts/check-bundle.mjs (it loads ${bytes} bytes today).`,
      )
    } else if (bytes > budget) {
      budgetErrors.push(
        `out/renderer/${page} loads ${bytes} bytes of JavaScript at startup (${chunks.join(', ')}), over its ${budget}-byte budget. Find what grew, and load it lazily (React.lazy or import()) if the page does not need it to start. If it does, raise RENDERER_BUDGETS['${page}'] in scripts/check-bundle.mjs and say why in the pull request; the tests read the budget from there.`,
      )
    }
  }
  return { errors, budgetErrors, imported: [...imported.keys()].sort(), renderer }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  const warnOnBudget = args.includes('--budget=warn')
  const unknown = args.filter((arg) => arg.startsWith('--') && arg !== '--budget=warn')
  if (unknown.length) {
    console.error(
      `error: unknown option ${unknown.join(' ')} (usage: check-bundle.mjs [--budget=warn] [root])`,
    )
    process.exit(2)
  }
  const root = path.resolve(
    args.find((arg) => !arg.startsWith('--')) ??
      path.join(path.dirname(fileURLToPath(import.meta.url)), '..'),
  )
  const result = checkBundle(root)
  console.log(`main loads: ${result.imported.join(', ') || '(no packages)'}`)
  for (const { page, chunks, bytes, budget } of result.renderer) {
    console.log(
      `renderer ${page}: ${bytes} bytes at startup (budget ${budget ?? 'none'}): ${chunks.join(', ')}`,
    )
  }
  // `::warning::` is a GitHub Actions annotation: it shows on the run page.
  const fatal = warnOnBudget ? result.errors : [...result.errors, ...result.budgetErrors]
  if (warnOnBudget) for (const warning of result.budgetErrors) console.log(`::warning::${warning}`)
  for (const error of fatal) console.error(`error: ${error}`)
  process.exit(fatal.length ? 1 : 0)
}
