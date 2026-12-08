// @vitest-environment node
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

const script = path.resolve(__dirname, '../../scripts/check-bundle.mjs')
const BUDGET = 3_400_000

interface Fixture {
  dependencies: Record<string, string>
  main: string
  preload?: string
  entryBytes?: number
}

let roots: string[] = []
afterEach(() => {
  for (const root of roots) rmSync(root, { recursive: true, force: true })
  roots = []
})

/** A desktop/ root with package.json and the out/ tree a build writes. */
function fixture({ dependencies, main, preload, entryBytes = 1000 }: Fixture): string {
  const root = mkdtempSync(path.join(os.tmpdir(), 'check-bundle-'))
  roots.push(root)
  const write = (file: string, content: string | Buffer) => {
    mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
    writeFileSync(path.join(root, file), content)
  }
  write('package.json', JSON.stringify({ dependencies }))
  write('out/main/index.js', main)
  write('out/preload/index.cjs', preload ?? '"use strict";const t=require("electron");')
  write(
    'out/renderer/index.html',
    '<script type="module" crossorigin src="./assets/index-abc.js"></script>',
  )
  write('out/renderer/assets/index-abc.js', Buffer.alloc(entryBytes, 0x20))
  write('out/renderer/assets/PdfView-def.js', 'import "pdfjs-dist";')
  return root
}

function check(root: string) {
  const run = spawnSync('node', [script, root], { encoding: 'utf8' })
  return { status: run.status, stdout: run.stdout, stderr: run.stderr }
}

// How the shipped main bundle loads its packages (electron-vite ES output,
// whitespace kept), including the lazy electron-updater require.
const shippedMain = `import { app as b } from "electron";
import { is as Q, electronApp as Y } from "@electron-toolkit/utils";
import { readFileSync as o } from "node:fs";
import Xs, { createRequire as Ks } from "node:module";
const Ll = Xs.createRequire(import.meta.url);
switch (k) {
  case "import":
    break;
}
const key = Buffer.from("agentos/device-connect/v1\\0");
async function check() {
  const { autoUpdater: t } = Ks(import.meta.url)("electron-updater");
}
`

const runtimeDeps = { '@electron-toolkit/utils': '^4.0.0', 'electron-updater': '^6.8.9' }

describe('scripts/check-bundle.mjs', () => {
  it('passes when dependencies are exactly what main and preload load', () => {
    const result = check(fixture({ dependencies: runtimeDeps, main: shippedMain }))
    expect(result.stderr).toBe('')
    expect(result.status).toBe(0)
    expect(result.stdout).toContain('main/preload load: @electron-toolkit/utils, electron-updater')
    expect(result.stdout).toContain(
      `renderer entry: assets/index-abc.js 1000 bytes (budget ${BUDGET})`,
    )
  })

  it('fails when main loads a package that is only a devDependency', () => {
    const main = `${shippedMain}import{marked as m}from"marked";const h=await import("highlight.js/lib/core");`
    const result = check(fixture({ dependencies: runtimeDeps, main }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('out/main/index.js loads "marked" at runtime')
    expect(result.stderr).toContain('out/main/index.js loads "highlight.js" at runtime')
  })

  it('sees packages loaded through an injected createRequire and from preload', () => {
    const main = `${shippedMain}const z = Ll("zod");`
    const preload = '"use strict";const t=require("electron"),u=require("@scope/pkg/sub");'
    const result = check(fixture({ dependencies: runtimeDeps, main, preload }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('loads "zod" at runtime')
    expect(result.stderr).toContain('out/preload/index.cjs loads "@scope/pkg" at runtime')
  })

  it('fails when a dependency is loaded by neither main nor preload', () => {
    const dependencies = { ...runtimeDeps, react: '^19.2.8', 'pdfjs-dist': '^6.5.438' }
    const result = check(fixture({ dependencies, main: shippedMain }))
    expect(result.status).toBe(1)
    expect(result.stderr).toContain('"react" is in package.json dependencies, but neither')
    // A renderer chunk importing it does not count: Vite bundled it already.
    expect(result.stderr).toContain('"pdfjs-dist" is in package.json dependencies, but neither')
  })

  it('fails when the renderer entry is over the budget, and not at it', () => {
    const atBudget = check(
      fixture({ dependencies: runtimeDeps, main: shippedMain, entryBytes: BUDGET }),
    )
    expect(atBudget.status).toBe(0)
    const over = check(
      fixture({ dependencies: runtimeDeps, main: shippedMain, entryBytes: BUDGET + 1 }),
    )
    expect(over.status).toBe(1)
    expect(over.stderr).toContain(`is ${BUDGET + 1} bytes, over the ${BUDGET}-byte budget`)
  })
})
