/**
 * What the gateway says about paired devices for this connection.
 *
 * Kept apart from `device-webauthn.ts` (the passkey ceremony) because the
 * shell reads this on every load, and the ceremony is only needed on the
 * screen that asks for a passkey.
 */
import { create } from 'zustand'
import type { WsRpcClient } from '@/lib/ws-rpc'

/** What the gateway's hello said about paired devices for this connection. */
export interface DeviceGate {
  /** The gateway asks connections from another machine for a paired device. */
  required: boolean
  /** This connection proved none: it may pair, and nothing else. */
  enroll: boolean
  /**
   * A sign-in just succeeded and the socket was opened again, yet the gateway
   * still saw no device: the browser did not send the session cookie with
   * the connection.
   */
  sessionNotSent: boolean
  /**
   * How this connection is the operator's when a device proved it: a key
   * that signed the handshake (`device`) or this browser's passkey session
   * (`device_session`), whose writes each need the passkey. Null otherwise.
   */
  via: 'device' | 'device_session' | null
}

export const NO_DEVICE_GATE: DeviceGate = {
  required: false,
  enroll: false,
  sessionNotSent: false,
  via: null,
}

export const useDeviceGate = create<DeviceGate>(() => ({ ...NO_DEVICE_GATE }))

let signedInAt = 0
/** How long after a sign-in an `enroll` hello means the cookie did not travel. */
const SIGN_IN_GRACE_MS = 30_000

/** Note a sign-in that the gateway accepted; the next hello is read against it. */
export function noteSignedIn(now: number = Date.now()): void {
  signedInAt = now
}

function readHello(hello: unknown): Pick<DeviceGate, 'required' | 'enroll' | 'via'> {
  const devices = (hello as { auth?: { devices?: unknown } } | null)?.auth?.devices
  if (!devices || typeof devices !== 'object') return { required: false, enroll: false, via: null }
  const { mode, enroll, via } = devices as { mode?: unknown; enroll?: unknown; via?: unknown }
  const required = mode === 'required'
  return {
    required,
    enroll: required && enroll === true,
    via: required && (via === 'device' || via === 'device_session') ? via : null,
  }
}

/** Keep `useDeviceGate` in step with the connection. Returns the undo. */
export function bindDeviceGate(
  rpc: Pick<WsRpcClient, 'on'>,
  now: () => number = Date.now,
): () => void {
  const offHello = rpc.on('_hello', (hello) => {
    const { required, enroll, via } = readHello(hello)
    const sessionNotSent = enroll && signedInAt > 0 && now() - signedInAt < SIGN_IN_GRACE_MS
    if (!enroll) signedInAt = 0
    useDeviceGate.setState({ required, enroll, sessionNotSent, via })
  })
  return () => {
    offHello()
    signedInAt = 0
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
  }
}
