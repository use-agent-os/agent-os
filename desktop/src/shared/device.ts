/** The public half of this Mac's device key (main/device-key.ts). */
export interface DeviceInfo {
  /** The first 16 hex of SHA-256(public key): what the gateway calls this device. */
  deviceId: string
  /** 65 bytes of uncompressed SEC1 P-256, base64url. */
  publicKey: string
}

/** `auth.device` in the gateway handshake: one signed connect challenge. */
export interface DeviceConnectProof {
  deviceId: string
  /** ECDSA P-256 / SHA-256, `r || s`, base64url. */
  signature: string
}
