// @vitest-environment node
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { afterEach, beforeAll, describe, expect, it } from 'vitest'

const script = path.resolve(__dirname, '../../scripts/check-bundle.mjs')

interface CheckBundleModule {
  RENDERER_BUDGETS: Record<string, number>
  checkBundle: (
    root: string,
    budgets?: Record<string, number>,
  ) => {
    errors: string[]
    budgetErrors: string[]
    renderer: { page: string; chunks: string[]; bytes: number; budget?: number }[]
  }
}

// The budget comes from the script, so raising it there is the whole change.
let mod: CheckBundleModule
let BUDGET: number
beforeAll(async () => {
  mod = (await import(pathToFileURL(script).href)) as CheckBundleModule
  BUDGET = mod.RENDERER_BUDGETS['index.html']!
})

interface Fixture {
  dependencies: Record<string, string>
  main: string
  preload?: string
  entryBytes?: number
  /** Extra files under out/, e.g. a second HTML entry and its chunks. */
  files?: Record<string, string | Buffer>
}

let roots: string[] = []
afterEach(() => {
  for (const root of roots) rmSync(root, { recursive: true, force: true })
  roots = []
})

const page = (src: string, extra = '') =>
  `<script type="module" crossorigin src="${src}"></script>${extra}`

/** A desktop/ root with package.json and the out/ tree a build writes. */
function fixture({ dependencies, main, preload, entryBytes = 1000, files = {} }: Fixture): string {
  const repo = mkdtempSync(path.join(os.tmpdir(), 'check-bundle-'))
  roots.push(repo)
  const root = path.join(repo, 'desktop')
  const write = (file: string, content: string | Buffer) => {
    mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
    writeFileSync(path.join(root, file), content)
  }
  write('package.json', JSON.stringify({ dependencies }))
  write('out/main/index.js', main)
  write('out/preload/index.cjs', preload ?? '"use strict";const t=require("electron");')
  write('out/renderer/index.html', page('./assets/index-abc.js'))
  write('out/renderer/assets/index-abc.js', Buffer.alloc(entryBytes, 0x20))
  write('out/renderer/assets/PdfView-def.js', 'import "pdfjs-dist";')
  write('../LICENSE', 'AgentOS license.\n')
  write('../NOTICE', 'AgentOS notice.\n')
  const packages = Object.keys(dependencies).map((name) => `Package: ${name}@1.0.0\n`)
  write('out/LICENSES.txt', ['AgentOS license.\nAgentOS notice.\n', ...packages].join('\n'))
  for (const [file, content] of Object.entries(files)) write(`out/${file}`, content)
  return root
}

function check(root: string, options: string[] = []) {
  const run = spawnSync('node', [script, ...options, root], { encoding: 'utf8' })
  return { status: run.status, stdout: run.stdout, stderr: run.stderr }
}

// How the shipped main bundle loads its packages (electron-vite ES output,
// whitespace kept): the minifier renames the createRequire import, and
// electron-vite injects an (unused) require through the default import.
const shippedMain = `import { app as b } from "electron";
import { is as Q, electronApp as Y } from "@electron-toolkit/utils";
import { readFileSync as o } from "node:fs";
import { fileURLToPath as Fe } from "node:url";
import { createRequire as Ks } from "node:module";
import Xs from "node:module";
const Rl = Fe(import.meta.url), Ll = Xs.createRequire(import.meta.url);
switch (k) {
  case "import":
    break;
}
const key = Buffer.from("agentos/device-connect/v1\\0");
const d = Rl("not-a-require");
async function check() {
  const { autoUpdater: t } = Ks(import.meta.url)("electron-updater");
}
`

const runtimeDeps = { '@electron-toolkit/utils': '^4.0.0', 'electron-updater': '^6.8.9' }

