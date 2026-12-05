import { create } from 'zustand'
import { apiUrl } from './api-origin'
import { authenticatedHeaders } from './http-auth'
import type { WsRpcClient } from './ws-rpc'

/**
 * This browser as a paired device (docs/remote-access.md#paired-devices).
 *
 * A gateway with `[auth.devices] mode = "required"` lets a browser on another
 * machine in only with a passkey it paired. Three steps, all over HTTP
 * (`gateway/http_devices.py`), because the session is a cookie this page's
 * scripts can never read and only a response can set:
 *
 * - pairing: a code from the gateway's machine, and a new passkey whose
 *   public key the gateway keeps;
 * - signing in: the passkey answers a challenge, and the answer is traded
 *   for the session cookie; the WebSocket is then opened again so the cookie
 *   rides its upgrade request;
 * - signing out: the session ends and the cookie is removed.
 *
 * The challenge is fetched before the user taps (`prepareChallenge`): a
 * browser may refuse `navigator.credentials` once a network round trip has
 * come between the tap and the call. A refused or dismissed prompt leaves
 * nothing behind; the next tap uses a fresh challenge.
 */

/** Why a pairing or a sign-in did not happen. */
export type DeviceAuthCode =
  | 'unsupported'
  | 'cancelled'
  | 'unavailable'
  | 'origin'
  | 'code_invalid'
  | 'challenge'
  | 'key_format'
  | 'vault_locked'
  | 'not_paired'
  | 'rate_limited'
  | 'network'
  | 'failed'

export class DeviceAuthError extends Error {
  constructor(
    readonly code: DeviceAuthCode,
    message?: string,
  ) {
    super(message ?? code)
    this.name = 'DeviceAuthError'
  }
}

/** A challenge the gateway gave, good for one use within two minutes. */
export interface PasskeyChallenge {
  challenge: string
  rpId: string
  expiresAt: number
}

const SERVER_CODES: Record<string, DeviceAuthCode> = {
  'devices.web_unavailable': 'unavailable',
  'devices.origin': 'origin',
  'devices.code_invalid': 'code_invalid',
  'devices.challenge_invalid': 'challenge',
  'devices.key_format': 'key_format',
  'devices.vault_locked': 'vault_locked',
  'devices.assertion_invalid': 'not_paired',
  AUTH_RATE_LIMITED: 'rate_limited',
}

function b64url(data: ArrayBuffer | Uint8Array): string {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data)
  let text = ''
  for (const byte of bytes) text += String.fromCharCode(byte)
  return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function fromB64url(text: string): Uint8Array<ArrayBuffer> {
  const raw = atob(text.replace(/-/g, '+').replace(/_/g, '/'))
  const bytes = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i)
  return bytes
}

/** Whether this browser can hold a passkey for this page at all. */
export function passkeysSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.isSecureContext === true &&
    typeof window.PublicKeyCredential === 'function' &&
    typeof navigator.credentials?.create === 'function'
  )
}

