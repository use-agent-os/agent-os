import {
  createHash,
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  sign,
} from 'node:crypto'
import { chmodSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import type { DeviceConnectProof, DeviceInfo } from '@shared/device'
import type { SafeStorageLike } from './gateway/vault-kek'

/** What a device signs at connect, before the gateway's id and the nonce. */
const CONNECT_CONTEXT = Buffer.from('agentos/device-connect/v1\0', 'utf8')
/** What a device signs for one request, before the statement's JSON text. */
const REQUEST_CONTEXT = Buffer.from('agentos/device-request/v1\0', 'utf8')
const GATEWAY_ID_MAX = 128
const NONCE_MAX = 256
/** A gateway's id and a challenge nonce are printable ASCII without a NUL to split on. */
const TOKEN = /^[\x21-\x7e]+$/

interface StoredKey {
  v: 1
  /** PKCS#8 PEM of the P-256 private key. */
  privateKey: string
  /**
   * The gateways this key was paired with: the highest epoch each showed,
   * and the host it was reached at when it paired.
   */
  gateways: Record<string, { epoch: number; host: string; token?: string; url?: string }>
}

/** Whether, and where, this key is paired with a gateway. */
export type PairingStanding = 'paired' | 'not_paired' | 'host_mismatch'

/** The host a gateway address names, lowercased; empty when it names none. */
export function hostOf(url: unknown): string {
  if (typeof url !== 'string' || !url || url.length > 2048) return ''
  try {
    return new URL(url).hostname.replace(/\.$/, '').toLowerCase()
  } catch {
    return ''
  }
}

function isToken(value: unknown, max: number): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= max && TOKEN.test(value)
}

function sameEndpoint(a: unknown, b: unknown): boolean {
  try {
    return typeof a === 'string' && typeof b === 'string' && new URL(a).href === new URL(b).href
  } catch {
    return false
  }
}

function isDeviceToken(token: unknown): token is string {
  return typeof token === 'string' && /^dt1_[0-9a-f]{64}$/.test(token)
}

function base64url(buffer: Buffer): string {
  return buffer.toString('base64url')
}

/** The 65 bytes of an uncompressed SEC1 point for a P-256 private key in PEM. */
function sec1PublicKey(privateKeyPem: string): Buffer {
  const jwk = createPublicKey(createPrivateKey(privateKeyPem)).export({ format: 'jwk' })
  const x = Buffer.from(String(jwk.x), 'base64url')
  const y = Buffer.from(String(jwk.y), 'base64url')
  if (x.length !== 32 || y.length !== 32) throw new Error('not a P-256 key')
  return Buffer.concat([Buffer.from([0x04]), x, y])
}

/** A new P-256 key paired with nothing, in memory. */
function generate(): StoredKey | null {
  try {
    const { privateKey } = generateKeyPairSync('ec', { namedCurve: 'prime256v1' })
    return {
      v: 1,
      privateKey: privateKey.export({ type: 'pkcs8', format: 'pem' }).toString(),
      gateways: {},
    }
  } catch {
    return null
  }
}

/** The public half of a key, as the renderer and the gateway are given it. */
function infoOf(key: StoredKey): DeviceInfo | null {
  try {
    const publicKey = sec1PublicKey(key.privateKey)
    return {
      deviceId: createHash('sha256').update(publicKey).digest('hex').slice(0, 16),
      publicKey: base64url(publicKey),
    }
  } catch {
    return null
  }
}

/**
 * This Mac's device key: what tells a gateway on another machine that a
 * connection is the owner's app, when the gateway asks for a paired device
 * (`[auth.devices] mode = "required"`, src/agentos/gateway/devices.py).
 *
 * A P-256 key made on first use. The private half is sealed with
 * `safeStorage` (`device-key.bin`), whose own key is a keychain entry only
 * this signed app reads without the user being asked; it never crosses IPC.
 * The renderer gets the public key, and signatures over two fixed message
 * shapes: the connect challenge of a gateway this key was paired with, and
 * the statement of one request to it. Nothing is signed for a gateway that
 * is not on its list of pairings, and each message starts with a context no
 * other protocol uses, so a signature made here is only ever a connect
 * proof or a request proof, never one read as the other.
 *
 * Nothing is signed either at an address other than the one the gateway was
 * paired at. A gateway's id is in its challenge, which anyone who reaches
 * the port can read: a server this app was pointed at by mistake could
 * otherwise relay the real gateway's challenge and be handed a signature
 * that gateway accepts.
 */
