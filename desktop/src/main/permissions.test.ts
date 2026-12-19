// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'

// window.ts reaches for BrowserWindow at call time only; the origin helpers
// this module uses are pure, so electron itself is never needed here.
vi.mock('electron', () => ({ BrowserWindow: class {}, nativeTheme: {}, shell: {} }))
vi.mock('@electron-toolkit/utils', () => ({ is: { dev: false } }))

import {
  allowPermission,
  installPermissionHandlers,
  looksLikeApp,
  type PermissionSession,
} from './permissions'
import { appOriginFor } from './window'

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

describe('allowPermission on an unusual install', () => {
  it('refuses a file URL with a host, even at the renderer path', () => {
    const hosted = PAGE.replace('file:///', 'file://host/')
    expect(
      allowPermission(ask('media', { requestingUrl: hosted, mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(false)
    expect(
      allowPermission(ask('clipboard-sanitized-write', { requestingUrl: hosted }), PACKAGED),
    ).toBe(false)
  })

  it('grants the microphone to a network-share install, on its own host only', () => {
    const unc = 'file://srv/share/AgentOS/out/renderer/'
    const own = 'file://srv/share/AgentOS/out/renderer/index.html'
    const other = 'file://other/share/AgentOS/out/renderer/index.html'
    expect(allowPermission(ask('media', { requestingUrl: own, mediaTypes: ['audio'] }), unc)).toBe(
      true,
    )
    expect(
      allowPermission(ask('media', { requestingUrl: other, mediaTypes: ['audio'] }), unc),
    ).toBe(false)
  })

  it('refuses a page whose path carries an encoded separator', () => {
    const page = PACKAGED.replace('/out/renderer/', '/out/evil%2F..%2Frenderer/') + 'index.html'
    expect(
      allowPermission(ask('media', { requestingUrl: page, mediaTypes: ['audio'] }), PACKAGED),
    ).toBe(false)
  })

  it('still grants the microphone when the install path has spaces or a percent sign', () => {
    const origin = appOriginFor(undefined, '/Applications/My Apps/50% off/out/renderer')
    const loaded = 'file:///Applications/My%20Apps/50%%20off/out/renderer/index.html'
    expect(
      allowPermission(ask('media', { requestingUrl: loaded, mediaTypes: ['audio'] }), origin),
    ).toBe(true)
    expect(
      allowPermission(ask('clipboard-sanitized-write', { requestingUrl: loaded }), origin),
    ).toBe(true)
  })
})

describe('looksLikeApp', () => {
  it('spots the app page under another spelling, and nothing else', () => {
    expect(looksLikeApp(PAGE, PACKAGED)).toBe(true)
    expect(looksLikeApp(PAGE.toUpperCase().replace('FILE:', 'file:'), PACKAGED)).toBe(true)
    expect(looksLikeApp('file:///tmp/page.html', PACKAGED)).toBe(false)
    expect(looksLikeApp('https://example.com/', PACKAGED)).toBe(false)
    expect(looksLikeApp(`${DEV}/index.html`, DEV)).toBe(true)
    expect(looksLikeApp('https://example.com/', DEV)).toBe(false)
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

/** Denials for the app page are logged; these tests do not read the log. */
const quiet = () => {}

describe('installPermissionHandlers', () => {
  it('sets a request, a check and a device handler on the session', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED, quiet)
    expect(held.request).toBeTypeOf('function')
    expect(held.check).toBeTypeOf('function')
    expect(held.device).toBeTypeOf('function')
  })

  it('answers a microphone request from the app page, and nothing more', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED, quiet)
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
    installPermissionHandlers(ses, PACKAGED, quiet)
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

  it('registers no Bluetooth chooser and no screen-capture handler', () => {
    // Web Bluetooth is cancelled and getDisplayMedia rejected only while
    // neither is registered; installing the handlers must not add one.
    const { ses } = fakeSession()
    const on = vi.fn()
    const setDisplayMediaRequestHandler = vi.fn()
    const setBluetoothPairingHandler = vi.fn()
    installPermissionHandlers(
      Object.assign(ses, { on, setDisplayMediaRequestHandler, setBluetoothPairingHandler }),
      PACKAGED,
    )
    expect(on).not.toHaveBeenCalledWith('select-bluetooth-device', expect.anything())
    expect(on).not.toHaveBeenCalled()
    expect(setDisplayMediaRequestHandler).not.toHaveBeenCalled()
    expect(setBluetoothPairingHandler).not.toHaveBeenCalled()
  })

  it('logs a denial for an app-looking page once, without its query or fragment', () => {
    const { ses, held } = fakeSession()
    const warn = vi.fn()
    installPermissionHandlers(ses, PACKAGED, warn)
    const camera = {
      requestingUrl: `${PAGE}?t=1#/chat`,
      isMainFrame: true,
      mediaTypes: ['video' as const],
    }
    expect(request(held.request, 'media', camera)).toBe(false)
    expect(request(held.request, 'media', camera)).toBe(false)
    expect(warn).toHaveBeenCalledTimes(1)
    const line = String(warn.mock.calls[0]?.[0])
    expect(line).toContain('[permissions] denied media (request)')
    expect(line).toContain(PAGE)
    expect(line).not.toContain('t=1')
    expect(line).not.toContain('#/chat')
    // A grant, and a denial for a page that is not the app, log nothing.
    expect(request(held.request, 'media', { ...camera, mediaTypes: ['audio'] })).toBe(true)
    expect(
      held.check!(null, 'geolocation', 'https://example.com', {
        requestingUrl: 'https://example.com/',
        isMainFrame: true,
      }),
    ).toBe(false)
    expect(warn).toHaveBeenCalledTimes(1)
  })

  it('pre-grants no device', () => {
    const { ses, held } = fakeSession()
    installPermissionHandlers(ses, PACKAGED, quiet)
    expect(
      held.device!({
        deviceType: 'hid',
        origin: 'file:///',
        device: {} as Electron.HIDDevice,
      }),
    ).toBe(false)
  })
})
