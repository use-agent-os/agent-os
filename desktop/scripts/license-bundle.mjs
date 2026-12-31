/**
 * The license texts the packaged app carries.
 *
 * `licenseBundle()` is a Vite plugin for all three electron-vite targets. It
 * records which npm packages, fonts and logos Rollup really put into out/ and
 * writes their license files, verbatim, to out/LICENSES.txt. electron-builder
 * copies that file to Contents/Resources/licenses/. A package or an asset
 * folder without a license file fails the build.
 */
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'

export const LICENSE_BUNDLE = 'out/LICENSES.txt'
const LICENSE_FILE = /^(licen[cs]e|copying|notice)/i
const ASSET_LICENSE_FILE = /licen[cs]e|copying|notice/i

/**
 * Packages whose tarball lacks a text they owe. Files named `<package>-*`
 * here are used beside whatever the installed package has. frontend/ keeps
 * the ones the console needs too.
 */
const VENDORED_DIRS = ['vendor-licenses', '../frontend/vendor-licenses']

/** Packages that publish no license text anywhere, not even upstream. */
const NO_LICENSE_TEXT = new Set(['lazy-val'])

const toPosix = (file) => file.split(path.sep).join('/')

function filesMatching(dir, pattern) {
  if (!existsSync(dir)) return []
  return readdirSync(dir, { withFileTypes: true })
    .filter((entry) => entry.isFile() && pattern.test(entry.name))
    .map((entry) => path.join(dir, entry.name))
    .sort()
}

function readLicense(file) {
  const text = readFileSync(file, 'utf8')
  if (!text.trim()) throw new Error(`License file is empty: ${file}`)
  return text.endsWith('\n') ? text : `${text}\n`
}

