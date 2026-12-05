import { create } from 'zustand'

/**
 * What the connected gateway said about paired devices in its hello
 * (`auth.devices`, src/agentos/gateway/websocket.py), and what this Mac's
 * device key did about it. Written by `app/device-link.ts`.
 */
export interface DeviceAccess {
  /** The gateway asks this connection for a paired device. */
  required: boolean
  /**
   * The connection is waiting to be paired: the gateway let it in for one
   * call, `devices.enroll.complete`, and refuses everything else.
   */
  enroll: boolean
  /** This Mac's key signed the connection. */
  proved: boolean
  /** The gateway's id, from its connect challenge. */
  gatewayId: string | null
  /**
   * The epoch this Mac remembers when the gateway now shows a lower one: its
   * device list was replaced by an older copy. Null otherwise.
   */
  rolledBackFrom: number | null
}

export const NO_DEVICE_ACCESS: DeviceAccess = {
  required: false,
  enroll: false,
  proved: false,
  gatewayId: null,
  rolledBackFrom: null,
}

export const useDeviceAccess = create<DeviceAccess>(() => ({ ...NO_DEVICE_ACCESS }))
