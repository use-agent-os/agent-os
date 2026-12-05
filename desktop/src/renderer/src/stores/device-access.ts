import { create } from 'zustand'

/**
 * What the connected gateway said about paired devices in its hello
 * (`auth.devices`, src/agentos/gateway/websocket.py), and what this Mac's
 * device key did about it. Written by `app/device-link.ts`.
 */
/**
 * Why a connection is being held for pairing:
 * - `not_paired`: this Mac's key was never paired with the gateway;
 * - `host_mismatch`: it was, at another address than this one;
 * - `not_confirmed`: it is, and the Touch ID sheet was dismissed or failed;
 * - `rejected`: it signed, and the gateway did not accept the signature (the
 *   device was revoked there, or its list of devices was reset);
 * - `failed`: the key could not be read or used.
 */
export type DeviceHold = 'not_paired' | 'host_mismatch' | 'not_confirmed' | 'rejected' | 'failed'

export interface DeviceAccess {
  /** The gateway asks this connection for a paired device. */
  required: boolean
  /**
   * The connection is waiting to be paired: the gateway let it in for one
   * call, `devices.enroll.complete`, and refuses everything else.
   */
  enroll: boolean
  /** Why, while `enroll` is set; null otherwise. */
  hold: DeviceHold | null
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
  hold: null,
  proved: false,
  gatewayId: null,
  rolledBackFrom: null,
}

export const useDeviceAccess = create<DeviceAccess>(() => ({ ...NO_DEVICE_ACCESS }))
