import { ipcMain } from 'electron'
import type { DeviceConnectProof, DeviceInfo, DeviceSignResult } from '@shared/device'
import { IPC } from '@shared/ipc'
import { ConnectGate, type DeviceKeyStore } from '../device-key'
import { signDeviceRequest } from '../request-signing'
import { authenticate, biometricsAvailable } from '../security'

/** What the Touch ID sheet says before the device key signs a connection. */
const CONNECT_REASON = 'connect to your AgentOS gateway'

/**
 * The device key's doors out of main. The private key stays here: the
 * renderer gets the public half, signatures over a connect challenge of a
 * gateway the key is paired with, behind Touch ID (`ConnectGate`), and
 * signatures over one request at a time, each behind its own Touch ID sheet
 * worded here (`request-signing.ts`).
 */
export function registerDeviceIpc(deviceKey: DeviceKeyStore): void {
  const gate = new ConnectGate({
    available: () => biometricsAvailable(),
    confirm: async () => (await authenticate(CONNECT_REASON)).ok,
    now: () => Date.now(),
  })

  ipcMain.handle(IPC.device.info, (): DeviceInfo | null => deviceKey.info())

  ipcMain.handle(
    IPC.device.signConnect,
    async (_e, gatewayId: unknown, nonce: unknown): Promise<DeviceConnectProof | null> => {
      // Not paired with this gateway: nothing to sign, and no sheet either.
      if (!deviceKey.isPaired(gatewayId)) return null
      if (!(await gate.allow())) return null
      return deviceKey.signConnect(gatewayId, nonce)
    },
  )

  ipcMain.handle(IPC.device.signRequest, (_e, request: unknown): Promise<DeviceSignResult> =>
    signDeviceRequest(
      {
        isPaired: (gatewayId) => deviceKey.isPaired(gatewayId),
        available: () => biometricsAvailable(),
        authenticate: (reason) => authenticate(reason),
        sign: (parts) => deviceKey.signRequest(parts),
        now: () => Date.now(),
      },
      request,
    ),
  )

  ipcMain.handle(IPC.device.remember, (_e, gatewayId: unknown, epoch: unknown): boolean =>
    deviceKey.remember(gatewayId, epoch),
  )

  ipcMain.handle(IPC.device.forget, (_e, gatewayId: unknown): boolean =>
    deviceKey.forget(gatewayId),
  )

  ipcMain.handle(IPC.device.noteEpoch, (_e, gatewayId: unknown, epoch: unknown): number | null =>
    deviceKey.noteEpoch(gatewayId, epoch),
  )
}