export class DeviceKeyStore {
  private cached: StoredKey | null = null
  /**
   * A key made by `renew`, not yet anyone's: it is in memory only, and takes
   * the stored key's place when a gateway is remembered as having paired it.
   */
  private pending: StoredKey | null = null

  constructor(
    private readonly file: string,
    private readonly storage: SafeStorageLike,
  ) {}

  /** The public half, making the key on first use. Null without a keychain. */
  info(): DeviceInfo | null {
    const key = this.load(true)
    return key ? infoOf(key) : null
  }

  /** Whether this key was paired with `gatewayId`, and at the host `url` names. */
  standing(gatewayId: unknown, url: unknown): PairingStanding {
    if (!isToken(gatewayId, GATEWAY_ID_MAX)) return 'not_paired'
    const key = this.load(false)
    if (!key || !Object.hasOwn(key.gateways, gatewayId)) return 'not_paired'
    const host = hostOf(url)
    return host && key.gateways[gatewayId]?.host === host ? 'paired' : 'host_mismatch'
  }

  /**
   * `auth.device` for one challenge of a gateway this key is paired with,
   * being connected to at the address it was paired at; else null.
   */
  signConnect(
    gatewayId: unknown,
    nonce: unknown,
    url: unknown,
    replacement?: unknown,
    gatewayRetry = false,
  ): DeviceConnectProof | null {
    if (!isToken(gatewayId, GATEWAY_ID_MAX) || !isToken(nonce, NONCE_MAX)) return null
    if (this.standing(gatewayId, url) !== 'paired') return null
    const key = this.load(false)
    const info = this.info()
    if (!key || !info) return null
    try {
      const entry = key.gateways[gatewayId]
      if (entry?.url && !sameEndpoint(entry.url, url)) return null
      if (gatewayRetry && !entry?.token) return null
      const token = gatewayRetry
        ? undefined
        : isDeviceToken(replacement)
          ? replacement
          : entry?.token
      const message = token
        ? Buffer.from(
            'agentos/device-connect/v2\0' +
              JSON.stringify([
                gatewayId,
                nonce,
                info.deviceId,
                'agentos-desktop',
                'operator',
                token,
                'darwin',
              ]),
          )
        : Buffer.concat([
            CONNECT_CONTEXT,
            Buffer.from(gatewayId, 'utf8'),
            Buffer.from([0]),
            Buffer.from(nonce, 'utf8'),
          ])
      const signature = sign('sha256', message, {
        key: createPrivateKey(key.privateKey),
        dsaEncoding: 'ieee-p1363',
      })
      return {
        deviceId: info.deviceId,
        signature: base64url(signature),
        ...(token ? { token } : {}),
      }
    } catch {
      return null
    }
  }

  /**
   * The statement and signature of one request to a gateway this key is
   * paired with (`gateway/signed_requests.py`), else null. The statement is
   * built here, from parts: the key never signs text handed to it whole.
   * The caller (`request-signing.ts`) has checked the parts and asked.
   */
  signRequest(parts: {
    gatewayId: string
    method: string
    paramsHash: string
    /** The renderer's commitment to the secrets sent beside the params. */
    secretsHash: string
    nonce: string
    expiresAt: number
    /** Where the connection the request goes out on was opened. */
    url: string
  }): { statement: string; signature: string } | null {
    if (!isToken(parts.gatewayId, GATEWAY_ID_MAX) || !isToken(parts.nonce, NONCE_MAX)) return null
    if (!/^[0-9a-f]{64}$/.test(parts.paramsHash)) return null
    if (!/^[0-9a-f]{64}$/.test(parts.secretsHash)) return null
    if (!Number.isSafeInteger(parts.expiresAt)) return null
    if (this.standing(parts.gatewayId, parts.url) !== 'paired') return null
    const key = this.load(false)
    const info = this.info()
    if (!key || !info) return null
    try {
      const statement = JSON.stringify({
        gatewayId: parts.gatewayId,
        deviceId: info.deviceId,
        method: parts.method,
        paramsHash: parts.paramsHash,
        secretsHash: parts.secretsHash,
        nonce: parts.nonce,
        expiresAt: parts.expiresAt,
      })
      const signature = sign(
        'sha256',
        Buffer.concat([REQUEST_CONTEXT, Buffer.from(statement, 'utf8')]),
        { key: createPrivateKey(key.privateKey), dsaEncoding: 'ieee-p1363' },
      )
      return { statement, signature: base64url(signature) }
    } catch {
      return null
    }
  }

