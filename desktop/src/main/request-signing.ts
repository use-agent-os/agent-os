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

/** Printable ASCII only: nothing a request carries can reorder or hide a line. */
const text = (value: unknown, max = 200): string => {
  if (typeof value !== 'string') return ''
  const clean = value.replace(/[^\x20-\x7e]/g, '?')
  return clean.length <= max ? clean : `${clean.slice(0, max)}… (${clean.length - max} more)`
}

const ADDRESS = /^0x[0-9a-fA-F]{40}$/

/**
 * An address, whole. Never shortened: the first and last characters of an
 * address are what a look-alike is made to match.
 */
function addr(value: unknown): string {
  if (typeof value === 'string' && ADDRESS.test(value)) return value.toLowerCase()
  return text(value, 80) || '?'
}

function usd(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null
  return `$${value.toLocaleString('en-US', { maximumFractionDigits: 2 })}`
}

const num = (value: unknown): string | null =>
  typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('en-US', { maximumFractionDigits: 6 })
    : null

/** A chain id as the number it is: no grouping, so 8453 is not read as 8.453. */
const chain = (value: unknown): string =>
  typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? String(value) : '?'

const raw = (value: unknown): string => text(value, 80) || '?'

function every(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return null
  const units: [number, string][] = [
    [604800, 'week'],
    [86400, 'day'],
    [3600, 'hour'],
    [60, 'minute'],
  ]
  for (const [size, name] of units) {
    if (value >= size && value % size === 0) {
      const n = value / size
      return `${value} s (${n} ${name}${n === 1 ? '' : 's'})`
    }
  }
  return `${value} s`
}

/** A time the gateway stores in seconds or milliseconds, as UTC. */
function when(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return null
  const date = new Date(value > 1e11 ? value : value * 1000)
  return Number.isNaN(date.getTime()) ? null : date.toISOString().replace('.000Z', 'Z')
}

/** JSON of a value for one line, ASCII, bounded. */
function shown(value: unknown, max = 300): string {
  let json: string
  try {
    json = JSON.stringify(value) ?? 'null'
  } catch {
    json = '?'
  }
  return text(json, max)
}

/** The words of the Touch ID sheet, and every term the signature covers. */
export interface SignTerms {
  /** One sentence, for the Touch ID sheet. */
  reason: string
  /** The terms, one per line, for the confirmation main draws. Nothing is shortened. */
  lines: string[]
}

/** The most lines a confirmation shows; terms that need more are not signed. */
const MAX_LINES = 60
const MAX_LEGS = 40

type Row = Record<string, unknown>

function pct(value: unknown): string | null {
  const n = num(value)
  return n === null ? null : `${n}%`
}

/** Every term of one order leg an approval agrees to (`trading/binding.py: leg_terms`). */
function legLines(leg: Row): string[] {
  const kind = text(leg.kind, 24) || 'order'
  const lines: string[] = []
  const wallet = addr(leg.wallet)
  const worth = usd(leg.valueUsd)
  lines.push(`Kind: ${kind}${leg.orderId ? ` (${text(leg.orderId, 64)})` : ''}`)
  lines.push(`Wallet: ${wallet}`)
  lines.push(`Chain: ${chain(leg.chainId)}`)
  if (kind === 'revoke') {
    lines.push(`Token: ${addr(leg.tokenIn)}`)
    lines.push(`Spender losing its allowance: ${addr(leg.recipient)}`)
  } else if (kind === 'send') {
    lines.push(`Token: ${addr(leg.tokenIn)}`)
    lines.push(`Amount: ${raw(leg.amountRaw)} base units${worth ? ` (about ${worth})` : ''}`)
    lines.push(`To: ${addr(leg.recipient)}`)
  } else {
    lines.push(`Pay with: ${addr(leg.tokenIn)}`)
    if (leg.tokenOut) lines.push(`Receive: ${addr(leg.tokenOut)}`)
    lines.push(`Amount: ${raw(leg.amountRaw)} base units${worth ? ` (about ${worth})` : ''}`)
    const slippage = pct(leg.slippagePct)
    lines.push(slippage ? `Slippage: up to ${slippage}` : 'Slippage: not set')
    lines.push(
      leg.minOutRaw
        ? `Receive at least: ${raw(leg.minOutRaw)} base units`
        : 'Receive at least: not set',
    )
    if (leg.recipient && addr(leg.recipient) !== wallet) {
      lines.push(`RECEIVED BY ANOTHER ADDRESS, not the paying wallet: ${addr(leg.recipient)}`)
    }
  }
  if (!worth) lines.push('Dollar value: not priced')
  if (leg.provider) lines.push(`Through: ${text(leg.provider, 40)}`)
  if (leg.initiator) lines.push(`Proposed by: ${text(leg.initiator, 40)}`)
  const until = when(leg.expiresAt)
  if (until) lines.push(`Approval open until: ${until}`)
  if (leg.note) lines.push(`Note: ${text(leg.note, 240)}`)
  // A bridge or a liquidity order keeps its terms in its plan: shown as it is.
  if (kind !== 'swap' && kind !== 'send' && kind !== 'revoke' && leg.plan != null) {
    lines.push(`Plan: ${shown(leg.plan, 1500)}`)
  }
  return lines
}

