// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'

// The module reaches for BrowserWindow at call time only; the helpers under
// test are pure, so electron itself is never needed here.
vi.mock('electron', () => ({ BrowserWindow: class {}, nativeTheme: {}, shell: {} }))
vi.mock('@electron-toolkit/utils', () => ({ is: { dev: false } }))

import {
  appOriginFor,
  isAllowedExternalUrl,
  isAppNavigation,
  loadRenderer,
  rendererWebPreferences,
} from './window'

describe('isAllowedExternalUrl', () => {
  it('lets web and mail links out to the OS', () => {
    expect(isAllowedExternalUrl('https://basescan.org/tx/0xabc')).toBe(true)
    expect(isAllowedExternalUrl('http://localhost:8080/')).toBe(true)
    expect(isAllowedExternalUrl('mailto:someone@example.com')).toBe(true)
  })

  it('refuses everything that is not a web or mail link', () => {
    // A rendered link is content the agent may have written.
    for (const url of [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'file:///var/app-support/agentos/vault.json',
      'data:text/html,<script>alert(1)</script>',
      'agentos-qr:0xabc',
      'ftp://example.com/x',
      'smb://nas/share',
      'not a url',
      '',
    ]) {
      expect(isAllowedExternalUrl(url), url).toBe(false)
    }
  })
})

describe('appOriginFor', () => {
  it('is the dev server origin when a renderer URL is set', () => {
    expect(appOriginFor('http://localhost:5173/index.html?x=1', '/app/out/renderer')).toBe(
      'http://localhost:5173',
    )
  })

  it('is the file URL of the renderer directory otherwise', () => {
    expect(appOriginFor(undefined, '/app/out/renderer')).toBe('file:///app/out/renderer/')
    expect(appOriginFor('', '/app/out/renderer')).toBe('file:///app/out/renderer/')
    // An unparsable renderer URL falls back to the packaged renderer.
    expect(appOriginFor('nonsense', '/app/out/renderer')).toBe('file:///app/out/renderer/')
  })
})

describe('isAppNavigation', () => {
  const dev = 'http://localhost:5173'
  const packaged = 'file:///app/out/renderer/'

  it('allows the app to move within its own dev origin', () => {
    expect(isAppNavigation('http://localhost:5173/', dev)).toBe(true)
    expect(isAppNavigation('http://localhost:5173/index.html#/trading', dev)).toBe(true)
  })

  it('stops a dev renderer leaving its origin', () => {
    for (const url of [
      'http://localhost:5174/',
      'https://localhost:5173/',
      'http://evil.example/',
      'https://basescan.org/tx/0xabc',
      'javascript:alert(1)',
      'data:text/html,hi',
      'file:///app/out/renderer/index.html',
      'file:///etc/passwd',
      'garbage',
    ]) {
      expect(isAppNavigation(url, dev), url).toBe(false)
    }
  })

  it('allows a packaged renderer to move within its own directory only', () => {
    expect(isAppNavigation('file:///app/out/renderer/index.html', packaged)).toBe(true)
    expect(isAppNavigation('file:///app/out/renderer/index.html#/trading', packaged)).toBe(true)
    for (const url of [
      'file:///app/out/other.html',
      'file:///app/out/renderer-evil/index.html',
      'file:///etc/passwd',
      'http://localhost:5173/',
      'https://evil.example/',
      'javascript:alert(1)',
      'data:text/html,hi',
    ]) {
      expect(isAppNavigation(url, packaged), url).toBe(false)
    }
  })

  it('refuses a file URL with a host, even at the renderer path', () => {
    for (const url of [
      'file://host/app/out/renderer/index.html',
      'file://localhost.example/app/out/renderer/index.html',
    ]) {
      expect(isAppNavigation(url, packaged), url).toBe(false)
    }
  })

  it('matches a renderer on a network share only on that share host', () => {
    // What pathToFileURL gives on Windows for an install under \\srv\share.
    const unc = 'file://srv/share/AgentOS/out/renderer/'
    expect(isAppNavigation('file://srv/share/AgentOS/out/renderer/index.html', unc)).toBe(true)
    expect(isAppNavigation('file://SRV/share/AgentOS/out/renderer/index.html#/x', unc)).toBe(true)
    for (const url of [
      'file://other/share/AgentOS/out/renderer/index.html',
      'file:///share/AgentOS/out/renderer/index.html',
      'file://srv/share/AgentOS/out/other.html',
    ]) {
      expect(isAppNavigation(url, unc), url).toBe(false)
    }
  })

  it('matches a renderer directory whose name has spaces or a percent sign', () => {
    const dir = '/Applications/My Apps/50% off/out/renderer'
    const origin = appOriginFor(undefined, dir)
    // Node's spelling (`%25`) and the raw `%` a loaded page may keep both match.
    expect(isAppNavigation(`${origin}index.html`, origin)).toBe(true)
    expect(
      isAppNavigation('file:///Applications/My%20Apps/50%%20off/out/renderer/index.html', origin),
    ).toBe(true)
    expect(
      isAppNavigation(
        'file:///Applications/My%20Apps/50%%20off/out/renderer/index.html#/x',
        origin,
      ),
    ).toBe(true)
    for (const url of [
      'file:///Applications/My%20Apps/50%%20off/out/other.html',
      'file:///Applications/My%20Apps/50%%20off/out/renderer-x/index.html',
    ]) {
      expect(isAppNavigation(url, origin), url).toBe(false)
    }
  })

  it('does not let an encoded separator climb out of the renderer directory', () => {
    for (const url of [
      'file:///app/out/renderer/..%2F..%2Fetc/passwd',
      'file:///app/out/renderer/%2e%2e%2F%2e%2e%2Fetc/passwd',
      'file:///app/out/renderer/..%5C..%5Cetc/passwd',
      'file:///app/out/renderer/%00index.html',
      // An encoded separator is refused even where it would resolve back inside.
      'file:///app/out/evil%2F..%2Frenderer/index.html',
      'file:///app/out/renderer%2Findex.html',
      'file:///app/out/renderer/sub%5cindex.html',
    ]) {
      expect(isAppNavigation(url, packaged), url).toBe(false)
    }
  })
})

describe('webviews', () => {
  it('are off in every app window', () => {
    expect(rendererWebPreferences().webviewTag).toBe(false)
  })

  it('never attach to an app window', () => {
    const listeners = new Map<string, (event: { preventDefault: () => void }) => void>()
    const win = {
      webContents: {
        setWindowOpenHandler: () => {},
        on: (name: string, listener: (event: { preventDefault: () => void }) => void) =>
          listeners.set(name, listener),
      },
      loadFile: async () => {},
      loadURL: async () => {},
    }
    loadRenderer(win as unknown as Electron.BrowserWindow)
    const attach = listeners.get('will-attach-webview')
    expect(attach).toBeTypeOf('function')
    const event = { preventDefault: vi.fn() }
    attach!(event)
    expect(event.preventDefault).toHaveBeenCalled()
  })
})