/** The package directory a module id lies in, or null for our own files. */
export function packageDirOf(id) {
  const file = toPosix(id.replace(/^\0+/, '').replace(/[?#].*$/, ''))
  const marker = '/node_modules/'
  const at = file.lastIndexOf(marker)
  if (at < 0) return null
  const start = at + marker.length
  const parts = file.slice(start).split('/')
  const name = parts[0].startsWith('@') ? parts.slice(0, 2).join('/') : parts[0]
  return file.slice(0, start) + name
}

/** The vendored asset folder (`…/src/assets/<folder>`) a file lies in, or null. */
export function assetDirOf(id) {
  return /^(.*\/src\/assets\/[^/]+)\/[^?#]/.exec(toPosix(id))?.[1] ?? null
}

/** Every package in app.asar: `dependencies` and what they depend on. */
export function runtimePackageDirs(root) {
  const manifest = (dir) => JSON.parse(readFileSync(path.join(dir, 'package.json'), 'utf8'))
  const found = new Set()
  const visit = (from, names) => {
    for (const name of names) {
      let base = from
      while (!existsSync(path.join(base, 'node_modules', name, 'package.json'))) {
        if (base === root) throw new Error(`"${name}" is not installed: run npm ci.`)
        base = path.dirname(base)
      }
      const dir = path.join(base, 'node_modules', name)
      if (found.has(dir)) continue
      found.add(dir)
      visit(dir, Object.keys(manifest(dir).dependencies ?? {}))
    }
  }
  visit(root, Object.keys(manifest(root).dependencies ?? {}))
  return [...found]
}

function packageSection(root, dir) {
  const { name, version, license, author } = JSON.parse(
    readFileSync(path.join(dir, 'package.json'), 'utf8'),
  )
  const prefix = `${name.replace(/^@/, '').replace('/', '-')}-`
  const vendored = VENDORED_DIRS.flatMap((from) =>
    filesMatching(path.join(root, from), vendoredLicensePattern(prefix)),
  )
  const files = [...filesMatching(dir, LICENSE_FILE), ...vendored]
  const texts = files.map((file) => `${path.basename(file)}:\n\n${readLicense(file)}`)
  if (!texts.length) {
    if (!NO_LICENSE_TEXT.has(name)) {
      throw new Error(
        `${name}@${version} ships in the app without a license file. Add the upstream text to desktop/vendor-licenses/${prefix}LICENSE.txt.`,
      )
    }
    const by = typeof author === 'string' ? author : author?.name
    texts.push(`Declared as ${license} by ${by}. The project publishes no license text.\n`)
  }
  return [`Package: ${name}@${version}`, `Declared license: ${license}\n\n${texts.join('\n')}`]
}

function vendoredLicensePattern(prefix) {
  const literal = prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`^${literal}(license|notice)`, 'i')
}

/** The license files of one vendored asset folder; throws when it has none. */
export function assetLicenses(dir) {
  const files = filesMatching(dir, ASSET_LICENSE_FILE)
  if (!files.length) throw new Error(`Bundled assets have no license file: ${dir}`)
  return files
}

/** The desktop's own vendored asset folders (fonts, provider logos). */
export function desktopAssetDirs(root) {
  const assets = path.join(root, 'src/renderer/src/assets')
  if (!existsSync(assets)) return []
  return readdirSync(assets, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => path.join(assets, entry.name))
}

/** The text of LICENSES.txt for these packages and asset folders. */
export function renderLicenses(root, packageDirs, assetDirs) {
  const repo = path.resolve(root, '..')
  const packages = new Map([...packageDirs].map((dir) => packageSection(root, dir)))
  const assets = new Map()
  for (const dir of assetDirs) {
    for (const file of assetLicenses(dir)) {
      assets.set(`Bundled assets: ${toPosix(path.relative(repo, file))}`, readLicense(file))
    }
  }
  const byTitle = ([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)
  const sections = [
    ['AgentOS: LICENSE', readLicense(path.join(repo, 'LICENSE'))],
    ['AgentOS: NOTICE', readLicense(path.join(repo, 'NOTICE'))],
    ...[...packages].sort(byTitle),
    ...[...assets].sort(byTitle),
  ]
  const rule = '='.repeat(80)
  return [
    'Licenses of AgentOS for Mac and of the third-party software and assets in it.\n' +
      'Electron and Chromium: see the electron folder beside this file.\n' +
      'Generated by desktop/scripts/license-bundle.mjs; do not edit by hand.\n',
    ...sections.map(([title, text]) => `${rule}\n${title}\n${rule}\n\n${text}`),
  ].join('\n')
}

/**
 * One instance serves the main, preload and renderer builds: each adds what
 * it bundled and rewrites the file, so it is complete after the last one.
 */
export function licenseBundle(root) {
  const packageDirs = new Set()
  const assetDirs = new Set()
  const add = (id) => {
    const packageDir = packageDirOf(id)
    if (packageDir) return packageDirs.add(packageDir)
    const assetDir = assetDirOf(id)
    if (assetDir) assetDirs.add(assetDir)
  }
  let viteRoot = root
  return {
    name: 'agentos-license-bundle',
    apply: 'build',
    configResolved(config) {
      viteRoot = config.root
    },
    generateBundle(_options, bundle) {
      for (const output of Object.values(bundle)) {
        const ids =
          output.type === 'chunk' ? Object.keys(output.modules) : output.originalFileNames
        // Assets carry a path relative to the Vite root, modules a full one.
        for (const id of ids) add(output.type === 'chunk' ? id : path.resolve(viteRoot, id))
      }
      // A stylesheet that CSS imports (tailwindcss) is no module of its own.
      for (const file of this.getWatchFiles()) if (/\.css$/.test(file)) add(file)
    },
    writeBundle() {
      const file = path.join(root, LICENSE_BUNDLE)
      mkdirSync(path.dirname(file), { recursive: true })
      writeFileSync(
        file,
        renderLicenses(
          root,
          [...packageDirs, ...runtimePackageDirs(root)],
          [...assetDirs, ...desktopAssetDirs(root)],
        ),
      )
    },
  }
}

/**
 * What a built LICENSES.txt lacks: AgentOS's own texts, a package in app.asar
 * or a notice of the desktop's fonts and logos. The build itself fails on a
 * package without a license, so this catches a file that was not generated.
 */
export function checkLicenseBundle(root) {
  const file = path.join(root, LICENSE_BUNDLE)
  if (!existsSync(file)) {
    return [`${LICENSE_BUNDLE} is missing: the build did not run scripts/license-bundle.mjs.`]
  }
  const bundle = readFileSync(file, 'utf8')
  const errors = []
  const pkg = JSON.parse(readFileSync(path.join(root, 'package.json'), 'utf8'))
  for (const name of Object.keys(pkg.dependencies ?? {})) {
    if (!bundle.includes(`\nPackage: ${name}@`)) {
      errors.push(`${LICENSE_BUNDLE} has no license for "${name}", which ships in app.asar.`)
    }
  }
  const texts = [
    path.resolve(root, '../LICENSE'),
    path.resolve(root, '../NOTICE'),
    ...desktopAssetDirs(root).flatMap(assetLicenses),
  ]
  for (const text of texts) {
    if (!bundle.includes(readLicense(text))) {
      errors.push(`${LICENSE_BUNDLE} lacks the text of ${toPosix(path.relative(root, text))}.`)
    }
  }
  return errors
}
