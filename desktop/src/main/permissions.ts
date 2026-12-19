import type { Session } from 'electron'
import { decodedFilePath, isAppNavigation } from './window'

/**
 * What a page asked for, reduced to the parts the decision reads. Electron
 * hands the request handler `mediaTypes` and the check handler a single
 * `mediaType`; both arrive here as `mediaTypes`.
 */
export interface PermissionAsk {
  permission: string
  /** The last URL the asking frame loaded; absent when no document asked. */
  requestingUrl?: string
  isMainFrame: boolean
  mediaTypes?: readonly string[]
}

/**
 * May the page have this permission? Only the app's own renderer, only its
 * top frame, and only what the app actually uses:
 *
 * - `media` for the microphone alone (voice input in the composer,
 *   `getUserMedia({ audio: true })`); a camera or screen is never granted;
 * - `clipboard-sanitized-write` for the Copy buttons (`clipboard.writeText`).
 *
 * Everything else — geolocation, notifications (the app shows them from the
 * main process), clipboard reads, devices, any permission Chromium adds later —
 * is refused, and so is every ask from another origin, a sub-frame, or with no
 * URL to judge. Electron's default is to grant all of it without a prompt.
 */
export function allowPermission(ask: PermissionAsk, appOrigin: string): boolean {
  if (!ask.isMainFrame || !ask.requestingUrl) return false
  if (!isAppNavigation(ask.requestingUrl, appOrigin)) return false
  switch (ask.permission) {
    case 'media':
      return (
        ask.mediaTypes !== undefined &&
        ask.mediaTypes.length > 0 &&
        ask.mediaTypes.every((type) => type === 'audio')
      )
    case 'clipboard-sanitized-write':
      return true
    default:
      return false
  }
}

/** The three session hooks this module sets; Electron's `Session` in the app. */
export type PermissionSession = Pick<
  Session,
  'setPermissionRequestHandler' | 'setPermissionCheckHandler' | 'setDevicePermissionHandler'
>

/**
 * Does this URL look like the app's page without passing as it — the same
 * scheme, and for a packaged renderer a path under the renderer directory
 * once decoded and compared without case? A denial for such a page is
 * worth a log line: it is either the app asking for something it is not
 * given, or an install path the origin rule fails to match.
 */
export function looksLikeApp(url: string, appOrigin: string): boolean {
  let target: URL
  let app: URL
  try {
    target = new URL(url)
    app = new URL(appOrigin)
  } catch {
    return false
  }
  if (target.protocol !== app.protocol) return false
  if (app.protocol !== 'file:') return target.hostname === app.hostname
  const targetPath = decodedFilePath(target.pathname)
  const appDir = decodedFilePath(app.pathname)
  return (
    targetPath !== null &&
    appDir !== null &&
    targetPath.toLowerCase().startsWith(appDir.toLowerCase())
  )
}

/** A page URL fit for a log: no query or fragment. */
function loggableUrl(url: string): string {
  try {
    const parsed = new URL(url)
    return `${parsed.protocol}//${parsed.host}${parsed.pathname}`
  } catch {
    return '<unparsable>'
  }
}

/**
 * Answer every permission request and check on the session with
 * `allowPermission`, measured against the renderer's own origin
 * (`rendererAppOrigin`). No device (HID, serial, USB) is ever pre-granted.
 *
 * Two more refusals hold only because nothing is registered here, so keep it
 * that way: Web Bluetooth is cancelled because no `select-bluetooth-device`
 * listener exists (a listener that forgot `preventDefault()` would pick the
 * first device), and `getDisplayMedia` is rejected because no
 * `setDisplayMediaRequestHandler` is set.
 *
 * A denial for a page that looks like the app's own (`looksLikeApp`) is
 * logged once per permission and page through `warn`, so a voice input or
 * Copy that stops working can be traced to the URL that was refused.
 */
export function installPermissionHandlers(
  ses: PermissionSession,
  appOrigin: string,
  warn: (message: string) => void = console.warn,
): void {
  const logged = new Set<string>()
  const decide = (ask: PermissionAsk, via: 'request' | 'check'): boolean => {
    const allowed = allowPermission(ask, appOrigin)
    if (!allowed && ask.requestingUrl && looksLikeApp(ask.requestingUrl, appOrigin)) {
      const page = loggableUrl(ask.requestingUrl)
      const key = `${ask.permission} ${page}`
      if (!logged.has(key)) {
        logged.add(key)
        warn(
          `[permissions] denied ${ask.permission} (${via}) for ${page}` +
            ` mainFrame=${ask.isMainFrame} mediaTypes=${ask.mediaTypes?.join(',') ?? '-'}` +
            ` appOrigin=${appOrigin}`,
        )
      }
    }
    return allowed
  }
  ses.setPermissionRequestHandler((_contents, permission, callback, details) => {
    const mediaTypes = 'mediaTypes' in details ? details.mediaTypes : undefined
    callback(
      decide(
        {
          permission,
          requestingUrl: details.requestingUrl,
          isMainFrame: details.isMainFrame,
          mediaTypes,
        },
        'request',
      ),
    )
  })
  ses.setPermissionCheckHandler((_contents, permission, _origin, details) =>
    decide(
      {
        permission,
        requestingUrl: details.requestingUrl,
        isMainFrame: details.isMainFrame,
        mediaTypes: details.mediaType ? [details.mediaType] : undefined,
      },
      'check',
    ),
  )
  ses.setDevicePermissionHandler(() => false)
}
