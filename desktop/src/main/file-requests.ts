import type { Session } from 'electron'

/**
 * Renderer `file:` requests, judged by host. Navigation is already kept
 * inside the app (`isAppNavigation` in window.ts), but a subresource — an
 * `<img>`, say — is not a navigation: content injected into the renderer
 * could name `file://<other-host>/…` and make the OS open a connection to
 * that host, which on Windows can leak credentials over SMB. The CSP names
 * no broad `file:` source, but its `'self'` has to stay for the app's own
 * assets, so the host rule is enforced here, in the main process, for every
 * resource type at once.
 *
 * A `file:` request may go only to the app's own host: none for a local
 * install (the URL parser folds `file://localhost/…` onto the empty host,
 * so that spelling stays local too), the share server for an install on a
 * `\\server\share` path. In a dev run the renderer is served over http and
 * its assets with it — the CSP's `'self'` is that http origin, so no
 * `file:` subresource is the app's own there either, and all of them are
 * refused. Other schemes are not this guard's business.
 */
export function isBlockedFileRequest(url: string, appOrigin: string): boolean {
  let target: URL
  try {
    target = new URL(url)
  } catch {
    // Chromium hands this guard URLs it has already parsed, so an
    // unparsable one should not arrive; if it claims to be `file:`, refuse
    // it rather than guess at the host it meant.
    return /^file:/i.test(url)
  }
  if (target.protocol !== 'file:') return false
  let app: URL
  try {
    app = new URL(appOrigin)
  } catch {
    return true
  }
  if (app.protocol !== 'file:') return true
  // The parser lowercases both hosts, so `file://SRV/…` still names the
  // share the app was loaded from, and no other spelling sneaks past.
  return target.host !== app.host
}

/** The one session hook this module sets; Electron's `Session` in the app. */
export type FileRequestSession = Pick<Session, 'webRequest'>

/**
 * Cancel every renderer `file:` request to a host that is not the app's own
 * (see `isBlockedFileRequest`), measured against the renderer's origin
 * (`rendererAppOrigin`). Installed on the default session before any window
 * exists, so the main window and the Quick Ask panel are both covered.
 */
export function installFileRequestGuard(ses: FileRequestSession, appOrigin: string): void {
  ses.webRequest.onBeforeRequest({ urls: ['file://*/*'] }, (details, callback) => {
    callback({ cancel: isBlockedFileRequest(details.url, appOrigin) })
  })
}
