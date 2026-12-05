/** The public half of this Mac's device key (main/device-key.ts). */
export interface DeviceInfo {
  /** The first 16 hex of SHA-256(public key): what the gateway calls this device. */
  deviceId: string
  /** 65 bytes of uncompressed SEC1 P-256, base64url. */
  publicKey: string
}

/**
 * Why this Mac's key signed nothing for a connect challenge:
 * - `not_paired`: the key was never paired with that gateway;
 * - `host_mismatch`: it was, at another address than the one being connected to;
 * - `not_confirmed`: the Touch ID sheet was dismissed or did not match;
 * - `failed`: the key could not be read or used.
 */
export type DeviceConnectRefusal = 'not_paired' | 'host_mismatch' | 'not_confirmed' | 'failed'

/** The answer to one connect challenge: a proof, or why there is none. */
export type DeviceConnectResult =
  { proof: DeviceConnectProof; reason: null } | { proof: null; reason: DeviceConnectRefusal }

/** `auth.device` in the gateway handshake: one signed connect challenge. */
export interface DeviceConnectProof {
  deviceId: string
  /** ECDSA P-256 / SHA-256, `r || s`, base64url. */
  signature: string
}
