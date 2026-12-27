// @vitest-environment node
import { describe, expect, it } from 'vitest'

import {
  installFileRequestGuard,
  isBlockedFileRequest,
  type FileRequestSession,
} from './file-requests'

const PACKAGED = 'file:///Applications/AgentOS.app/Contents/Resources/app.asar/out/renderer/'
const DEV = 'http://localhost:5173'

describe('isBlockedFileRequest', () => {
  it('lets a packaged renderer load its own files', () => {
    for (const url of [
      `${PACKAGED}index.html`,
      `${PACKAGED}assets/logo.png`,
      // `localhost` is the empty host under another spelling: the URL
      // parser folds it onto the local machine, no connection is opened.
      'file://localhost/Applications/AgentOS.app/Contents/Resources/app.asar/out/renderer/assets/logo.png',
      'file://LOCALHOST/app/logo.png',
    ]) {
      expect(isBlockedFileRequest(url, PACKAGED), url).toBe(false)
    }
  })

  it('blocks a packaged renderer reaching another host', () => {
    for (const url of [
      'file://other-host/share/logo.png',
      'file://OTHER-HOST/share/logo.png',
      // Even at the app's own path: the host is the offence, not the path.
      'file://other-host/Applications/AgentOS.app/Contents/Resources/app.asar/out/renderer/index.html',
      'file://127.0.0.1/share/logo.png',
      'file://[::1]/share/logo.png',
      'file://localhost.example/share/logo.png',
    ]) {
      expect(isBlockedFileRequest(url, PACKAGED), url).toBe(true)
    }
  })

  it('matches a renderer on a network share only on that share host', () => {
    // What pathToFileURL gives on Windows for an install under \\srv\share.
    const unc = 'file://srv/share/AgentOS/out/renderer/'
    expect(isBlockedFileRequest('file://srv/share/AgentOS/out/renderer/assets/logo.png', unc)).toBe(
      false,
    )
    expect(isBlockedFileRequest('file://SRV/share/AgentOS/out/renderer/index.html', unc)).toBe(
      false,
    )
    for (const url of [
      'file://other/share/AgentOS/out/renderer/index.html',
      'file:///share/AgentOS/out/renderer/index.html',
      'file://localhost/share/AgentOS/out/renderer/index.html',
    ]) {
      expect(isBlockedFileRequest(url, unc), url).toBe(true)
    }
  })

  it('blocks every file request from a dev renderer', () => {
    // Dev assets come from the dev server; the CSP's 'self' is that http
    // origin, so no file: subresource is the app's own in a dev run.
    for (const url of ['file:///app/out/renderer/assets/logo.png', 'file://other-host/x.png']) {
      expect(isBlockedFileRequest(url, DEV), url).toBe(true)
    }
  })

  it('leaves other schemes alone', () => {
    for (const url of [
      'https://assets.example.com/logo.png',
      'http://127.0.0.1:18791/api/v1/artifacts/a',
      'data:image/png;base64,iVBORw0KGgo=',
      'blob:file:///9f2c1c2e-0000-4000-8000-000000000000',
      'agentos-pet://sheet/cat',
      'ws://127.0.0.1:18791/ws',
    ]) {
      expect(isBlockedFileRequest(url, PACKAGED), url).toBe(false)
      expect(isBlockedFileRequest(url, DEV), url).toBe(false)
    }
  })

  it('refuses a file URL it cannot parse, and only that', () => {
    expect(isBlockedFileRequest('file://[::1', PACKAGED)).toBe(true)
    expect(isBlockedFileRequest('not a url', PACKAGED)).toBe(false)
    expect(isBlockedFileRequest('', PACKAGED)).toBe(false)
  })
})

describe('installFileRequestGuard', () => {
  it('cancels foreign-host file requests and lets the rest through', () => {
    type Listener = (
      details: { url: string },
      callback: (response: { cancel?: boolean }) => void,
    ) => void
    let filter: unknown = null
    let listener: Listener | null = null
    const ses = {
      webRequest: {
        onBeforeRequest: (f: unknown, l: Listener) => {
          filter = f
          listener = l
        },
      },
    } as unknown as FileRequestSession
    installFileRequestGuard(ses, PACKAGED)
    expect(filter).toEqual({ urls: ['file://*/*'] })

    const decide = (url: string): boolean | undefined => {
      let out: { cancel?: boolean } = {}
      listener?.({ url }, (response) => (out = response))
      return out.cancel
    }
    expect(decide('file://other-host/share/logo.png')).toBe(true)
    expect(decide(`${PACKAGED}assets/logo.png`)).toBe(false)
    expect(decide('file://localhost/app/logo.png')).toBe(false)
  })
})
