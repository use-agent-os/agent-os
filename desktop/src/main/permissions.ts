import type { Session } from 'electron'
import { isAppNavigation } from './window'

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
 * Answer every permission request and check on the session with
 * `allowPermission`, measured against the renderer's own origin
 * (`rendererAppOrigin`). No device (HID, serial, USB) is ever pre-granted.
 */
export function installPermissionHandlers(ses: PermissionSession, appOrigin: string): void {
  ses.setPermissionRequestHandler((_contents, permission, callback, details) => {
    const mediaTypes = 'mediaTypes' in details ? details.mediaTypes : undefined
    callback(
      allowPermission(
        {
          permission,
          requestingUrl: details.requestingUrl,
          isMainFrame: details.isMainFrame,
          mediaTypes,
        },
        appOrigin,
      ),
    )
  })
  ses.setPermissionCheckHandler((_contents, permission, _origin, details) =>
    allowPermission(
      {
        permission,
        requestingUrl: details.requestingUrl,
        isMainFrame: details.isMainFrame,
        mediaTypes: details.mediaType ? [details.mediaType] : undefined,
      },
      appOrigin,
    ),
  )
  ses.setDevicePermissionHandler(() => false)
}