/** One leg of a batch on one line: what, how much, from where, to whom. */
function legLine(leg: Row, index: number): string {
  const kind = text(leg.kind, 24) || 'order'
  const worth = usd(leg.valueUsd)
  const parts = [`${index + 1}. ${kind} ${raw(leg.amountRaw)} of ${addr(leg.tokenIn)}`]
  if (kind !== 'send' && kind !== 'revoke' && leg.tokenOut) parts.push(`for ${addr(leg.tokenOut)}`)
  if (leg.recipient) parts.push(`to ${addr(leg.recipient)}`)
  parts.push(`from ${addr(leg.wallet)} on chain ${chain(leg.chainId)}`)
  parts.push(worth ? `(about ${worth})` : '(not priced)')
  if (kind !== 'send' && kind !== 'revoke') {
    parts.push(`slippage ${pct(leg.slippagePct) ?? 'not set'}, at least ${raw(leg.minOutRaw)}`)
  }
  return parts.join(' ')
}

function describeOrders(canonical: Row): SignTerms | null {
  const legs = canonical.legs
  if (!Array.isArray(legs) || legs.length === 0 || legs.length > MAX_LEGS) return null
  const rows = legs.filter((l): l is Row => !!l && typeof l === 'object' && !Array.isArray(l))
  if (rows.length !== legs.length) return null
  const leg = rows[0]
  if (rows.length === 1 && leg) {
    const kind = text(leg.kind, 24) || 'order'
    const worth = usd(leg.valueUsd)
    const amount = worth ? `of about ${worth}` : `of ${raw(leg.amountRaw)} base units`
    return {
      reason: `approve the ${kind} ${amount} on chain ${chain(leg.chainId)} shown before this`,
      lines: ['Approve this order:', ...legLines(leg)],
    }
  }
  let total = 0
  let priced = true
  for (const row of rows) {
    if (typeof row.valueUsd === 'number' && Number.isFinite(row.valueUsd)) total += row.valueUsd
    else priced = false
  }
  const worth = priced ? `worth about ${usd(total)}` : 'some without a dollar price'
  return {
    reason: `approve the ${rows.length} orders shown before this, ${worth}`,
    lines: [
      `Approve ${rows.length} orders, all at once (${worth}):`,
      ...rows.map((row, index) => legLine(row, index)),
    ],
  }
}

/** `rows` of a standing canonical: each row a list of `[field, value]` pairs. */
function standingRows(canonical: Row): Row[] | null {
  const rows = canonical.rows
  if (!Array.isArray(rows) || rows.length === 0) return null
  const out: Row[] = []
  for (const row of rows) {
    if (!Array.isArray(row)) return null
    const fields: Row = Object.create(null)
    for (const pair of row) {
      if (!Array.isArray(pair) || pair.length !== 2 || typeof pair[0] !== 'string') return null
      fields[pair[0]] = pair[1]
    }
    out.push(fields)
  }
  return out
}

function triggerSize(row: Row): string {
  const dollars = usd(row.amount_usd)
  if (dollars) return dollars
  const share = num(row.amount_pct)
  if (share) return `${share}% of the holding`
  return `${raw(row.amount_raw)} base units`
}

