import { createHash } from 'node:crypto'
import { AUTH_REASON_MAX, type AuthResult } from '@shared/app'
import type { DeviceSignResult } from '@shared/device'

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

/** Never part of what is signed; the renderer sends them beside it. */
export const SECRET_PARAMS: ReadonlySet<string> = new Set([
  'password',
  'newPassword',
  'privateKey',
  'privateKeys',
  'keystoreJson',
  'keystorePassword',
])

/** Approvals: the params carry the digest of the terms being agreed to. */
const APPROVALS: Readonly<Record<string, 'order' | 'mandate' | 'trigger' | 'bracket'>> = {
  'trading.orders.approve': 'order',
  'trading.dca.approve': 'mandate',
  'trading.trigger.approve': 'trigger',
  'trading.bracket.approve': 'bracket',
}

const METHOD = /^[a-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*){1,4}$/
const TOKEN = /^[\x21-\x7e]{1,256}$/
const TEXT_MAX = 256 * 1024
/** A challenge lives 120 s on the gateway; anything far past that is not one. */
const EXPIRY_MAX_MS = 10 * 60 * 1000

export interface SignRequestInput {
  gatewayId: string
  method: string
  paramsText: string
  nonce: string
  expiresAt: number
  canonical: string | null
}

type Refusal = Extract<DeviceSignResult, { ok: false }>['reason']

