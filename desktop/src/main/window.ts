import { BrowserWindow, nativeTheme, shell } from 'electron'
import { is } from '@electron-toolkit/utils'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { installContextMenu } from './context-menu'

/** The only schemes a link in the renderer may hand to the OS. */
const EXTERNAL_SCHEMES = new Set(['http:', 'https:', 'mailto:'])

/**
 * May this URL leave the app for the default browser or mail client? Only
 * web and mail links; `file:`, `javascript:`, `data:` and custom schemes are
 * refused outright, since a rendered link is content the agent (or a token
 * name it read from the chain) may have written.
 */
export function isAllowedExternalUrl(url: string): boolean {
  try {
    return EXTERNAL_SCHEMES.has(new URL(url).protocol)
  } catch {
    return false
  }
}

/**
 * The renderer's own place: the dev server's origin, or the `file:` URL of
 * the built renderer directory. `isAppNavigation` measures against it.
 */
export function appOriginFor(rendererUrl: string | undefined, rendererDir: string): string {
  if (rendererUrl) {
    try {
      return new URL(rendererUrl).origin
    } catch {
      // Fall through to the packaged renderer.
    }
  }
  return pathToFileURL(path.join(rendererDir, '/')).href
}

/**
 * The local path a `file:` URL's pathname names, percent-decoded and with
 * `.`/`..` segments resolved, so two spellings of one directory compare
 * equal: Node escapes a `%` in a directory name as `%25`, while the URL
 * Electron loads may keep it raw. A lone `%` that starts no escape is taken
 * literally. `null` for a path no real renderer file has: an encoded `/` or
 * `\` (Chromium will not load such a file URL either), or a backslash or NUL
 * after decoding, any of which could hide a `..` from the comparison.
 */
export function decodedFilePath(pathname: string): string | null {
  if (/%2f|%5c/i.test(pathname)) return null
  let decoded: string
  try {
    decoded = decodeURIComponent(pathname.replace(/%(?![0-9a-fA-F]{2})/g, '%25'))
  } catch {
    return null
  }
  if (decoded.includes('\\') || decoded.includes('\0')) return null
  return path.posix.normalize(decoded)
}

/**
 * Is this navigation still inside the app? For a dev-server origin the
 * origin must match exactly; for a packaged renderer the URL must be a
 * `file:` URL on the renderer's own host (none for a local install, the
 * server for one on a `\\server\share` path), under the renderer directory
 * (both paths decoded before they are compared). Anything else — another
 * site, another local file, another `file://host/` share, `javascript:`/
 * `data:` — is not the app.
 */
export function isAppNavigation(url: string, appOrigin: string): boolean {
  let target: URL
  try {
    target = new URL(url)
  } catch {
    return false
  }
  if (appOrigin.startsWith('file:')) {
    const app = new URL(appOrigin)
    if (target.protocol !== 'file:' || target.host !== app.host) return false
    const targetPath = decodedFilePath(target.pathname)
    const appDir = decodedFilePath(app.pathname)
    return targetPath !== null && appDir !== null && targetPath.startsWith(appDir)
  }
  return target.origin === appOrigin
}

/** Where this process's renderer lives: the dev server in dev, disk when packaged. */
function rendererLocation(): { rendererUrl: string | undefined; rendererDir: string } {
  return {
    rendererUrl: is.dev ? process.env.ELECTRON_RENDERER_URL : undefined,
    rendererDir: path.join(__dirname, '../renderer'),
  }
}

/**
 * The renderer's own origin (see `appOriginFor`). The navigation guard
 * measures against it, and so does the loopback CORS layer (loopback-cors.ts),
 * which has to answer for the origin Chromium will compare.
 */
export function rendererAppOrigin(): string {
  const { rendererUrl, rendererDir } = rendererLocation()
  return appOriginFor(rendererUrl, rendererDir)
}

/** Matches --background in renderer/src/theme/palettes.ts so the first paint
 *  before React mounts is not a white flash in dark mode. */
const BACKGROUND = { dark: '#060608', light: '#f4f5ee' }
const TRANSPARENT = '#00000000'

/**
 * What the page paints over. With vibrancy on, the page must be transparent
 * or the NSVisualEffectView never shows: Electron only defaults to a clear
 * page for a vibrant window when no backgroundColor is given, and an opaque
 * colour chosen at creation (dark, say) then sits under the sidebar's 62%
 * tint forever, which in light mode reads as a muddy grey. With vibrancy
 * off, the opaque colour follows the OS appearance so a theme switch never
 * leaves the wrong ground behind the renderer.
 */
export function pageBackground(reduceTransparency: boolean): string {
  if (!reduceTransparency) return TRANSPARENT
  return nativeTheme.shouldUseDarkColors ? BACKGROUND.dark : BACKGROUND.light
}