function triggerAt(row: Row): string {
  const price = usd(row.price_usd)
  if (price) return `at ${price}`
  const trail = num(row.trail_pct)
  return trail ? `trailing by ${trail}%` : 'at a price not shown'
}

/** Every term of a mandate row (`trading/integrity.py: MANDATE_TERMS`). */
function mandateLines(m: Row): string[] {
  const lines = [
    `Recurring buy: ${text(m.mandate_id, 64) || '?'}${m.name ? ` "${text(m.name, 80)}"` : ''}`,
    `Wallet: ${addr(m.wallet)}`,
    `Chain: ${chain(m.chain_id)}`,
    `Pay with: ${addr(m.token_in)}`,
    `Buy: ${addr(m.token_out)}`,
    `Each run: ${usd(m.usd_per_run) ?? '$?'}`,
    `Total cap: ${usd(m.cap_usd) ?? 'NONE'}`,
    `Run limit: ${num(m.runs_max) ?? 'none'}`,
    `Every: ${every(m.every_seconds) ?? '?'}`,
    `Only below a price of: ${usd(m.max_price_usd) ?? 'any price'}`,
    `Slippage: ${pct(m.slippage_pct) ? `up to ${pct(m.slippage_pct)}` : 'not set'}`,
    `First buy: ${m.start_now ? 'right away' : 'after one period'}`,
  ]
  if (m.initiator) lines.push(`Proposed by: ${text(m.initiator, 40)}`)
  const until = when(m.expires_at)
  if (until) lines.push(`Approval open until: ${until}`)
  return lines
}

/** Every term of a trigger row (`TRIGGER_TERMS`). */
function triggerLines(t: Row): string[] {
  const lines = [
    `Trigger: ${text(t.kind, 24) || '?'}${t.direction ? `, ${text(t.direction, 16)}` : ''}` +
      ` (${text(t.trigger_id, 64) || '?'})${t.name ? ` "${text(t.name, 80)}"` : ''}`,
    `Wallet: ${addr(t.wallet)}`,
    `Chain: ${chain(t.chain_id)}`,
    `Token: ${addr(t.token)}`,
    `Against: ${addr(t.quote)}`,
    `Fires: ${triggerAt(t)}`,
    `Size: ${triggerSize(t)}`,
    `Slippage: ${pct(t.slippage_pct) ? `up to ${pct(t.slippage_pct)}` : 'not set'}`,
  ]
  const until = when(t.valid_until)
  lines.push(`Stands until: ${until ?? 'stopped'}`)
  if (t.initiator) lines.push(`Proposed by: ${text(t.initiator, 40)}`)
  return lines
}

function describeStanding(
  kind: 'mandate' | 'trigger' | 'bracket',
  canonical: Row,
): SignTerms | null {
  const rows = standingRows(canonical)
  if (!rows) return null
  if (kind === 'mandate') {
    const m = rows[0]
    if (canonical.kind !== 'mandate' || rows.length !== 1 || !m) return null
    const each = usd(m.usd_per_run) ?? '$?'
    const cap = usd(m.cap_usd)
    return {
      reason:
        `approve the recurring buy of ${each} per run` +
        (cap ? `, up to ${cap}` : ', with no total cap') +
        ` on chain ${chain(m.chain_id)} shown before this`,
      lines: ['Approve this recurring buy:', ...mandateLines(m)],
    }
  }
  if (canonical.kind !== 'trigger') return null
  if (kind === 'trigger') {
    const t = rows[0]
    if (rows.length !== 1 || !t) return null
    return {
      reason:
        `approve the ${text(t.kind, 24) || 'price'} trigger ${triggerAt(t)} ` +
        `for ${triggerSize(t)} on chain ${chain(t.chain_id)} shown before this`,
      lines: ['Approve this trigger:', ...triggerLines(t)],
    }
  }
  const [first, second] = rows
  if (rows.length !== 2 || !first || !second) return null
  return {
    reason:
      `approve the bracket ${triggerAt(first)} and ${triggerAt(second)}, ` +
      `${triggerSize(first)} on chain ${chain(first.chain_id)} shown before this`,
    lines: [
      'Approve this bracket (whichever fires first stops the other):',
      ...triggerLines(first),
      '',
      ...triggerLines(second),
    ],
  }
}

