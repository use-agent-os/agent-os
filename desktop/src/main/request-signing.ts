import { createHash } from 'node:crypto'
import { AUTH_REASON_MAX, type AuthResult } from '@shared/app'
import type { DeviceSignResult } from '@shared/device'
// The one file main takes from the web console's source: it imports nothing,
// so it is bundled as it is (see its header).
import {
  describeRequest,
  isApproval,
  SECRET_PARAM_NAMES,
  type SignTerms,
} from '../../../frontend/src/lib/sign-terms'

export type { SignTerms }

/**
 * What stands between the renderer and a request signed by this Mac's device
 * key (`gateway/signed_requests.py`).
 *
 * The renderer asks; main decides what is being asked. It hashes the params
 * itself, builds the statement itself, and writes the words of the Touch ID
 * sheet itself from what will be signed, never from text the renderer
 * hands over. For an approval those words come from the approval's canonical
 * text, and only after its SHA-256 equals the digest inside the params: the
 * sheet shows the terms the signature binds to.
 */

/** Never inside the signed params; the renderer sends them beside, under `secretsHash`. */
export const SECRET_PARAMS: ReadonlySet<string> = new Set(SECRET_PARAM_NAMES)

const METHOD = /^[a-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*){1,4}$/
const TOKEN = /^[\x21-\x7e]{1,256}$/
const TEXT_MAX = 256 * 1024
const HASH = /^[0-9a-f]{64}$/
/** A challenge lives 120 s on the gateway; anything far past that is not one. */
const EXPIRY_MAX_MS = 10 * 60 * 1000

export interface SignRequestInput {
  gatewayId: string
  method: string
  paramsText: string
  secretsHash: string
  nonce: string
  expiresAt: number
  canonical: string | null
}

type Refusal = Extract<DeviceSignResult, { ok: false }>['reason']

export function parseSignRequest(raw: unknown, now: number): SignRequestInput | null {
  if (!raw || typeof raw !== 'object') return null
  const { gatewayId, method, paramsText, secretsHash, nonce, expiresAt, canonical } = raw as Record<
    string,
    unknown
  >
  if (typeof gatewayId !== 'string' || !TOKEN.test(gatewayId) || gatewayId.length > 128) return null
  if (typeof method !== 'string' || method.length > 80 || !METHOD.test(method)) return null
  if (typeof paramsText !== 'string' || paramsText.length > TEXT_MAX) return null
  if (typeof secretsHash !== 'string' || !HASH.test(secretsHash)) return null
  if (typeof nonce !== 'string' || !TOKEN.test(nonce)) return null
  if (typeof expiresAt !== 'number' || !Number.isSafeInteger(expiresAt)) return null
  if (expiresAt <= now || expiresAt > now + EXPIRY_MAX_MS) return null
  if (canonical !== undefined && canonical !== null) {
    if (typeof canonical !== 'string' || canonical.length > TEXT_MAX) return null
  }
  return {
    gatewayId,
    method,
    paramsText,
    secretsHash,
    nonce,
    expiresAt,
    canonical: typeof canonical === 'string' ? canonical : null,
  }
}

function parseObject(text: string): Record<string, unknown> | null {
  try {
    const value: unknown = JSON.parse(text)
    return value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null
  } catch {
    return null
  }
}

const sha256Hex = (text: string): string => createHash('sha256').update(text, 'utf8').digest('hex')

function clamp(reason: string): string {
  const clean = reason.replace(/\s+/g, ' ').trim()
  return clean.length <= AUTH_REASON_MAX ? clean : `${clean.slice(0, AUTH_REASON_MAX - 1)}…`
}

/**
 * What one request does, in main's words, or why it will not be signed.
 * `mismatch`: an approval whose canonical text is missing, does not hash to
 * the digest in the params, or is not of the shape its method approves.
 * `unsupported`: a method, or terms, this build cannot put into words.
 * The words themselves are the shared `sign-terms`, which the web console's
 * sheet reads too.
 */
export function describeSignRequest(
  input: SignRequestInput,
): ({ ok: true } & SignTerms) | { ok: false; reason: Refusal } {
  const params = parseObject(input.paramsText)
  if (!params) return { ok: false, reason: 'invalid' }
  let canonical: Record<string, unknown> | null = null
  if (isApproval(input.method)) {
    const digest = typeof params.approvalDigest === 'string' ? params.approvalDigest : ''
    if (!digest || !input.canonical) return { ok: false, reason: 'mismatch' }
    if (sha256Hex(input.canonical) !== digest.toLowerCase())
      return { ok: false, reason: 'mismatch' }
    canonical = parseObject(input.canonical)
    if (!canonical) return { ok: false, reason: 'mismatch' }
  }
  const described = describeRequest(input.method, params, canonical)
  if (!described.ok) return described
  return { ok: true, reason: clamp(described.reason), lines: described.lines }
}

export interface SignRequestDeps {
  isPaired(gatewayId: string): boolean
  /** Whether Touch ID can be asked for right now. */
  available(): boolean
  /**
   * The confirmation main draws itself, with every term: true only for an
   * explicit yes. `touchId` says whether the Touch ID sheet follows.
   */
  confirm(terms: SignTerms & { method: string; touchId: boolean }): Promise<boolean>
  authenticate(reason: string): Promise<AuthResult>
  sign(
    input: Pick<
      SignRequestInput,
      'gatewayId' | 'method' | 'secretsHash' | 'nonce' | 'expiresAt'
    > & {
      paramsHash: string
    },
  ): { statement: string; signature: string } | null
  now(): number
}

/**
 * One signed request: checked, described, confirmed, signed.
 *
 * Every request is confirmed twice over, whatever Settings › Security says,
 * because the signature is what the gateway takes as the owner's yes:
 * first a dialog drawn here, in main, that spells out every term the
 * signature covers (whole addresses, each leg, slippage and floor), then
 * Touch ID. The dialog is what shows the terms: the Touch ID sheet has room
 * for a sentence. On a Mac with no usable sensor the dialog is the whole
 * confirmation, and it is never skipped. A dialog that is refused or closed
 * is `declined`, not a mismatch: nothing was wrong with the request.
 */
export async function signDeviceRequest(
  deps: SignRequestDeps,
  raw: unknown,
): Promise<DeviceSignResult> {
  const input = parseSignRequest(raw, deps.now())
  if (!input) return { ok: false, reason: 'invalid' }
  if (!deps.isPaired(input.gatewayId)) return { ok: false, reason: 'not_paired' }
  const described = describeSignRequest(input)
  if (!described.ok) return described
  const touchId = deps.available()
  let agreed = false
  try {
    agreed = await deps.confirm({
      method: input.method,
      reason: described.reason,
      lines: described.lines,
      touchId,
    })
  } catch {
    agreed = false
  }
  if (agreed !== true) return { ok: false, reason: 'declined' }
  if (touchId) {
    let result: AuthResult
    try {
      result = await deps.authenticate(described.reason)
    } catch {
      result = { ok: false, reason: 'failed' }
    }
    if (!result.ok) return { ok: false, reason: result.reason }
  }
  if (input.expiresAt <= deps.now()) return { ok: false, reason: 'expired' }
  const signed = deps.sign({
    gatewayId: input.gatewayId,
    method: input.method,
    nonce: input.nonce,
    expiresAt: input.expiresAt,
    paramsHash: sha256Hex(input.paramsText),
    secretsHash: input.secretsHash,
  })
  return signed ? { ok: true, ...signed } : { ok: false, reason: 'failed' }
}
