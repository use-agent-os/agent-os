// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'

// window.ts reaches for BrowserWindow at call time only; the origin helpers
// this module uses are pure, so electron itself is never needed here.
vi.mock('electron', () => ({ BrowserWindow: class {}, nativeTheme: {}, shell: {} }))
vi.mock('@electron-toolkit/utils', () => ({ is: { dev: false } }))

import { allowPermission, installPermissionHandlers, type PermissionSession } from './permissions'

const PACKAGED = 'file:///Applications/AgentOS.app/Contents/Resources/app.asar/out/renderer/'
const PAGE = `${PACKAGED}index.html`
const DEV = 'http://localhost:5173'

const ask = (permission: string, extra: Partial<Parameters<typeof allowPermission>[0]> = {}) => ({
  permission,
  requestingUrl: PAGE,
  isMainFrame: true,
  ...extra,
})

describe('allowPermission', () => {
  it('lets the app page use the microphone', () => {
    expect(allowPermission(ask('media', { mediaTypes: ['audio'] }), PACKAGED)).toBe(true)
    // At a hash route too (the Quick Ask panel loads `index.html#/quick-ask`).
    const quickAsk = `${PAGE}#/quick-ask`
    expect(
      allowPermission(ask('media', { requestingUrl: quickAsk, mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(true)
    // And from the dev server in a dev run.
    expect(
      allowPermission(
        ask('media', { requestingUrl: `${DEV}/index.html`, mediaTypes: ['audio'] }),
        DEV,
      ),
    ).toBe(true)
  })

  it('lets the app page write to the clipboard', () => {
    expect(allowPermission(ask('clipboard-sanitized-write'), PACKAGED)).toBe(true)
  })

  it('never grants the camera, alone or with the microphone', () => {
    for (const mediaTypes of [['video'], ['audio', 'video'], ['video', 'audio'], ['unknown'], []]) {
      expect(allowPermission(ask('media', { mediaTypes }), PACKAGED), String(mediaTypes)).toBe(
        false,
      )
    }
    // A media ask that does not say what it wants is not the microphone.
    expect(allowPermission(ask('media'), PACKAGED)).toBe(false)
  })

  it('refuses every permission the app does not use', () => {
    for (const permission of [
      'geolocation',
      'notifications',
      'clipboard-read',
      'deprecated-sync-clipboard-read',
      'display-capture',
      'fullscreen',
      'pointerLock',
      'keyboardLock',
      'openExternal',
      'midi',
      'midiSysex',
      'hid',
      'serial',
      'usb',
      'idle-detection',
      'fileSystem',
      'window-management',
      'local-network-access',
      'speaker-selection',
      'unknown',
      'a-permission-added-later',
    ]) {
      expect(allowPermission(ask(permission), PACKAGED), permission).toBe(false)
    }
  })

  it('refuses another origin, even for the microphone', () => {
    for (const requestingUrl of [
      'https://example.com/',
      'http://localhost:5174/',
      'file:///tmp/page.html',
      'file:///Applications/AgentOS.app/Contents/Resources/app.asar/out/renderer-x/index.html',
      'data:text/html,hi',
      'about:blank',
    ]) {
      expect(
        allowPermission(ask('media', { requestingUrl, mediaTypes: ['audio'] }), PACKAGED),
        requestingUrl,
      ).toBe(false)
      expect(
        allowPermission(ask('clipboard-sanitized-write', { requestingUrl }), PACKAGED),
        requestingUrl,
      ).toBe(false)
    }
    // The packaged page is not the dev server's, and the dev server is not the packaged page.
    expect(allowPermission(ask('media', { mediaTypes: ['audio'] }), DEV)).toBe(false)
  })

  it('refuses a sub-frame, even on the app origin', () => {
    expect(
      allowPermission(ask('media', { isMainFrame: false, mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(false)
    expect(
      allowPermission(ask('clipboard-sanitized-write', { isMainFrame: false }), PACKAGED),
    ).toBe(false)
  })

  it('refuses an ask with no URL to judge', () => {
    expect(
      allowPermission(ask('media', { requestingUrl: undefined, mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(false)
    expect(
      allowPermission(ask('media', { requestingUrl: '', mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(false)
  })
})

type RequestHandler = Parameters<PermissionSession['setPermissionRequestHandler']>[0]
type CheckHandler = Parameters<PermissionSession['setPermissionCheckHandler']>[0]
type DeviceHandler = Parameters<PermissionSession['setDevicePermissionHandler']>[0]

/** A session that records the handlers it is given, as Electron's would hold them. */
function fakeSession() {
  const held: { request?: RequestHandler; check?: CheckHandler; device?: DeviceHandler } = {}
  const ses: PermissionSession = {
    setPermissionRequestHandler: (handler) => void (held.request = handler),
    setPermissionCheckHandler: (handler) => void (held.check = handler),
    setDevicePermissionHandler: (handler) => void (held.device = handler),
  }
  return { ses, held }
}

/** What the request handler answers, called the way Electron calls it. */
function request(
  handler: RequestHandler | undefined,
  permission: Parameters<NonNullable<RequestHandler>>[1],
  details: Parameters<NonNullable<RequestHandler>>[3],
): boolean {
  if (!handler) throw new Error('no request handler was set')
  let answer: boolean | undefined
  handler({} as Electron.WebContents, permission, (granted) => (answer = granted), details)
  if (answer === undefined) throw new Error('the handler never answered')
  return answer
}

describe('installPermissionHandlers', () => {
  it('sets a request, a check and a device handler on the session', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED)
    expect(held.request).toBeTypeOf('function')
    expect(held.check).toBeTypeOf('function')
    expect(held.device).toBeTypeOf('function')
  })

  it('answers a microphone request from the app page, and nothing more', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED)
    const mic = { requestingUrl: PAGE, isMainFrame: true, mediaTypes: ['audio' as const] }
    expect(request(held.request, 'media', mic)).toBe(true)
    expect(request(held.request, 'media', { ...mic, mediaTypes: ['audio', 'video'] })).toBe(false)
    expect(request(held.request, 'media', { ...mic, requestingUrl: 'https://example.com/' })).toBe(
      false,
    )
    expect(request(held.request, 'media', { ...mic, isMainFrame: false })).toBe(false)
    expect(request(held.request, 'geolocation', { requestingUrl: PAGE, isMainFrame: true })).toBe(
      false,
    )
    expect(request(held.request, 'notifications', { requestingUrl: PAGE, isMainFrame: true })).toBe(
      false,
    )
    expect(
      request(held.request, 'clipboard-sanitized-write', {
        requestingUrl: PAGE,
        isMainFrame: true,
      }),
    ).toBe(true)
  })

  it('answers permission checks the same way', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED)
    const check = held.check!
    const none = null
    expect(
      check(none, 'media', 'file:///', {
        requestingUrl: PAGE,
        isMainFrame: true,
        mediaType: 'audio',
      }),
    ).toBe(true)
    expect(
      check(none, 'media', 'file:///', {
        requestingUrl: PAGE,
        isMainFrame: true,
        mediaType: 'video',
      }),
    ).toBe(false)
    expect(
      check(none, 'media', 'file:///', {
        requestingUrl: PAGE,
        isMainFrame: true,
        mediaType: 'unknown',
      }),
    ).toBe(false)
    expect(
      check(none, 'clipboard-sanitized-write', 'file:///', {
        requestingUrl: PAGE,
        isMainFrame: true,
      }),
    ).toBe(true)
    expect(
      check(none, 'clipboard-read', 'file:///', { requestingUrl: PAGE, isMainFrame: true }),
    ).toBe(false)
    expect(
      check(none, 'notifications', 'file:///', { requestingUrl: PAGE, isMainFrame: true }),
    ).toBe(false)
    // A check made for no document (a service worker) has no URL: refused.
    expect(check(none, 'media', 'file:///', { isMainFrame: true, mediaType: 'audio' })).toBe(false)
  })

  it('pre-grants no device', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED)
    expect(
      held.device!({
        deviceType: 'hid',
        origin: 'file:///',
        device: {} as Electron.HIDDevice,
      }),
    ).toBe(false)
  })
})