export function parseSignRequest(raw: unknown, now: number): SignRequestInput | null {
  if (!raw || typeof raw !== 'object') return null
  const { gatewayId, method, paramsText, nonce, expiresAt, canonical } = raw as Record<
    string,
    unknown
  >
  if (typeof gatewayId !== 'string' || !TOKEN.test(gatewayId) || gatewayId.length > 128) return null
  if (typeof method !== 'string' || method.length > 80 || !METHOD.test(method)) return null
  if (typeof paramsText !== 'string' || paramsText.length > TEXT_MAX) return null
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

const text = (value: unknown): string =>
  typeof value === 'string' ? value.replace(/[^\x20-\x7e]/g, '?') : ''

function short(value: unknown): string {
  const s = text(value)
  return s.length > 14 ? `${s.slice(0, 6)}…${s.slice(-4)}` : s
}

function usd(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null
  return `$${value.toLocaleString('en-US', { maximumFractionDigits: 2 })}`
}

const num = (value: unknown): string | null =>
  typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('en-US', { maximumFractionDigits: 6 })
    : null

function describeOrders(canonical: Record<string, unknown>): string | null {
  const legs = canonical.legs
  if (!Array.isArray(legs) || legs.length === 0) return null
  const rows = legs.filter((l): l is Record<string, unknown> => !!l && typeof l === 'object')
  if (rows.length !== legs.length) return null
  const leg = rows[0]
  if (rows.length === 1 && leg) {
    const kind = text(leg.kind) || 'order'
    const worth = usd(leg.valueUsd)
    const amount = worth ? `of about ${worth}` : `of ${text(leg.amountRaw) || '?'} base units`
    const where = `on chain ${num(leg.chainId) ?? '?'}`
    const to = kind === 'send' && leg.recipient ? ` to ${short(leg.recipient)}` : ''
    const pair =
      kind === 'send' || !leg.tokenOut
        ? ` (${short(leg.tokenIn)})`
        : ` (${short(leg.tokenIn)} → ${short(leg.tokenOut)})`
    return `approve a ${kind} ${amount}${to} ${where}${pair}`
  }
  let total = 0
  let priced = true
  for (const leg of rows) {
    if (typeof leg.valueUsd === 'number' && Number.isFinite(leg.valueUsd)) total += leg.valueUsd
    else priced = false
  }
  const worth = priced ? `worth about ${usd(total)}` : 'some without a dollar price'
  return `approve ${rows.length} orders at once, ${worth}`
}

/** `rows` of a standing canonical: each row a list of `[field, value]` pairs. */
function standingRows(canonical: Record<string, unknown>): Record<string, unknown>[] | null {
  const rows = canonical.rows
  if (!Array.isArray(rows) || rows.length === 0) return null
  const out: Record<string, unknown>[] = []
  for (const row of rows) {
    if (!Array.isArray(row)) return null
    const fields: Record<string, unknown> = Object.create(null)
    for (const pair of row) {
      if (!Array.isArray(pair) || pair.length !== 2 || typeof pair[0] !== 'string') return null
      fields[pair[0]] = pair[1]
    }
    out.push(fields)
  }
  return out
}

function triggerSize(row: Record<string, unknown>): string {
  const dollars = usd(row.amount_usd)
  if (dollars) return dollars
  const pct = num(row.amount_pct)
  if (pct) return `${pct}% of the holding`
  return `${text(row.amount_raw) || '?'} base units`
}

function triggerAt(row: Record<string, unknown>): string {
  const price = usd(row.price_usd)
  if (price) return `at ${price}`
  const trail = num(row.trail_pct)
  return trail ? `trailing by ${trail}%` : 'at a price not shown'
}

function describeStanding(
  kind: 'mandate' | 'trigger' | 'bracket',
  canonical: Record<string, unknown>,
): string | null {
  const rows = standingRows(canonical)
  if (!rows) return null
  if (kind === 'mandate') {
    const m = rows[0]
    if (canonical.kind !== 'mandate' || rows.length !== 1 || !m) return null
    const each = usd(m.usd_per_run) ?? '$?'
    const cap = usd(m.cap_usd)
    const every = num(m.every_seconds)
    return (
      `approve a recurring buy of ${each} per run` +
      (cap ? `, up to ${cap}` : ', with no total cap') +
      (every ? `, every ${every} s` : '') +
      ` on chain ${num(m.chain_id) ?? '?'}`
    )
  }
  if (canonical.kind !== 'trigger') return null
  if (kind === 'trigger') {
    const t = rows[0]
    if (rows.length !== 1 || !t) return null
    return (
      `approve a ${text(t.kind) || 'price'} trigger ${triggerAt(t)} ` +
      `for ${triggerSize(t)} of ${short(t.token)} on chain ${num(t.chain_id) ?? '?'}`
    )
  }
  const [first, second] = rows
  if (rows.length !== 2 || !first || !second) return null
  return (
    `approve a bracket on ${short(first.token)}: ${triggerAt(first)} and ${triggerAt(second)}, ` +
    `${triggerSize(first)} on chain ${num(first.chain_id) ?? '?'}`
  )
}

/** What a signed request that is not an approval does, in the sheet's words. */
function describeOther(method: string, params: Record<string, unknown>): string {
  const id = (field: string): string => short(params[field]) || '?'
  switch (method) {
    case 'devices.pair.mint':
      return 'let one more device pair with your AgentOS gateway'
    case 'trading.dca.resume':
      return `resume the recurring buy ${id('mandateId')}`
    case 'trading.dca.update':
      return `change the terms of the recurring buy ${id('mandateId')}`
    case 'trading.trigger.resume':
      return `resume the trigger ${id('triggerId')}`
    case 'trading.bracket.resume':
      return `resume the bracket ${id('bracketId')}`
    case 'wallet.export':
      return `export the ${params.format === 'privateKey' ? 'private key' : 'keystore'} of wallet ${id('address')}`
    case 'wallet.exportBatch': {
      const n = Array.isArray(params.addresses) ? params.addresses.length : 0
      return n ? `export the keys of ${n} wallets` : 'export wallet keys'
    }
    default:
      return `confirm ${method} on your AgentOS gateway`
  }
}

/**
 * The Touch ID sheet's words for one request, or why it will not be signed.
 * `mismatch`: an approval whose canonical text is missing or does not hash
 * to the digest in the params.
 */
export function describeSignRequest(
  input: SignRequestInput,
): { ok: true; reason: string } | { ok: false; reason: Refusal } {
  const params = parseObject(input.paramsText)
  if (!params) return { ok: false, reason: 'invalid' }
  for (const key of Object.keys(params)) {
    if (SECRET_PARAMS.has(key)) return { ok: false, reason: 'invalid' }
  }
  const approval = Object.hasOwn(APPROVALS, input.method) ? APPROVALS[input.method] : null
  if (!approval) return { ok: true, reason: clamp(describeOther(input.method, params)) }
  const digest = typeof params.approvalDigest === 'string' ? params.approvalDigest : ''
  if (!digest || !input.canonical) return { ok: false, reason: 'mismatch' }
  if (sha256Hex(input.canonical) !== digest.toLowerCase()) return { ok: false, reason: 'mismatch' }
  const canonical = parseObject(input.canonical)
  if (!canonical) return { ok: false, reason: 'mismatch' }
  const words =
    approval === 'order' ? describeOrders(canonical) : describeStanding(approval, canonical)
  // Terms this build cannot read are not approved blind.
  if (!words) return { ok: false, reason: 'mismatch' }
  return { ok: true, reason: clamp(words) }
}

export interface SignRequestDeps {
  isPaired(gatewayId: string): boolean
  /** Whether Touch ID can be asked for right now. */
  available(): boolean
  authenticate(reason: string): Promise<AuthResult>
  sign(
    input: Pick<SignRequestInput, 'gatewayId' | 'method' | 'nonce' | 'expiresAt'> & {
      paramsHash: string
    },
  ): { statement: string; signature: string } | null
  now(): number
}

/**
 * One signed request: checked, described, confirmed with Touch ID, signed.
 *
 * Every request is confirmed, whatever Settings › Security says: the
 * signature is what the gateway takes as the owner's yes. A Mac with no
 * usable sensor signs without asking (as it does for a connection,
 * `ConnectGate`): there is nothing to ask with.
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
  if (deps.available()) {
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
  })
  return signed ? { ok: true, ...signed } : { ok: false, reason: 'failed' }
}
