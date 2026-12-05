import { describe, expect, it, vi } from 'vitest'

// Only the dialog's options are under test; electron itself is never asked.
vi.mock('electron', () => ({
  BrowserWindow: { getFocusedWindow: () => null, getAllWindows: () => [] },
  dialog: { showMessageBox: vi.fn() },
  ipcMain: { handle: vi.fn() },
}))
vi.mock('../security', () => ({ authenticate: vi.fn(), biometricsAvailable: () => false }))

import { confirmSignRequest } from './device'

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