async function post<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const url = apiUrl(`/api/v1/devices/${path}`)
  let response: Response
  try {
    response = await fetch(url, {
      method: 'POST',
      // The answer sets (or clears) the session cookie.
      credentials: 'include',
      headers: authenticatedHeaders(url, { 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    })
  } catch {
    throw new DeviceAuthError('network')
  }
  let data: unknown = null
  try {
    data = await response.json()
  } catch {
    /* an empty or non-JSON answer is read from the status alone */
  }
  if (response.ok) return (data ?? {}) as T
  const { code, error } = (data ?? {}) as { code?: unknown; error?: unknown }
  throw new DeviceAuthError(
    (typeof code === 'string' && SERVER_CODES[code]) || 'failed',
    typeof error === 'string' ? error : undefined,
  )
}

/** A fresh challenge. Call it when the screen opens, not when the button is tapped. */
export async function prepareChallenge(): Promise<PasskeyChallenge> {
  const res = await post<Partial<PasskeyChallenge>>('session/begin', {})
  if (typeof res.challenge !== 'string' || typeof res.rpId !== 'string') {
    throw new DeviceAuthError('failed')
  }
  return {
    challenge: res.challenge,
    rpId: res.rpId,
    expiresAt: typeof res.expiresAt === 'number' ? res.expiresAt : Date.now() + 120_000,
  }
}

/** A prompt the user dismissed, or the browser refused, is not an error to explain at length. */
function promptError(err: unknown): DeviceAuthError {
  if (err instanceof DeviceAuthError) return err
  const name = (err as { name?: unknown } | null)?.name
  if (name === 'NotAllowedError' || name === 'AbortError') return new DeviceAuthError('cancelled')
  if (name === 'SecurityError') return new DeviceAuthError('origin')
  return new DeviceAuthError('failed', err instanceof Error ? err.message : undefined)
}

/**
 * Pair this browser: make a passkey bound to the gateway's address and hand
 * its public key over with the pairing `code`. Signing in is a second step
 * (`signInWithPasskey`), which also proves the passkey works.
 */
export async function pairPasskey(
  prepared: PasskeyChallenge,
  code: string,
  label: string,
): Promise<{ deviceId: string; label: string }> {
  if (!passkeysSupported()) throw new DeviceAuthError('unsupported')
  const name = label.trim() || 'AgentOS console'
  let credential: Credential | null
  try {
    credential = await navigator.credentials.create({
      publicKey: {
        challenge: fromB64url(prepared.challenge),
        rp: { id: prepared.rpId, name: 'AgentOS' },
        user: {
          id: crypto.getRandomValues(new Uint8Array(new ArrayBuffer(16))),
          name,
          displayName: name,
        },
        // ES256 only: the gateway verifies P-256 and nothing else.
        pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
        authenticatorSelection: { residentKey: 'required', userVerification: 'required' },
        attestation: 'none',
        timeout: 110_000,
      },
    })
  } catch (err) {
    throw promptError(err)
  }
  const created = credential as PublicKeyCredential | null
  const response = created?.response as AuthenticatorAttestationResponse | undefined
  const publicKey = typeof response?.getPublicKey === 'function' ? response.getPublicKey() : null
  if (!created || !response || !publicKey) throw new DeviceAuthError('key_format')
  const res = await post<{ deviceId?: unknown; label?: unknown }>('enroll/complete', {
    code,
    label: name,
    pubkey: b64url(publicKey),
    credentialId: b64url(created.rawId),
    challenge: prepared.challenge,
    clientDataJSON: b64url(response.clientDataJSON),
  })
  return {
    deviceId: typeof res.deviceId === 'string' ? res.deviceId : '',
    label: typeof res.label === 'string' ? res.label : name,
  }
}

/**
 * Sign in: the passkey answers `prepared`, and the gateway's answer sets the
 * session cookie. The caller then reconnects the socket.
 */
export async function signInWithPasskey(prepared: PasskeyChallenge): Promise<{ deviceId: string }> {
  if (!passkeysSupported()) throw new DeviceAuthError('unsupported')
  let credential: Credential | null
  try {
    credential = await navigator.credentials.get({
      publicKey: {
        challenge: fromB64url(prepared.challenge),
        rpId: prepared.rpId,
        userVerification: 'required',
        timeout: 110_000,
      },
    })
  } catch (err) {
    throw promptError(err)
  }
  const got = credential as PublicKeyCredential | null
  const response = got?.response as AuthenticatorAssertionResponse | undefined
  if (!got || !response?.signature) throw new DeviceAuthError('failed')
  const res = await post<{ deviceId?: unknown }>('session/complete', {
    credentialId: b64url(got.rawId),
    challenge: prepared.challenge,
    authenticatorData: b64url(response.authenticatorData),
    clientDataJSON: b64url(response.clientDataJSON),
    signature: b64url(response.signature),
  })
  return { deviceId: typeof res.deviceId === 'string' ? res.deviceId : '' }
}

/** End this browser's device session. Never throws: there is nothing to do about a failure. */
export async function signOutDevice(): Promise<void> {
  try {
    await post('session/end', {})
  } catch {
    /* the cookie expires on its own; the gateway forgets the session at its next restart */
  }
}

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
}

export const NO_DEVICE_GATE: DeviceGate = { required: false, enroll: false, sessionNotSent: false }

export const useDeviceGate = create<DeviceGate>(() => ({ ...NO_DEVICE_GATE }))

let signedInAt = 0
/** How long after a sign-in an `enroll` hello means the cookie did not travel. */
const SIGN_IN_GRACE_MS = 30_000

/** Note a sign-in that the gateway accepted; the next hello is read against it. */
export function noteSignedIn(now: number = Date.now()): void {
  signedInAt = now
}

function readHello(hello: unknown): { required: boolean; enroll: boolean } {
  const devices = (hello as { auth?: { devices?: unknown } } | null)?.auth?.devices
  if (!devices || typeof devices !== 'object') return { required: false, enroll: false }
  const { mode, enroll } = devices as { mode?: unknown; enroll?: unknown }
  return { required: mode === 'required', enroll: mode === 'required' && enroll === true }
}

/** Keep `useDeviceGate` in step with the connection. Returns the undo. */
export function bindDeviceGate(
  rpc: Pick<WsRpcClient, 'on'>,
  now: () => number = Date.now,
): () => void {
  const offHello = rpc.on('_hello', (hello) => {
    const { required, enroll } = readHello(hello)
    const sessionNotSent = enroll && signedInAt > 0 && now() - signedInAt < SIGN_IN_GRACE_MS
    if (!enroll) signedInAt = 0
    useDeviceGate.setState({ required, enroll, sessionNotSent })
  })
  return () => {
    offHello()
    signedInAt = 0
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
  }
}
