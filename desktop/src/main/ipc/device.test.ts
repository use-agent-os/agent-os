import { mkdtempSync, readFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { describe, expect, it, vi } from 'vitest'

// Only the dialog's options are under test; electron itself is never asked.
vi.mock('electron', () => ({
  BrowserWindow: { getFocusedWindow: () => null, getAllWindows: () => [] },
  dialog: { showMessageBox: vi.fn() },
  ipcMain: { handle: vi.fn() },
}))
vi.mock('../security', () => ({ authenticate: vi.fn(), biometricsAvailable: () => false }))

import { ipcMain } from 'electron'
import { IPC } from '@shared/ipc'
import { DeviceKeyStore } from '../device-key'
import { confirmSignRequest, registerDeviceIpc } from './device'

const TERMS = { reason: 'approve it', lines: ['Approve this order:', 'Wallet: 0xabc'] }

describe('confirmSignRequest', () => {
  it('shows every line, with Cancel as the default and as what closing means', async () => {
    const ask = vi.fn(async () => ({ response: 1 }))
    await expect(confirmSignRequest({ ...TERMS, touchId: true }, ask)).resolves.toBe(true)
    const [options, parent] = ask.mock.calls[0] as unknown as [Electron.MessageBoxOptions, unknown]
    expect(parent).toBeNull()
    expect(options.detail).toBe('Approve this order:\nWallet: 0xabc')
    expect(options.buttons).toEqual(['Cancel', 'Continue to Touch ID'])
    expect(options.defaultId).toBe(0)
    expect(options.cancelId).toBe(0)
  })

  it('offers to sign outright only where no Touch ID sheet follows', async () => {
    const ask = vi.fn(async () => ({ response: 1 }))
    await confirmSignRequest({ ...TERMS, touchId: false }, ask)
    const [options] = ask.mock.calls[0] as unknown as [Electron.MessageBoxOptions]
    expect(options.buttons).toEqual(['Cancel', 'Sign'])
  })

  it('takes only the second button as a yes', async () => {
    for (const response of [0, 2, -1]) {
      const ask = vi.fn(async () => ({ response }))
      await expect(confirmSignRequest({ ...TERMS, touchId: false }, ask)).resolves.toBe(false)
    }
  })
})

describe('device:remember over IPC', () => {
  const PAIRED_AT = 'wss://box.example/ws'
  const OTHER = 'wss://other.example/ws'

  /** The handler main registers for a channel, as the renderer's invoke reaches it. */
  function handlerFor(channel: string, store: DeviceKeyStore) {
    vi.mocked(ipcMain.handle).mockClear()
    registerDeviceIpc(store)
    const found = vi.mocked(ipcMain.handle).mock.calls.find(([name]) => name === channel)
    if (!found) throw new Error(`no handler for ${channel}`)
    return (...args: unknown[]) => found[1]({} as Electron.IpcMainInvokeEvent, ...args)
  }

  function realStore() {
    const file = path.join(mkdtempSync(path.join(os.tmpdir(), 'agentos-ipc-')), 'device-key.bin')
    const store = new DeviceKeyStore(file, {
      isEncryptionAvailable: () => true,
      encryptString: (text) => Buffer.from(text),
      decryptString: (blob) => blob.toString(),
    })
    return { file, store }
  }

  it('remembers nothing for a caller that names no key, and leaves a new key pairable', () => {
    const { file, store } = realStore()
    const old = store.info()!
    store.remember('gw-other', 2, OTHER)
    const remember = handlerFor(IPC.device.remember, store)
    const before = readFileSync(file)
    // After a renew, "no key named" must not be read as "the stored key":
    // that would record the gateway against the revoked key and drop the
    // one the gateway has just paired.
    const fresh = store.renew()!
    const spy = vi.spyOn(store, 'remember')

    for (const publicKey of [undefined, null, 7, {}, [fresh.publicKey], true]) {
      expect(remember('gw-1', 3, PAIRED_AT, publicKey)).toBe(false)
    }
    expect(remember('gw-1', 3, PAIRED_AT)).toBe(false)

    expect(spy).not.toHaveBeenCalled()
    expect(readFileSync(file).equals(before)).toBe(true)
    expect(store.info()).toEqual(old)
    expect(store.standing('gw-other', OTHER)).toBe('paired')
    expect(store.standing('gw-1', PAIRED_AT)).toBe('not_paired')

    // The new key is still there to be paired, by name.
    expect(remember('gw-1', 3, PAIRED_AT, fresh.publicKey)).toBe(true)
    expect(spy).toHaveBeenCalledTimes(1)
    expect(store.info()).toEqual(fresh)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
    expect(store.standing('gw-other', OTHER)).toBe('not_paired')
  })

  it("remembers a gateway that paired this Mac's own key", () => {
    const { store } = realStore()
    const remember = handlerFor(IPC.device.remember, store)
    expect(remember('gw-1', 1, PAIRED_AT, 'not-this-key')).toBe(false)
    expect(remember('gw-1', 1, PAIRED_AT, store.info()!.publicKey)).toBe(true)
    expect(store.standing('gw-1', PAIRED_AT)).toBe('paired')
  })
})
