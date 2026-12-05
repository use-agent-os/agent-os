import { ipcMain } from 'electron'
import type { DeviceConnectResult, DeviceInfo } from '@shared/device'
import { IPC } from '@shared/ipc'
import { ConnectGate, type DeviceKeyStore } from '../device-key'
import { authenticate, biometricsAvailable } from '../security'

/** What the Touch ID sheet says before the device key signs a connection. */
const CONNECT_REASON = 'connect to your AgentOS gateway'

/**
 * The device key's doors out of main. The private key stays here: the
 * renderer gets the public half and signatures over a connect challenge of a
 * gateway the key is paired with, behind Touch ID (`ConnectGate`).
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
    async (_e, gatewayId: unknown, nonce: unknown, url: unknown): Promise<DeviceConnectResult> => {
      // Not paired with this gateway, or not at this address: nothing to
      // sign, and no sheet either.
      const standing = deviceKey.standing(gatewayId, url)
      if (standing !== 'paired') return { proof: null, reason: standing }
      if (!(await gate.allow())) return { proof: null, reason: 'not_confirmed' }
      const proof = deviceKey.signConnect(gatewayId, nonce, url)
      return proof ? { proof, reason: null } : { proof: null, reason: 'failed' }
    },
  )

  ipcMain.handle(
    IPC.device.remember,
    (_e, gatewayId: unknown, epoch: unknown, url: unknown): boolean =>
      deviceKey.remember(gatewayId, epoch, url),
  )

  ipcMain.handle(IPC.device.renew, (): DeviceInfo | null => deviceKey.renew())

  ipcMain.handle(IPC.device.forget, (_e, gatewayId: unknown): boolean =>
    deviceKey.forget(gatewayId),
  )

  ipcMain.handle(IPC.device.noteEpoch, (_e, gatewayId: unknown, epoch: unknown): number | null =>
    deviceKey.noteEpoch(gatewayId, epoch),
  )
}
