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
  token?: string
  deviceId: string
  /** ECDSA P-256 / SHA-256, `r || s`, base64url. */
  signature: string
}

/** One request for the device key to sign (`gateway/signed_requests.py`). */
export interface DeviceSignRequest {
  /** The gateway that minted the challenge (`devices.challenge`). */
  gatewayId: string
  method: string
  /** The exact JSON text of the params, without passwords or keys. */
  paramsText: string
  /**
   * The commitment to the passwords and keys sent beside the params, under a
   * salt the renderer drew (`secrets-commitment`): hex SHA-256, over an
   * empty block when there are none. Main never sees the secrets themselves.
   */
  secretsHash: string
  nonce: string
  expiresAt: number
  /** For an approval: the text its `approvalDigest` hashes (`approval.canonical`). */
  canonical?: string | null
}

/**
 * A signed request, or why there is none. `mismatch`: an approval whose
 * canonical text does not hash to its digest, or whose terms main cannot
 * read. `unsupported`: a request main has no words for, which it does not
 * sign. `declined`: the confirmation main draws was refused or closed.
 * `cancelled` / `unavailable` / `failed` are the Touch ID sheet's.
 */
export type DeviceSignResult =
  | { ok: true; statement: string; signature: string }
  | {
      ok: false
      reason:
        | 'invalid'
        | 'not_paired'
        | 'mismatch'
        | 'unsupported'
        | 'declined'
        | 'expired'
        | 'cancelled'
        | 'unavailable'
        | 'failed'
    }