/** The leaves of a config value as `path = value` lines. */
function flatten(value: unknown, path: string, out: string[]): void {
  if (out.length > MAX_LINES) return
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Row)
    if (entries.length === 0) out.push(`${text(path, 120)} = {}`)
    for (const [key, item] of entries) flatten(item, path ? `${path}.${key}` : key, out)
    return
  }
  out.push(`${text(path, 120) || '(everything)'} = ${shown(value)}`)
}

const DEVICES_OFF =
  'THIS TURNS OFF PAIRED DEVICES: the gateway token alone is then accepted from any machine.'

function modeAt(value: unknown, keys: string[]): unknown {
  let at: unknown = value
  for (const key of keys) {
    if (!at || typeof at !== 'object' || Array.isArray(at)) return undefined
    at = (at as Row)[key]
  }
  return at
}

/**
 * A config write, setting by setting. A device signs one to turn paired
 * devices off (`config_commit.py`), so that is said in words of its own.
 */
function describeConfig(method: string, params: Row): SignTerms | null {
  const lines: string[] = []
  let off = false
  if (method === 'config.set') {
    const path = typeof params.path === 'string' ? params.path : ''
    if (!path || !Object.hasOwn(params, 'value')) return null
    flatten(params.value, path, lines)
    const rest = ['auth', 'devices', 'mode']
    const segments = path.split('.')
    if (segments.every((segment, index) => segment === rest[index])) {
      off = modeAt(params.value, rest.slice(segments.length)) !== 'required'
    }
    lines.unshift('Change these gateway settings:')
  } else if (method === 'config.patch') {
    const patch = params.patch
    if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return null
    flatten(patch, '', lines)
    const auth = (patch as Row).auth
    const devices = modeAt(patch, ['auth', 'devices'])
    const mode = modeAt(patch, ['auth', 'devices', 'mode'])
    off =
      auth === null ||
      devices === null ||
      (Object.hasOwn((devices ?? {}) as Row, 'mode') && mode !== 'required')
    lines.unshift('Change these gateway settings:')
  } else if (method === 'config.apply') {
    const config = params.config
    if (!config || typeof config !== 'object' || Array.isArray(config)) return null
    flatten(config, '', lines)
    off = modeAt(config, ['auth', 'devices', 'mode']) !== 'required'
    lines.unshift('REPLACE the whole gateway configuration with:')
  } else {
    return null
  }
  if (lines.length > MAX_LINES) return null
  if (off) lines.push('', DEVICES_OFF)
  return {
    reason: off
      ? 'turn OFF paired devices on your AgentOS gateway'
      : `change ${lines.length - 1} gateway setting${lines.length === 2 ? '' : 's'}, shown before this`,
    lines,
  }
}

const DCA_UPDATES: Readonly<Record<string, (value: unknown) => string | null>> = {
  usdPerRun: (v) => (usd(v) ? `Each run: ${usd(v)}` : null),
  capUsd: (v) => (usd(v) ? `Total cap: ${usd(v)}` : null),
  runsMax: (v) => (v === 0 ? 'Run limit: REMOVED' : num(v) ? `Run limit: ${num(v)}` : null),
  everySeconds: (v) => (every(v) ? `Every: ${every(v)}` : null),
  maxPriceUsd: (v) =>
    v === 0 ? 'Price guard: REMOVED (buys at any price)' : usd(v) ? `Only below: ${usd(v)}` : null,
  name: (v) => (typeof v === 'string' ? `Name: "${text(v, 80)}"` : null),
}

/**
 * A signed request that is not an approval, from its own params. Null for a
 * method, or params, this build has no words for: main does not put the key
 * to something it cannot say.
 */
