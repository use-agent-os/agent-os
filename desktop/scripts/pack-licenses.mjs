/**
 * electron-builder hooks for the licenses the packaged app carries.
 *
 * On macOS electron-builder deletes the LICENSE and LICENSES.chromium.html
 * that come in Electron's own zip. `afterExtract` runs before that and copies
 * them, for the exact Electron that ships, into Contents/Resources/licenses/
 * electron/. `extraResources` adds AgentOS's files beside them, and
 * `afterPack` fails the build when one is missing (electron-builder only
 * warns about an extraResources source that does not exist).
 */
import { cpSync, existsSync, mkdirSync, statSync } from 'node:fs'
import path from 'node:path'

const ELECTRON_FILES = ['LICENSE', 'LICENSES.chromium.html']
const PACKED_FILES = [
  'LICENSES.txt',
  'THIRD_PARTY_NOTICES.md',
  ...ELECTRON_FILES.map((name) => `electron/${name}`),
]

const licensesDir = (appOutDir, app) =>
  path.join(appOutDir, app, 'Contents', 'Resources', 'licenses')

export function afterExtract({ appOutDir, packager }) {
  const app = packager.info.framework.distMacOsAppName
  const target = path.join(licensesDir(appOutDir, app), 'electron')
  mkdirSync(target, { recursive: true })
  for (const name of ELECTRON_FILES) cpSync(path.join(appOutDir, name), path.join(target, name))
}

export function afterPack({ appOutDir, packager }) {
  const dir = licensesDir(appOutDir, `${packager.appInfo.productFilename}.app`)
  const missing = PACKED_FILES.filter((name) => {
    const file = path.join(dir, name)
    return !existsSync(file) || statSync(file).size === 0
  })
  if (missing.length) throw new Error(`${dir} lacks ${missing.join(', ')}`)
}