describe('scripts/check-bundle.mjs', () => {
  it('passes when dependencies are exactly what main loads', () => {
    const result = check(fixture({ dependencies: runtimeDeps, main: shippedMain }))
    expect(result.stderr).toBe('')
    expect(result.status).toBe(0)
    expect(result.stdout).toContain('main loads: @electron-toolkit/utils, electron-updater')
    expect(result.stdout).toContain(
      `renderer index.html: 1000 bytes at startup (budget ${BUDGET}): assets/index-abc.js`,
    )
  })

  it('fails when main loads a package that is only a devDependency', () => {
    const main = `${shippedMain}import{marked as m}from"marked";const h=await import("highlight.js/lib/core");`
    const result = check(fixture({ dependencies: runtimeDeps, main }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('out/main/index.js loads "marked" at runtime')
    expect(result.stderr).toContain('out/main/index.js loads "highlight.js" at runtime')
  })

  it('follows createRequire however the minifier named it', () => {
    // A renamed named import bound to a variable, the injected default-import
    // require, a destructured alias, and a plain call on import.meta.url.
    const main = [
      shippedMain,
      'import{join as j,createRequire as Qe}from"node:module";const n=Qe(import.meta.url);n("zod");',
      'Ll("yaml");',
      'const{createRequire:Cr}=Xs;Cr(import.meta.url)("ws");',
      'const t=Ks(import.meta.url);t(`chalk`);',
    ].join('\n')
    const result = check(fixture({ dependencies: runtimeDeps, main }))
    expect(result.status).toBe(1)
    for (const name of ['zod', 'yaml', 'ws', 'chalk']) {
      expect(result.stderr).toContain(`out/main/index.js loads "${name}" at runtime`)
    }
    expect(result.stderr).not.toContain('not-a-require')
  })

  it('fails on a createRequire or import() it cannot read the specifier of', () => {
    const main = `${shippedMain}const p=Ks(import.meta.url)(name);const q=await import(mod);`
    const result = check(fixture({ dependencies: runtimeDeps, main }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('Ks(import.meta.url)(…` with a computed specifier')
    expect(result.stderr).toContain('import(…` with a computed specifier')
  })

  it('allows the sandboxed preload only electron and the sandbox polyfills', () => {
    const ok = check(
      fixture({
        dependencies: runtimeDeps,
        main: shippedMain,
        preload:
          '"use strict";const t=require("electron"),e=require("events"),u=require("node:url");',
      }),
    )
    expect(ok.stderr).toBe('')
    expect(ok.status).toBe(0)

    // Even a runtime dependency: externalised, the sandbox could not load it.
    const preload =
      '"use strict";const t=require("electron"),u=require("@electron-toolkit/utils"),f=require("fs"),c=require("./chunk.cjs");'
    const result = check(fixture({ dependencies: runtimeDeps, main: shippedMain, preload }))
    expect(result.status).toBe(1)
    for (const specifier of ['@electron-toolkit/utils', 'fs', './chunk.cjs']) {
      expect(result.stderr).toContain(
        `out/preload/index.cjs loads "${specifier}", but the preload runs sandboxed`,
      )
    }
  })

  it('fails when a dependency is never loaded by main', () => {
    const dependencies = { ...runtimeDeps, react: '^19.2.8', 'pdfjs-dist': '^6.5.438' }
    const result = check(fixture({ dependencies, main: shippedMain }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('"react" is in package.json dependencies, but out/main never')
    // A renderer chunk importing it does not count: Vite bundled it already.
    expect(result.stderr).toContain('"pdfjs-dist" is in package.json dependencies, but out/main')
  })

  it('fails when the renderer startup is over the budget, and not at it', () => {
    const atBudget = check(
      fixture({ dependencies: runtimeDeps, main: shippedMain, entryBytes: BUDGET }),
    )
    expect(atBudget.status).toBe(0)
    const over = check(
      fixture({ dependencies: runtimeDeps, main: shippedMain, entryBytes: BUDGET + 1 }),
    )
    expect(over.status).toBe(1)
    expect(over.stderr).toContain(
      `out/renderer/index.html loads ${BUDGET + 1} bytes of JavaScript at startup (assets/index-abc.js), over its ${BUDGET}-byte budget`,
    )
    expect(over.stderr).toContain(
      "raise RENDERER_BUDGETS['index.html'] in scripts/check-bundle.mjs",
    )
  })

  it('only warns about the budget with --budget=warn, and still fails on the rest', () => {
    const root = fixture({ dependencies: runtimeDeps, main: shippedMain, entryBytes: BUDGET + 1 })
    const warned = check(root, ['--budget=warn'])
    expect(warned.stderr).toBe('')
    expect(warned.status).toBe(0)
    expect(warned.stdout).toContain(
      `::warning::out/renderer/index.html loads ${BUDGET + 1} bytes of JavaScript at startup`,
    )

    const preload = '"use strict";const t=require("electron"),f=require("fs");'
    const broken = fixture({
      dependencies: runtimeDeps,
      main: shippedMain,
      preload,
      entryBytes: BUDGET + 1,
    })
    const result = check(broken, ['--budget=warn'])
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('out/preload/index.cjs loads "fs"')
    expect(result.stderr).not.toContain('over its')
    expect(result.stdout).toContain('::warning::out/renderer/index.html loads')

    expect(check(root, ['--budget=off']).status).toBe(2)
  })

  it('budgets each HTML entry with the chunks it imports statically, not the lazy ones', () => {
    const files = {
      // index.html: entry -> shared chunk (static), PdfView (lazy), plus a
      // modulepreload link; quick-ask/index.html, in a subfolder like the
      // ones Vite writes for nested entries: its own entry -> the same chunk.
      'renderer/index.html': page(
        './assets/index-abc.js',
        '<link rel="modulepreload" crossorigin href="./assets/vendor-p.js">',
      ),
      'renderer/assets/index-abc.js': `import{a as s}from"./shared-1.js";const l=()=>import("./PdfView-def.js");${' '.repeat(100)}`,
      'renderer/assets/shared-1.js': `import"./leaf-2.js";export const a=1;${' '.repeat(1000)}`,
      'renderer/assets/leaf-2.js': ' '.repeat(10),
      'renderer/assets/vendor-p.js': ' '.repeat(7),
      'renderer/quick-ask/index.html': page('../assets/quick-ask-q.js'),
      'renderer/assets/quick-ask-q.js': `import{a}from"./shared-1.js";`,
    }
    const root = fixture({ dependencies: runtimeDeps, main: shippedMain, files })
    const size = (code: string) => Buffer.byteLength(code)
    const shared = size(files['renderer/assets/shared-1.js']) + 10
    const index = size(files['renderer/assets/index-abc.js']) + shared + 7
    const quickAsk = size(files['renderer/assets/quick-ask-q.js']) + shared

    const fits = mod.checkBundle(root, { 'index.html': index, 'quick-ask/index.html': quickAsk })
    expect(fits.errors).toEqual([])
    expect(fits.budgetErrors).toEqual([])
    expect(fits.renderer).toEqual([
      {
        page: 'index.html',
        chunks: [
          'assets/index-abc.js',
          'assets/leaf-2.js',
          'assets/shared-1.js',
          'assets/vendor-p.js',
        ],
        bytes: index,
        budget: index,
      },
      {
        page: 'quick-ask/index.html',
        chunks: ['assets/leaf-2.js', 'assets/quick-ask-q.js', 'assets/shared-1.js'],
        bytes: quickAsk,
        budget: quickAsk,
      },
    ])

    // The shared chunk counts against both pages.
    const tight = mod.checkBundle(root, {
      'index.html': index,
      'quick-ask/index.html': quickAsk - 1,
    })
    expect(tight.errors).toEqual([])
    expect(tight.budgetErrors).toEqual([
      expect.stringContaining(`out/renderer/quick-ask/index.html loads ${quickAsk} bytes`),
    ])

    // A new page needs its own budget.
    const result = check(root)
    expect(result.status).toBe(1)
    expect(result.stderr).toContain(
      `out/renderer/quick-ask/index.html has no startup budget. Add it to RENDERER_BUDGETS`,
    )
  })

  it('fails when a page loads a script that is not there', () => {
    const files = {
      // A dangling entry, a static import of a missing chunk, and a query
      // string on a chunk that exists (the browser loads the file).
      'renderer/index.html': page('./assets/index-abc.js', page('./assets/gone-1.js')),
      'renderer/assets/index-abc.js': `import"./shared-1.js?v=1";import{b}from"./missing-2.js";`,
      'renderer/assets/shared-1.js': 'export const a=1;',
    }
    const root = fixture({ dependencies: runtimeDeps, main: shippedMain, files })
    const result = check(root, ['--budget=warn'])
    expect(result.status).toBe(1)
    expect(result.stderr).toContain(
      'out/renderer/index.html loads assets/gone-1.js, which is not in out/renderer',
    )
    expect(result.stderr).toContain(
      'out/renderer/index.html loads assets/missing-2.js, imported by assets/index-abc.js, which is not in out/renderer',
    )
    expect(result.stderr).not.toContain('shared-1.js')
    // The chunk behind the query string is measured.
    expect(result.stdout).toContain(`(budget ${BUDGET}): assets/index-abc.js, assets/shared-1.js`)
  })
})
