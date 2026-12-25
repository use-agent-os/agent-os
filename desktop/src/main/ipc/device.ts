import { BrowserWindow, dialog, ipcMain } from 'electron'
import type { DeviceConnectResult, DeviceInfo, DeviceSignResult } from '@shared/device'
import { IPC } from '@shared/ipc'
import { ConnectGate, type DeviceKeyStore } from '../device-key'
import { signDeviceRequest, type SignTerms } from '../request-signing'
import { authenticate, biometricsAvailable } from '../security'

/** What the Touch ID sheet says before the device key signs a connection. */
const CONNECT_REASON = 'connect to your AgentOS gateway'

/**
 * The confirmation for one signed request, drawn by main: every term the
 * signature covers, as text main wrote from the request. The renderer has
 * no part in it, so a page that can script the window cannot change what
 * is shown or answer for the owner. Cancel is the default and what Return,
 * Escape and closing the dialog mean.
 */
export async function confirmSignRequest(
  terms: SignTerms & { touchId: boolean },
  ask: (
    options: Electron.MessageBoxOptions,
    parent: BrowserWindow | null,
  ) => Promise<{ response: number }> = (options, parent) =>
    parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options),
): Promise<boolean> {
  const parent = BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0] ?? null
  const { response } = await ask(
    {
      type: 'warning',
      title: 'AgentOS',
      message: "Sign this with this Mac's device key?",
      detail: terms.lines.join('\n'),
      buttons: ['Cancel', terms.touchId ? 'Continue to Touch ID' : 'Sign'],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    },
    parent && !parent.isDestroyed() ? parent : null,
  )
  return response === 1
}

/**
 * The device key's doors out of main. The private key stays here: the
 * renderer gets the public half, signatures over a connect challenge of a
 * gateway the key is paired with, behind Touch ID (`ConnectGate`), and
 * signatures over one request at a time, each behind a confirmation drawn
 * here and then Touch ID (`request-signing.ts`).
 */
export function registerDeviceIpc(deviceKey: DeviceKeyStore): void {
  const gate = new ConnectGate({
    available: () => biometricsAvailable(),
    confirm: async () => (await authenticate(CONNECT_REASON)).ok,
    now: () => Date.now(),
  })

  // Where the key last signed a connection to each gateway, since launch. A
  // request is signed only for a gateway this app is connected to as a
  // device, at the address it was paired at: the renderer does not get to
  // say where that is a second time.
  const connectedAt = new Map<string, string>()

  ipcMain.handle(IPC.device.info, (): DeviceInfo | null => deviceKey.info())

  ipcMain.handle(
    IPC.device.signConnect,
    async (
      _e,
      gatewayId: unknown,
      nonce: unknown,
      url: unknown,
      replacement?: unknown,
      gatewayRetry?: unknown,
    ): Promise<DeviceConnectResult> => {
      // Not paired with this gateway, or not at this address: nothing to
      // sign, and no sheet either.
      const standing = deviceKey.standing(gatewayId, url)
      if (standing !== 'paired') return { proof: null, reason: standing }
      if (!(await gate.allow())) return { proof: null, reason: 'not_confirmed' }
      const proof = deviceKey.signConnect(gatewayId, nonce, url, replacement, gatewayRetry === true)
      if (proof && typeof gatewayId === 'string' && typeof url === 'string') {
        connectedAt.set(gatewayId, url)
      }
      return proof ? { proof, reason: null } : { proof: null, reason: 'failed' }
    },
  )

  ipcMain.handle(IPC.device.signRequest, (_e, request: unknown): Promise<DeviceSignResult> =>
    signDeviceRequest(
      {
        isPaired: (gatewayId) =>
          deviceKey.standing(gatewayId, connectedAt.get(gatewayId)) === 'paired',
        available: () => biometricsAvailable(),
        confirm: (terms) => confirmSignRequest(terms),
        authenticate: (reason) => authenticate(reason),
        sign: (parts) =>
          deviceKey.signRequest({ ...parts, url: connectedAt.get(parts.gatewayId) ?? '' }),
        now: () => Date.now(),
      },
      request,
    ),
  )

  ipcMain.handle(
    IPC.device.remember,
    (
      _e,
      gatewayId: unknown,
      epoch: unknown,
      url: unknown,
      publicKey: unknown,
      token?: unknown,
    ): boolean =>
      // A caller that names no key gets nothing remembered: which key the
      // gateway paired is what decides the one that is kept.
      typeof publicKey === 'string' && deviceKey.remember(gatewayId, epoch, url, publicKey, token),
  )

  ipcMain.handle(IPC.device.renew, (): DeviceInfo | null => deviceKey.renew())

  ipcMain.handle(IPC.device.forget, (_e, gatewayId: unknown): boolean =>
    deviceKey.forget(gatewayId),
  )

  ipcMain.handle(IPC.device.noteEpoch, (_e, gatewayId: unknown, epoch: unknown): number | null =>
    deviceKey.noteEpoch(gatewayId, epoch),
  )
}