  /**
   * Record that `gatewayId`, reached at `url`, paired a key of this store:
   * the stored one, or, when `publicKey` is the one `renew` handed out, that
   * new key, which is written now in the stored key's place (the pairings
   * made with the old key go with it). False when it could not be stored,
   * the address names no host, or `publicKey` is neither key's.
   */
  remember(
    gatewayId: unknown,
    epoch: unknown,
    url: unknown,
    publicKey?: unknown,
    token?: unknown,
  ): boolean {
    if (!isToken(gatewayId, GATEWAY_ID_MAX)) return false
    const host = hostOf(url)
    if (!host) return false
    let key = this.load(true)
    if (!key) return false
    if (publicKey !== undefined) {
      if (this.pending && infoOf(this.pending)?.publicKey === publicKey) key = this.pending
      else if (infoOf(key)?.publicKey !== publicKey) return false
    }
    const previous = key.gateways[gatewayId]
    const seen = previous?.epoch ?? 0
    if (token !== undefined && (!isDeviceToken(token) || typeof url !== 'string')) return false
    if (previous?.token && (!sameEndpoint(previous.url, url) || !token)) return false
    const shown = typeof epoch === 'number' && Number.isSafeInteger(epoch) && epoch > 0 ? epoch : 0
    const stored = this.write({
      ...key,
      gateways: {
        ...key.gateways,
        [gatewayId]: {
          epoch: Math.max(seen, shown),
          host,
          ...(isDeviceToken(token) && typeof url === 'string' ? { token, url } : {}),
        },
      },
    })
    // Whichever key was paired, a new key nobody paired is of no use now.
    if (stored) this.pending = null
    return stored
  }

  /**
   * A new key for a gateway that revoked the stored one (a revoked key is
   * never paired again). Nothing is written and nothing is lost: the stored
   * key and its pairings stay until `remember` is told a gateway paired the
   * new one. A pairing that fails leaves the file as it was, and the new
   * key is gone with the app. One new key is held at a time: asking again
   * replaces it, and a pairing still under way with the earlier one is then
   * not remembered. Null without a keychain to store it under.
   */
  renew(): DeviceInfo | null {
    if (!this.load(true)) return null
    const key = generate()
    const info = key ? infoOf(key) : null
    if (!key || !info) return null
    this.pending = key
    return info
  }

  /** Forget a pairing (the gateway no longer knows this key). */
  forget(gatewayId: unknown): boolean {
    if (!isToken(gatewayId, GATEWAY_ID_MAX)) return false
    const key = this.load(false)
    if (!key || !Object.hasOwn(key.gateways, gatewayId)) return false
    const gateways = { ...key.gateways }
    delete gateways[gatewayId]
    return this.write({ ...key, gateways })
  }

  /**
   * Remember the highest epoch a paired gateway has shown. Returns the
   * remembered epoch when the gateway now shows a lower one, else null: a
   * gateway's epoch counts revocations and only goes up, so a lower one
   * means its device list was replaced by an older copy.
   */
  noteEpoch(gatewayId: unknown, epoch: unknown): number | null {
    if (!isToken(gatewayId, GATEWAY_ID_MAX)) return null
    if (typeof epoch !== 'number' || !Number.isSafeInteger(epoch) || epoch < 0) return null
    const key = this.load(false)
    const entry = key?.gateways[gatewayId]
    if (!key || !entry) return null
    if (epoch < entry.epoch) return entry.epoch
    if (epoch > entry.epoch) {
      this.write({ ...key, gateways: { ...key.gateways, [gatewayId]: { ...entry, epoch } } })
    }
    return null
  }