export function createMainWindow(
  opts: { reduceTransparency?: boolean; uiScale?: number } = {},
): BrowserWindow {
  const reduceTransparency = opts.reduceTransparency ?? false
  const win = new BrowserWindow({
    width: 1200,
    height: 800,
    minWidth: 900,
    minHeight: 600,
    show: false,
    backgroundColor: pageBackground(reduceTransparency),
    // Full-height translucent sidebar like Finder/Notes: the window blurs the
    // desktop behind it and the renderer keeps the sidebar column
    // semi-transparent (see tokens.css .mac-sidebar) while content stays opaque.
    // "Reduce transparency" in Settings turns the effect off (applyVibrancy).
    vibrancy: reduceTransparency ? undefined : 'sidebar',
    visualEffectState: 'active',
    // Native traffic lights sit inside the sidebar's top padding (Sidebar.tsx).
    titleBarStyle: 'hiddenInset',
    trafficLightPosition: { x: 18, y: 18 },
    webPreferences: rendererWebPreferences(),
  })

  win.once('ready-to-show', () => win.show())
  // Zoom is per-load state in Chromium: reapply after every navigation so a
  // dev reload does not snap back to 100%.
  win.webContents.on('did-finish-load', () => {
    win.webContents.setZoomFactor((opts.uiScale ?? 100) / 100)
  })

  loadRenderer(win)
  return win
}

/** The sandboxed, context-isolated renderer every app window runs. */
export function rendererWebPreferences(): Electron.WebPreferences {
  return {
    // .cjs on purpose: see the preload section of electron.vite.config.ts.
    preload: path.join(__dirname, '../preload/index.cjs'),
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
    // No <webview>: the renderer has none, and one would be a second page
    // inside the window with its own preferences.
    webviewTag: false,
  }
}

/**
 * Guard a window's navigation, then load the renderer into it, optionally at
 * a hash route (`/quick-ask`). Every app window goes through here so none of
 * them can leave the app's origin or open a window of its own.
 */
export function loadRenderer(win: BrowserWindow, hash?: string): void {
  // External links open in the default browser, never inside the shell —
  // and only web and mail links go out at all; anything else is dropped.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) void shell.openExternal(url)
    return { action: 'deny' }
  })

  // The renderer never leaves its own origin. A link, a form or a script
  // that navigates the top frame anywhere else is stopped here; the page
  // stays where it was. (`loadURL`/`loadFile` from this process do not
  // raise will-navigate, so the app's own loads are unaffected.)
  const { rendererUrl, rendererDir } = rendererLocation()
  const appOrigin = appOriginFor(rendererUrl, rendererDir)
  win.webContents.on('will-navigate', (event, url) => {
    if (!isAppNavigation(url, appOrigin)) event.preventDefault()
  })

  // Belt and braces with `webviewTag: false`: a <webview> never attaches.
  win.webContents.on('will-attach-webview', (event) => event.preventDefault())

  // Electron has no right-click menu of its own: give selections, links and
  // text fields the native Copy / Paste menu.
  installContextMenu(win, isAllowedExternalUrl)

  if (rendererUrl) {
    void win.loadURL(hash ? `${rendererUrl}#${hash}` : rendererUrl)
  } else {
    void win.loadFile(path.join(rendererDir, 'index.html'), hash ? { hash } : undefined)
  }
}

/**
 * Windows that are not the main window (the Quick Ask panel). They float,
 * carry their own vibrancy material, and are never the target of "bring the
 * app forward" or "open Settings".
 */
const panels = new WeakSet<BrowserWindow>()

export function markPanelWindow(win: BrowserWindow): void {
  panels.add(win)
}

/** The app's main window, if one is open: never a panel. */
export function findMainWindow(): BrowserWindow | null {
  return BrowserWindow.getAllWindows().find((w) => !w.isDestroyed() && !panels.has(w)) ?? null
}

/** Settings > Appearance > UI scale, as Chromium's zoom factor on every window. */
export function applyUiScale(percent: number): void {
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.webContents.setZoomFactor(percent / 100)
  }
}

/** Mirror the "Reduce transparency" setting onto every open window. */
export function applyVibrancy(reduceTransparency: boolean): void {
  for (const win of BrowserWindow.getAllWindows()) {
    if (win.isDestroyed()) continue
    win.setVibrancy(reduceTransparency ? null : panels.has(win) ? 'hud' : 'sidebar')
  }
  applyPageBackground(reduceTransparency)
}

/** Re-ground every window after a vibrancy or OS appearance change. */
export function applyPageBackground(reduceTransparency: boolean): void {
  const color = pageBackground(reduceTransparency)
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.setBackgroundColor(color)
  }
}
