// @vitest-environment node
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

interface LicenseBundleModule {
  packageDirOf: (id: string) => string | null
  assetDirOf: (id: string) => string | null
  runtimePackageDirs: (root: string) => string[]
  renderLicenses: (root: string, packageDirs: string[], assetDirs: string[]) => string
  checkLicenseBundle: (root: string) => string[]
}
interface HookContext {
  appOutDir: string
  packager: {
    appInfo: { productFilename: string }
    info: { framework: { distMacOsAppName: string } }
  }
}
interface PackLicensesModule {
  afterExtract: (context: HookContext) => void
  afterPack: (context: HookContext) => void
}

const script = (name: string) => pathToFileURL(path.resolve(__dirname, '../../scripts', name)).href
let mod: LicenseBundleModule
let hooks: PackLicensesModule
beforeAll(async () => {
  mod = (await import(script('license-bundle.mjs'))) as LicenseBundleModule
  hooks = (await import(script('pack-licenses.mjs'))) as PackLicensesModule
})

let repo: string
let root: string
beforeEach(() => {
  repo = mkdtempSync(path.join(os.tmpdir(), 'license-bundle-'))
  root = path.join(repo, 'desktop')
  write('../LICENSE', 'AgentOS license.\n')
  write('../NOTICE', 'AgentOS notice.\n')
  write('package.json', JSON.stringify({ dependencies: { runtime: '^1.0.0' } }))
  addPackage('node_modules/runtime', { dependencies: { nested: '^2.0.0' } })
  addPackage('node_modules/runtime/node_modules/nested', { version: '2.0.0' })
  write('src/renderer/src/assets/fonts/Font.ttf', 'font')
  write('src/renderer/src/assets/fonts/Font-LICENSE.txt', 'Font license.\n')
})
afterEach(() => rmSync(repo, { recursive: true, force: true }))

function write(file: string, content: string) {
  mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
  writeFileSync(path.join(root, file), content)
}

function addPackage(dir: string, manifest: object = {}, license = 'LICENSE') {
  const name = dir.slice(dir.lastIndexOf('node_modules/') + 'node_modules/'.length)
  write(
    `${dir}/package.json`,
    JSON.stringify({ name, version: '1.0.0', license: 'MIT', ...manifest }),
  )
  if (license) write(`${dir}/${license}`, `${name} license.\n`)
}

const render = (packages = mod.runtimePackageDirs(root)) =>
  mod.renderLicenses(root, packages, [path.join(root, 'src/renderer/src/assets/fonts')])

describe('scripts/license-bundle.mjs', () => {
  it('names the package or the asset folder a bundled file comes from', () => {
    expect(mod.packageDirOf('/a/node_modules/react/index.js?commonjs')).toBe(
      '/a/node_modules/react',
    )
    expect(mod.packageDirOf('\0/a/node_modules/x/node_modules/@s/y/z.js')).toBe(
      '/a/node_modules/x/node_modules/@s/y',
    )
    expect(mod.packageDirOf('/a/src/main.ts')).toBeNull()
    expect(mod.assetDirOf('/a/frontend/src/assets/harness/x.svg')).toBe(
      '/a/frontend/src/assets/harness',
    )
    expect(mod.assetDirOf('/a/frontend/src/assets/mark.png')).toBeNull()
  })

  it('carries every license text once, with the tree of the runtime dependencies', () => {
    const text = render()
    for (const part of [
      'AgentOS license.\n',
      'AgentOS notice.\n',
      'Package: runtime@1.0.0\n',
      'runtime license.\n',
      'Package: nested@2.0.0\n',
      'nested license.\n',
      'Bundled assets: desktop/src/renderer/src/assets/fonts/Font-LICENSE.txt\n',
      'Font license.\n',
    ]) {
      expect(text.split(part)).toHaveLength(2)
    }
  })

  it('fails on a package without a license file unless its text is vendored', () => {
    addPackage('node_modules/@scope/bare', {}, '')
    const dirs = [path.join(root, 'node_modules/@scope/bare')]
    expect(() => render(dirs)).toThrow('@scope/bare@1.0.0 ships in the app without a license')
    write('../frontend/vendor-licenses/scope-bare-LICENSE.txt', 'Upstream text.\n')
    expect(render(dirs)).toContain('Upstream text.\n')
  })

  it('fails on vendored assets without a license file', () => {
    rmSync(path.join(root, 'src/renderer/src/assets/fonts/Font-LICENSE.txt'))
    expect(() => render()).toThrow('Bundled assets have no license file')
  })

  it('reports what a built bundle lacks', () => {
    expect(mod.checkLicenseBundle(root)).toEqual([expect.stringContaining('is missing')])
    write('out/LICENSES.txt', render())
    expect(mod.checkLicenseBundle(root)).toEqual([])
    write('out/LICENSES.txt', 'AgentOS license.\n')
    expect(mod.checkLicenseBundle(root)).toEqual([
      expect.stringContaining('no license for "runtime"'),
      expect.stringContaining('../NOTICE'),
      expect.stringContaining('Font-LICENSE.txt'),
    ])
  })

  it('has the LobeHub notice and the TradingView notice to ship', () => {
    const desktop = path.resolve(__dirname, '../..')
    const read = (file: string) => readFileSync(path.join(desktop, file), 'utf8')
    expect(read('src/renderer/src/assets/providers/LICENSE.txt')).toContain(
      'Copyright (c) 2023 LobeHub',
    )
    expect(read('vendor-licenses/lightweight-charts-NOTICE.txt')).toContain('TradingView, Inc.')
  })
})

describe('scripts/pack-licenses.mjs', () => {
  const context = (): HookContext => ({
    appOutDir: path.join(root, 'release'),
    packager: {
      appInfo: { productFilename: 'AgentOS' },
      // The app keeps one name here; electron-builder renames it in between.
      info: { framework: { distMacOsAppName: 'AgentOS.app' } },
    },
  })

  it("keeps Electron's licenses and refuses an app that lacks a file", () => {
    write('release/LICENSE', 'Electron license.\n')
    write('release/LICENSES.chromium.html', '<html></html>\n')
    hooks.afterExtract(context())
    const licenses = 'release/AgentOS.app/Contents/Resources/licenses'
    expect(readFileSync(path.join(root, licenses, 'electron/LICENSE'), 'utf8')).toBe(
      'Electron license.\n',
    )

    expect(() => hooks.afterPack(context())).toThrow('lacks LICENSES.txt, THIRD_PARTY_NOTICES.md')
    write(`${licenses}/LICENSES.txt`, 'x')
    write(`${licenses}/THIRD_PARTY_NOTICES.md`, 'x')
    expect(() => hooks.afterPack(context())).not.toThrow()
  })
})