  private load(create: boolean): StoredKey | null {
    if (this.cached) return this.cached
    try {
      if (!this.storage.isEncryptionAvailable()) return null
    } catch {
      return null
    }
    const stored = this.read()
    if (stored) {
      this.cached = stored
      return stored
    }
    return create ? this.create() : null
  }

  private read(): StoredKey | null {
    try {
      const data: unknown = JSON.parse(this.storage.decryptString(readFileSync(this.file)))
      if (!data || typeof data !== 'object') return null
      const { privateKey, gateways } = data as Partial<StoredKey>
      if (typeof privateKey !== 'string') return null
      sec1PublicKey(privateKey)
      const known: StoredKey['gateways'] = {}
      if (gateways && typeof gateways === 'object') {
        for (const [id, entry] of Object.entries(gateways)) {
          if (!isToken(id, GATEWAY_ID_MAX)) continue
          const { epoch: rawEpoch, host } = (entry ?? {}) as { epoch?: unknown; host?: unknown }
          const epoch = Number(rawEpoch)
          known[id] = {
            epoch: Number.isSafeInteger(epoch) && epoch > 0 ? epoch : 0,
            // A pairing with no host on record signs nowhere until it is made again.
            host: typeof host === 'string' ? host : '',
            ...(isDeviceToken(entry?.token) && typeof entry?.url === 'string'
              ? { token: entry.token, url: entry.url }
              : {}),
          }
        }
      }
      return { v: 1, privateKey, gateways: known }
    } catch {
      // No file yet, or one sealed under a keychain entry that is gone.
      return null
    }
  }

  private create(): StoredKey | null {
    const key = generate()
    // A key that cannot be stored is not handed out: the gateway would pair
    // a device that the next launch cannot be.
    return key && this.write(key) ? key : null
  }

  private write(key: StoredKey): boolean {
    try {
      mkdirSync(path.dirname(this.file), { recursive: true })
      // Written whole, then renamed: a crash never leaves half a key.
      const tmp = `${this.file}.tmp`
      writeFileSync(tmp, this.storage.encryptString(JSON.stringify(key)), { mode: 0o600 })
      chmodSync(tmp, 0o600)
      renameSync(tmp, this.file)
      this.cached = key
      return true
    } catch {
      return false
    }
  }
}

/** How long one Touch ID confirmation lets the device key sign connections. */
export const CONNECT_CONFIRM_TTL_MS = 12 * 60 * 60 * 1000

export interface ConnectGateDeps {
  /** Whether Touch ID can be asked for right now. */
  available(): boolean
  /** One Touch ID prompt; resolves true only for a fingerprint that matched. */
  confirm(): Promise<boolean>
  now(): number
}

/**
 * The lost-Mac mitigation for the device key: someone who has the unlocked
 * machine still needs the owner's fingerprint before the key signs a
 * connection, once per `CONNECT_CONFIRM_TTL_MS` and once per launch.
 *
 * A Mac with no usable sensor (no Touch ID, lid closed on a desk) signs
 * without asking: there is nothing to ask with, and refusing would lock the
 * owner out of their own gateway. A prompt that is there and is dismissed
 * or fails signs nothing.
 */
export class ConnectGate {
  private confirmedAt: number | null = null
  private asking: Promise<boolean> | null = null

  constructor(private readonly deps: ConnectGateDeps) {}

  async allow(): Promise<boolean> {
    const now = this.deps.now()
    if (this.confirmedAt !== null && now - this.confirmedAt < CONNECT_CONFIRM_TTL_MS) return true
    if (!this.deps.available()) return true
    // Reconnects can overlap; they share one sheet.
    this.asking ??= this.deps
      .confirm()
      .catch(() => false)
      .finally(() => {
        this.asking = null
      })
    const ok = await this.asking
    if (ok) this.confirmedAt = this.deps.now()
    return ok
  }
}