function describeOther(method: string, params: Row): SignTerms | null {
  const used = new Set<string>()
  const id = (field: string): string => {
    used.add(field)
    return text(params[field], 80) || '?'
  }
  let terms: SignTerms | null
  switch (method) {
    case 'devices.pair.mint': {
      used.add('label')
      terms = {
        reason: 'let one more device pair with your AgentOS gateway',
        lines: [
          'Give out a pairing code: whoever enters it becomes a paired device of this gateway.',
          ...(params.label ? [`Name for the new device: "${text(params.label, 80)}"`] : []),
        ],
      }
      break
    }
    case 'trading.dca.resume':
      terms = {
        reason: `resume the recurring buy ${id('mandateId')}`,
        lines: [`Resume the recurring buy ${id('mandateId')}: it buys again on its schedule.`],
      }
      break
    case 'trading.trigger.resume':
      terms = {
        reason: `resume the trigger ${id('triggerId')}`,
        lines: [`Resume the trigger ${id('triggerId')}: it can fire again.`],
      }
      break
    case 'trading.bracket.resume':
      terms = {
        reason: `resume the bracket ${id('bracketId')}`,
        lines: [`Resume the bracket ${id('bracketId')}: it can fire again.`],
      }
      break
    case 'trading.dca.update': {
      const changes: string[] = []
      for (const [key, say] of Object.entries(DCA_UPDATES)) {
        if (params[key] === undefined || params[key] === null) continue
        used.add(key)
        const line = say(params[key])
        if (!line) return null
        changes.push(line)
      }
      if (changes.length === 0) return null
      terms = {
        reason: `change the terms of the recurring buy ${id('mandateId')}, shown before this`,
        lines: [`Change the recurring buy ${id('mandateId')} to:`, ...changes],
      }
      break
    }
    case 'wallet.export': {
      used.add('format')
      const what = params.format === 'privateKey' ? 'PRIVATE KEY' : 'keystore'
      used.add('address')
      terms = {
        reason: `export the ${what.toLowerCase()} of a wallet, shown before this`,
        lines: [`Export the ${what} of wallet ${addr(params.address)}.`],
      }
      break
    }
    case 'wallet.exportBatch': {
      // The gateway hands out the batch it made a moment ago, by its id; the
      // request names no wallet.
      const batch = id('batchId')
      used.add('touchId')
      terms = {
        reason: 'export the private keys of the wallets just created',
        lines: [
          `Export the PRIVATE KEYS and recovery phrases of every wallet in the batch just created (${batch}).`,
        ],
      }
      break
    }
    case 'config.set':
    case 'config.patch':
    case 'config.apply':
      return describeConfig(method, params)
    default:
      return null
  }
  // Whatever else the request carries is signed too, so it is shown too.
  const extra = Object.keys(params).filter((key) => !used.has(key))
  if (extra.length) {
    terms.lines.push('Also in the request:')
    for (const key of extra) terms.lines.push(`${text(key, 60)} = ${shown(params[key])}`)
  }
  return terms
}

/**
 * What one request does, in main's words, or why it will not be signed.
 * `mismatch`: an approval whose canonical text is missing, does not hash to
 * the digest in the params, or is not of the shape its method approves.
 * `unsupported`: a method, or terms, this build cannot put into words.
 */
export function describeSignRequest(
  input: SignRequestInput,
): ({ ok: true } & SignTerms) | { ok: false; reason: Refusal } {
  const params = parseObject(input.paramsText)
  if (!params) return { ok: false, reason: 'invalid' }
  for (const key of Object.keys(params)) {
    if (SECRET_PARAMS.has(key)) return { ok: false, reason: 'invalid' }
  }
  const approval = Object.hasOwn(APPROVALS, input.method) ? APPROVALS[input.method] : null
  let terms: SignTerms | null
  if (!approval) {
    terms = describeOther(input.method, params)
    if (!terms) return { ok: false, reason: 'unsupported' }
  } else {
    const digest = typeof params.approvalDigest === 'string' ? params.approvalDigest : ''
    if (!digest || !input.canonical) return { ok: false, reason: 'mismatch' }
    if (sha256Hex(input.canonical) !== digest.toLowerCase())
      return { ok: false, reason: 'mismatch' }
    const canonical = parseObject(input.canonical)
    if (!canonical) return { ok: false, reason: 'mismatch' }
    terms = approval === 'order' ? describeOrders(canonical) : describeStanding(approval, canonical)
    // Terms this build cannot read are not approved blind.
    if (!terms) return { ok: false, reason: 'mismatch' }
  }
  if (terms.lines.length > MAX_LINES) return { ok: false, reason: 'unsupported' }
  return { ok: true, reason: clamp(terms.reason), lines: terms.lines }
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
    input: Pick<SignRequestInput, 'gatewayId' | 'method' | 'nonce' | 'expiresAt'> & {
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
  })
  return signed ? { ok: true, ...signed } : { ok: false, reason: 'failed' }
}
