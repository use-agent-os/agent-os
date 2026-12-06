/**
 * What a signed request says, in words: every term the signature covers.
 *
 * A paired device signs a statement that names a method and the hash of its
 * params (`gateway/signed_requests.py`). A hash is not something a person
 * can agree to, so before the key is asked, the surface that holds it shows
 * the terms: the desktop app in a dialog its main process draws
 * (`desktop/src/main/request-signing.ts`), the web console in its sheet
 * (`lib/passkey-request.ts`). Both read them from here, so the two can never
 * describe one request differently.
 *
 * This file imports nothing and touches nothing but its arguments: the
 * desktop's main process bundles it as it is. The caller hashes; for an
 * approval it hands in the canonical text only after checking that its
 * SHA-256 is the digest inside the params.
 */

/** Never part of what is signed: sent beside it (`signed_requests.SECRET_PARAMS`). */
export const SECRET_PARAM_NAMES = [
  'password',
  'newPassword',
  'privateKey',
  'privateKeys',
  'keystoreJson',
  'keystorePassword',
] as const

/**
 * Per method: top-level params that are a secret in that method alone
 * (`signed_requests.METHOD_SECRET_PARAMS`). The value of an environment
 * variable is an API key or a password as often as not.
 */
export const METHOD_SECRET_PARAM_NAMES: Readonly<Record<string, readonly string[]>> = {
  'env.set': ['value'],
}

/** Every top-level param of `method` that is sent beside the signature, never inside it. */
export function secretParamNames(method: string): readonly string[] {
  const own = Object.hasOwn(METHOD_SECRET_PARAM_NAMES, method)
    ? METHOD_SECRET_PARAM_NAMES[method]!
    : []
  return [...SECRET_PARAM_NAMES, ...own]
}

/**
 * Answers to an approval prompt (a command an agent wants to run, a plugin's
 * permissions). Signed on a paired browser, and like an approval they name
 * the digest of what was asked (`approval_events.approval_terms`).
 */
const PROMPT_ANSWERS: ReadonlySet<string> = new Set([
  'exec.approval.resolve',
  'plugin.approval.resolve',
])

/** Whether `method` answers an approval prompt. */
export function isPromptAnswer(method: string): boolean {
  return PROMPT_ANSWERS.has(method)
}

type Approved = 'order' | 'mandate' | 'trigger' | 'bracket'

/** Approvals: the params carry the digest of the terms being agreed to. */
const APPROVALS: Readonly<Record<string, Approved>> = {
  'trading.orders.approve': 'order',
  'trading.dca.approve': 'mandate',
  'trading.trigger.approve': 'trigger',
  'trading.bracket.approve': 'bracket',
}

/** The param that names what an approval approves. */
const APPROVAL_ID: Readonly<Record<Approved, string>> = {
  order: 'orderId',
  mandate: 'mandateId',
  trigger: 'triggerId',
  bracket: 'bracketId',
}

/** Whether `method` approves terms held on the gateway, named by a digest. */
export function isApproval(method: string): boolean {
  return Object.hasOwn(APPROVALS, method) || PROMPT_ANSWERS.has(method)
}

/**
 * Set when a term had to be shortened to fit. A request with a shortened
 * term is not described, and so not signed: what was left out is signed
 * too. Reset by `describeRequest`, which runs start to finish in one turn.
 */
let cut = false

/** Printable ASCII, the rest as `\uXXXX`: nothing can reorder or hide a line, or pass for another. */
function ascii(value: string): string {
  return value.replace(/[^\x20-\x7e]|\\/g, (c) =>
    c === '\\' ? '\\\\' : `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`,
  )
}

/**
 * JSON text in printable ASCII. JSON has already escaped every backslash and
 * control character, so only what is outside ASCII is left to spell out.
 */
const jsonAscii = (json: string): string =>
  json.replace(/[^\x20-\x7e]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`)

/**
 * Any value as one line of JSON, whole, in printable ASCII: a string keeps
 * its quotes and escapes, so "5" and 5, "null" and null, or a string with a
 * line break in it never look like something else.
 */
export function printable(value: unknown): string {
  let json: string | undefined
  try {
    json = JSON.stringify(value)
  } catch {
    json = undefined
  }
  return jsonAscii(json ?? 'null')
}

/** A term, whole. One longer than `max` marks the request as not describable. */
const text = (value: unknown, max = 200): string => {
  if (typeof value !== 'string') return ''
  const clean = ascii(value)
  if (clean.length <= max) return clean
  cut = true
  return `${clean.slice(0, max)}… (${clean.length - max} more)`
}

/**
 * Free text that is not a term of the deal (an order's note): the one thing
 * shown shortened, because nothing the engine does depends on it.
 */
const remark = (value: unknown, max = 240): string => {
  if (typeof value !== 'string') return ''
  const clean = ascii(value)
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

/**
 * A number as the gateway will read it back: every digit, in plain decimal.
 * `String` gives the shortest decimal that names exactly this number; an
 * exponent is written out (1e-7 is 0.0000001) and nothing is rounded, so two
 * prices that differ never print the same. Thousands are grouped in the
 * whole part only.
 */
export function exactNumber(value: number): string {
  let digits = String(Math.abs(value))
  const exp = /^(\d)(?:\.(\d+))?e([+-])(\d+)$/.exec(digits)
  if (exp) {
    const mantissa = `${exp[1]}${exp[2] ?? ''}`
    const power = Number(exp[4])
    digits =
      exp[3] === '-' ? `0.${'0'.repeat(power - 1)}${mantissa}` : mantissa.padEnd(power + 1, '0')
  }
  const [whole = '0', fraction] = digits.split('.')
  const grouped = whole.replace(/\B(?=(\d{3})+$)/g, ',')
  const sign = value < 0 ? '-' : ''
  return `${sign}${grouped}${fraction ? `.${fraction}` : ''}`
}

/** Dollars or a price in dollars, to the last digit: $0.0149 is not $0.01. */
function usd(value: unknown): string | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null
  return `$${exactNumber(value)}`
}

/** A total this file added up itself: rounded, and always worded as "about". */
function aboutUsd(value: number): string {
  return `$${value.toLocaleString('en-US', { maximumFractionDigits: 2 })}`
}

const num = (value: unknown): string | null =>
  typeof value === 'number' && Number.isFinite(value) ? exactNumber(value) : null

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
  const json = printable(value)
  if (json.length <= max) return json
  cut = true
  return `${json.slice(0, max)}… (${json.length - max} more)`
}

/** One sentence for a system prompt, and every term the signature covers. */
export interface SignTerms {
  /** One sentence, for a prompt with room for no more (the Touch ID sheet). */
  reason: string
  /** The terms, one per line. Nothing is shortened. */
  lines: string[]
}

/**
 * The most a confirmation shows; terms that need more are not signed. Kept
 * to what a system dialog certainly fits: nobody has yet looked at a longer
 * one on a real screen.
 */
const MAX_LINES = 30
const MAX_LEGS = 8

type Row = Record<string, unknown>

function pct(value: unknown): string | null {
  const n = num(value)
  return n === null ? null : `${n}%`
}

const isRow = (value: unknown): value is Row =>
  !!value && typeof value === 'object' && !Array.isArray(value)

/** The top-level fields of a bridge plan (`trading/service.py`, where the plan is built). */
const BRIDGE_PLAN_FIELDS: ReadonlySet<string> = new Set([
  'kind',
  'via',
  'provider',
  'source',
  'route',
  'amountRaw',
  'quote',
  'approved',
  'execution',
  'fill',
])
const BRIDGE_ROUTE_FIELDS: ReadonlySet<string> = new Set([
  'asset',
  'originChainId',
  'destinationChainId',
  'tokenIn',
  'tokenOut',
])

/** The top-level fields of a liquidity plan (`trading/lp_write.py`, where the plan is built). */
const LP_PLAN_FIELDS: ReadonlySet<string> = new Set([
  'actions',
  'approvals',
  'bounds',
  'burn',
  'chain',
  'createdAtBlock',
  'expected',
  'fees',
  'gasUsd',
  'increase',
  'liquidity',
  'oneSided',
  'op',
  'pct',
  'planHash',
  'pool',
  'positionManager',
  'positionValueUsd',
  'quote',
  'range',
  'rangeDefaulted',
  'rangeSpec',
  'simulation',
  'slippagePct',
  'status',
  'token',
  'tokenId',
  'value',
  'wallet',
  'warnings',
])
const LP_POOL_FIELDS: ReadonlySet<string> = new Set([
  'feePct',
  'hook',
  'liquidity',
  'poolId',
  'poolKey',
  'sqrtPriceX96',
  'tick',
  'tickSpacing',
])
const LP_POOL_KEY_FIELDS: ReadonlySet<string> = new Set([
  'currency0',
  'currency1',
  'fee',
  'hooks',
  'tickSpacing',
])
const LP_RANGE_FIELDS: ReadonlySet<string> = new Set([
  'mcapLower',
  'mcapUpper',
  'priceLower',
  'priceUpper',
  'tickLower',
  'tickUpper',
])
const LP_APPROVAL_FIELDS: ReadonlySet<string> = new Set([
  'amountRaw',
  'needed',
  'step',
  'symbol',
  'token',
])
const LP_TOKEN_FIELDS: ReadonlySet<string> = new Set(['address', 'decimals', 'priceUsd', 'symbol'])
const LP_SIDES_FIELDS: ReadonlySet<string> = new Set(['base', 'quote', 'usd'])
const LP_AMOUNT_FIELDS: ReadonlySet<string> = new Set(['human', 'raw', 'usd'])
const LP_SIMULATION_FIELDS: ReadonlySet<string> = new Set(['gasUsed', 'method', 'ok', 'revert'])

/** The plan's op for each order kind; a plan of another op is not this order's. */
const LP_OPS: Readonly<Record<string, string>> = {
  lp_add: 'add',
  lp_remove: 'remove',
  lp_collect: 'collect',
}
const LP_MAX_WARNINGS = 6
const ZERO_ADDRESS = /^0x0{40}$/

const only = (row: Row, fields: ReadonlySet<string>): boolean =>
  Object.keys(row).every((key) => fields.has(key))

/** A whole amount in a token's smallest unit, as the engine writes it: digits only. */
const units = (value: unknown): string | null =>
  typeof value === 'string' && /^\d{1,80}$/.test(value) ? value : null

const whole = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) ? value : null

const address = (value: unknown): string | null =>
  typeof value === 'string' && ADDRESS.test(value) ? value.toLowerCase() : null

/** Both sides of a liquidity amount, in base units; null unless both are whole. */
function lpSides(value: unknown, read: (side: unknown) => unknown): [string, string] | null {
  if (!isRow(value) || !only(value, LP_SIDES_FIELDS)) return null
  const base = units(read(value.base))
  const quote = units(read(value.quote))
  return base !== null && quote !== null ? [base, quote] : null
}

const lpAmountRaw = (side: unknown): unknown =>
  isRow(side) && only(side, LP_AMOUNT_FIELDS) ? side.raw : null

/**
 * A liquidity order's plan, in words. It is several thousand characters of
 * JSON, so it is never printed: what decides where the money goes is said
 * line by line (what is done to which position, the pool by its two tokens,
 * fee and hook, the range, the most that can be spent or the least that
 * comes back, and every allowance the order grants). Null when a field is
 * missing, of another shape, or one this does not know.
 */
function lpPlanLines(kind: string, plan: unknown, wallet: unknown): string[] | null {
  if (!isRow(plan) || !only(plan, LP_PLAN_FIELDS) || plan.op !== LP_OPS[kind]) return null
  const { pool, range, simulation, quote } = plan
  const first = plan.token
  if (!isRow(pool) || !only(pool, LP_POOL_FIELDS)) return null
  const key = pool.poolKey
  if (!isRow(key) || !only(key, LP_POOL_KEY_FIELDS)) return null
  if (!isRow(range) || !only(range, LP_RANGE_FIELDS)) return null
  if (!isRow(first) || !only(first, LP_TOKEN_FIELDS)) return null
  if (!isRow(quote) || !only(quote, LP_TOKEN_FIELDS)) return null
  const owner = address(plan.wallet)
  if (!owner || owner !== address(wallet)) return null
  const base = address(first.address)
  const paired = address(quote.address)
  const currency0 = address(key.currency0)
  const currency1 = address(key.currency1)
  const hooks = address(key.hooks)
  const manager = address(plan.positionManager)
  const fee = whole(key.fee)
  const spacing = whole(key.tickSpacing)
  const lower = whole(range.tickLower)
  const upper = whole(range.tickUpper)
  const poolId = typeof pool.poolId === 'string' && /^0x[0-9a-fA-F]{64}$/.test(pool.poolId)
  if (!base || !paired || !currency0 || !currency1 || !hooks || !manager || !poolId) return null
  if (fee === null || spacing === null || lower === null || upper === null) return null
  // The two tokens the order names are the pool's two, in either order.
  const pair = [currency0, currency1]
  if (base === paired || !pair.includes(base) || !pair.includes(paired)) return null
  if (typeof plan.burn !== 'boolean' || typeof plan.increase !== 'boolean') return null

  const position =
    plan.tokenId == null ? null : typeof plan.tokenId === 'string' ? units(plan.tokenId) : null
  if (plan.tokenId != null && (position === null || position === '0')) return null
  const op = plan.op
  const lines: string[] = []
  if (op === 'add') {
    if (plan.burn || plan.increase !== (position !== null)) return null
    lines.push(
      position === null
        ? 'Liquidity: OPEN a new position'
        : `Liquidity: ADD to the position #${position}`,
    )
  } else if (op === 'remove') {
    if (position === null || plan.increase) return null
    const share = plan.pct
    if (typeof share !== 'number' || !(share > 0 && share <= 100)) return null
    if (plan.burn !== (share === 100)) return null
    lines.push(
      plan.burn
        ? `Liquidity: REMOVE ALL of the position #${position} and close it`
        : `Liquidity: REMOVE ${exactNumber(share)}% of the position #${position}`,
    )
  } else {
    if (position === null || plan.burn || plan.increase || plan.pct != null) return null
    lines.push(`Liquidity: COLLECT the fees of the position #${position}`)
  }

  lines.push(`Pool token 0: ${currency0}`)
  lines.push(`Pool token 1: ${currency1}`)
  const label = text(pool.feePct, 20)
  lines.push(
    `Pool fee: ${exactNumber(fee)}${label ? ` (${label})` : ''}, tick spacing ${exactNumber(spacing)}`,
  )
  lines.push(
    ZERO_ADDRESS.test(hooks)
      ? 'Pool hook: none'
      : `POOL HOOK, a contract that runs on every change to this pool: ${hooks}`,
  )
  lines.push(`Pool id: ${String(pool.poolId).toLowerCase()}`)
  let asked = ''
  if (plan.rangeSpec != null) {
    if (typeof plan.rangeSpec !== 'string' || text(plan.rangeSpec, 60) !== plan.rangeSpec)
      return null
    asked =
      plan.rangeDefaulted === true
        ? ` (the gateway's default, ${plan.rangeSpec})`
        : ` (asked as ${plan.rangeSpec})`
  }
  if (plan.rangeDefaulted != null && typeof plan.rangeDefaulted !== 'boolean') return null
  lines.push(`Range: ticks ${lower} to ${upper}${asked}`)

  const bounds = lpSides(plan.bounds, (side) => side)
  const expected = lpSides(plan.expected, lpAmountRaw)
  if (!bounds || !expected) return null
  const sides: [string, string, string][] = [
    [bounds[0], expected[0], base],
    [bounds[1], expected[1], paired],
  ]
  for (const [bound, hoped, which] of sides) {
    lines.push(
      op === 'add'
        ? `Spend at most: ${bound} base units of ${which} (expected ${hoped})`
        : `Receive at least: ${bound} base units of ${which} (expected ${hoped})`,
    )
  }
  const sent = units(plan.value)
  if (sent === null) return null
  if (sent !== '0') lines.push(`Sent with it: ${sent} base units of the chain's own coin`)

  if (!Array.isArray(plan.approvals)) return null
  for (const grant of plan.approvals) {
    if (!isRow(grant) || !only(grant, LP_APPROVAL_FIELDS) || typeof grant.needed !== 'boolean')
      return null
    const amount = units(grant.amountRaw)
    const granted = address(grant.token)
    if (amount === null || !granted || !pair.includes(granted)) return null
    if (grant.step !== 'erc20->permit2' && grant.step !== 'permit2->posm') return null
    // One already in place is not granted by this order.
    if (!grant.needed) continue
    lines.push(
      grant.step === 'erc20->permit2'
        ? `Allowance granted: ${amount} base units of ${granted} to Permit2`
        : `Allowance granted: ${amount} base units of ${granted}, through Permit2, to the position manager`,
    )
  }
  if (op !== 'add' && plan.approvals.some((grant) => isRow(grant) && grant.needed)) return null
  lines.push(`Position manager: ${manager}`)

  if (plan.oneSided != null) {
    if (plan.oneSided !== 'base' && plan.oneSided !== 'quote') return null
    lines.push(`One-sided: all in ${plan.oneSided === 'base' ? base : paired}`)
  }
  if (!isRow(simulation) || !only(simulation, LP_SIMULATION_FIELDS)) return null
  if (simulation.ok !== true)
    lines.push(`SIMULATION DID NOT PASS: ${text(simulation.revert, 120) || 'no reason given'}`)
  const warnings = plan.warnings
  if (!Array.isArray(warnings) || warnings.length > LP_MAX_WARNINGS) return null
  for (const warning of warnings) {
    if (typeof warning !== 'string' || !warning) return null
    lines.push(`Warning: ${remark(warning)}`)
  }
  return lines
}

/**
 * The terms an order keeps in its plan (a bridge, a liquidity order). Null
 * when they cannot be shown whole: the order is then not described.
 *
 * A bridge plan is too long to print (it carries the quote's routes and
 * fees), so what decides where the money goes is said in words: the chain
 * and token it arrives as, the least that arrives, and through which
 * bridge. A plan with a field this does not know is refused, since a field
 * nobody reads here could be the one that matters. A liquidity plan is
 * worded the same way (`lpPlanLines`). Any other plan is printed as it is,
 * whole.
 */
function planLines(kind: string, plan: unknown, wallet: unknown): string[] | null {
  if (kind in LP_OPS) {
    const lines = lpPlanLines(kind, plan, wallet)
    // Not shown whole is not signed: `unsupported`, not a changed order.
    if (!lines) cut = true
    return lines
  }
  if (kind === 'bridge') {
    if (!isRow(plan)) {
      cut = true
      return null
    }
    const { route, approved } = plan
    if (
      !isRow(route) ||
      !isRow(approved) ||
      !isRow(route.tokenOut) ||
      Object.keys(plan).some((key) => !BRIDGE_PLAN_FIELDS.has(key)) ||
      Object.keys(route).some((key) => !BRIDGE_ROUTE_FIELDS.has(key))
    ) {
      cut = true
      return null
    }
    // The floor is what the approval is for: one that cannot be read is
    // not printed as a question mark and signed.
    if (units(approved.minOutRaw) === null || units(approved.expectedOutRaw) === null) return null
    return [
      `Arrives on chain: ${chain(route.destinationChainId)}`,
      `Arrives as: ${addr(route.tokenOut.address)}`,
      `Arrives at least: ${raw(approved.minOutRaw)} base units` +
        ` (expected ${raw(approved.expectedOutRaw)})`,
      `Bridge: ${raw(approved.source)}${plan.via ? ` via ${text(plan.via, 40)}` : ''}`,
    ]
  }
  return [`Plan: ${shown(plan, 1500)}`]
}

const PLANNED = (kind: string): boolean => kind !== 'swap' && kind !== 'send' && kind !== 'revoke'

/** Every term of one order leg an approval agrees to (`trading/binding.py: leg_terms`). */
function legLines(leg: Row): string[] | null {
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
  } else if (kind in LP_OPS) {
    // What moves is in the plan, worded below: a liquidity order has no
    // "pay with" and "receive" of its own.
    const slippage = pct(leg.slippagePct)
    lines.push(slippage ? `Slippage: up to ${slippage}` : 'Slippage: not set')
    if (worth) lines.push(`Value: about ${worth}`)
    if (leg.recipient && addr(leg.recipient) !== wallet) {
      lines.push(`RECEIVED BY ANOTHER ADDRESS, not the paying wallet: ${addr(leg.recipient)}`)
    }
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
  if (leg.note) lines.push(`Note: ${remark(leg.note)}`)
  // A bridge or a liquidity order keeps its terms in its plan.
  if (PLANNED(kind) && (leg.plan != null || kind in LP_OPS)) {
    const plan = planLines(kind, leg.plan, leg.wallet)
    if (!plan) return null
    lines.push(...plan)
  }
  return lines
}

/**
 * One leg of a batch: what, how much, from where, to whom, on one line, and
 * under it the terms a bridge or liquidity leg keeps in its plan. Null when
 * those cannot be shown.
 */
function legLine(leg: Row, index: number, named: boolean): string[] | null {
  const kind = text(leg.kind, 24) || 'order'
  const worth = usd(leg.valueUsd)
  const liquidity = kind in LP_OPS
  const parts = liquidity
    ? [`${index + 1}. ${kind}`]
    : [`${index + 1}. ${kind} ${raw(leg.amountRaw)} of ${addr(leg.tokenIn)}`]
  if (!liquidity && kind !== 'send' && kind !== 'revoke' && leg.tokenOut)
    parts.push(`for ${addr(leg.tokenOut)}`)
  if (leg.recipient && !(liquidity && addr(leg.recipient) === addr(leg.wallet)))
    parts.push(`to ${addr(leg.recipient)}`)
  parts.push(`from ${addr(leg.wallet)} on chain ${chain(leg.chainId)}`)
  parts.push(worth ? `(about ${worth})` : '(not priced)')
  if (liquidity) {
    parts.push(`slippage ${pct(leg.slippagePct) ?? 'not set'}`)
  } else if (kind !== 'send' && kind !== 'revoke') {
    parts.push(`slippage ${pct(leg.slippagePct) ?? 'not set'}, at least ${raw(leg.minOutRaw)}`)
  }
  if (leg.provider) parts.push(`through ${text(leg.provider, 40)}`)
  if (named && leg.initiator) parts.push(`proposed by ${text(leg.initiator, 40)}`)
  const lines = [parts.join(' ')]
  if (PLANNED(kind) && (leg.plan != null || kind in LP_OPS)) {
    const plan = planLines(kind, leg.plan, leg.wallet)
    if (!plan) return null
    lines.push(...plan.map((line) => `   ${line}`))
  }
  return lines
}

function describeOrders(canonical: Row): SignTerms | null {
  const legs = canonical.legs
  if (!Array.isArray(legs) || legs.length === 0) return null
  if (legs.length > MAX_LEGS) {
    // Nothing is wrong with it: it is longer than a sheet can show.
    cut = true
    return null
  }
  const rows = legs.filter(isRow)
  if (rows.length !== legs.length) return null
  const leg = rows[0]
  if (rows.length === 1 && leg) {
    const kind = text(leg.kind, 24) || 'order'
    const worth = usd(leg.valueUsd)
    const amount = worth ? `of about ${worth}` : `of ${raw(leg.amountRaw)} base units`
    const lines = legLines(leg)
    if (!lines) return null
    return {
      reason: `approve the ${kind} ${amount} on chain ${chain(leg.chainId)} shown before this`,
      lines: ['Approve this order:', ...lines],
    }
  }
  let total = 0
  let priced = true
  for (const row of rows) {
    if (typeof row.valueUsd === 'number' && Number.isFinite(row.valueUsd)) total += row.valueUsd
    else priced = false
  }
  const worth = priced ? `worth about ${aboutUsd(total)}` : 'some without a dollar price'
  // Who proposed them, once when it is one source, on each leg otherwise.
  const sources = new Set(
    rows.map((row) => (typeof row.initiator === 'string' ? row.initiator : '')),
  )
  const [source] = sources.size === 1 ? [...sources] : []
  const lines = [`Approve ${rows.length} orders, all at once (${worth}):`]
  if (source) lines.push(`Proposed by: ${text(source, 40)}`)
  const closes = rows.map((row) => when(row.expiresAt)).filter((at): at is string => !!at)
  if (closes.length) lines.push(`Approval open until: ${closes.sort()[0]}`)
  for (const [index, row] of rows.entries()) {
    const leg = legLine(row, index, !source)
    if (!leg) return null
    lines.push(...leg)
  }
  return { reason: `approve the ${rows.length} orders shown before this, ${worth}`, lines }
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

const PLAIN_KEY = /^[A-Za-z_][A-Za-z0-9_-]*$/

/** One more key on a path. A key that is not a plain name is quoted, so it cannot pass for a path. */
export const under = (path: string, key: string): string => {
  const name = PLAIN_KEY.test(key) ? key : `[${jsonAscii(JSON.stringify(key))}]`
  return path && PLAIN_KEY.test(key) ? `${path}.${name}` : `${path}${name}`
}

/** The leaves of a config value as `path = value` lines. `path` is already printable. */
function flatten(value: unknown, path: string, out: string[]): void {
  if (out.length > MAX_LINES) return
  if (isRow(value)) {
    const entries = Object.entries(value)
    if (entries.length === 0) out.push(`${path || '(everything)'} = {}`)
    for (const [key, item] of entries) flatten(item, under(path, key), out)
    return
  }
  out.push(`${path || '(everything)'} = ${shown(value)}`)
}

export const DEVICES_OFF =
  'THIS TURNS OFF PAIRED DEVICES: the gateway token alone is then accepted from any machine.'

const DEVICES_MODE = ['auth', 'devices', 'mode']

/**
 * Whether writing `value` at `segments` leaves `auth.devices.mode` anything
 * but "required". `merge`: keys the value does not name stay as they are (a
 * merge patch); otherwise the value replaces what was there, so a mode it
 * does not carry is gone.
 */
function turnsDevicesOff(segments: string[], value: unknown, merge: boolean): boolean {
  if (segments.length > DEVICES_MODE.length) return false
  if (!segments.every((segment, index) => segment === DEVICES_MODE[index])) return false
  let at = value
  for (const key of DEVICES_MODE.slice(segments.length)) {
    // The branch itself is replaced or removed.
    if (!isRow(at)) return true
    if (!Object.hasOwn(at, key)) return !merge
    at = at[key]
  }
  return at !== 'required'
}

/**
 * Whether a config write, in any shape the gateway takes, turns paired
 * devices off. For a surface that shows a request it has no words for value
 * by value: this one consequence is said in words whatever else is shown.
 */
export function configTurnsDevicesOff(method: string, params: Record<string, unknown>): boolean {
  if (method === 'config.set') {
    return (
      typeof params.path === 'string' &&
      turnsDevicesOff(params.path.split('.'), params.value, false)
    )
  }
  if (method === 'config.patch') {
    const { patch, patches } = params
    return (
      (isRow(patch) && Object.keys(patch).length > 0 && turnsDevicesOff([], patch, true)) ||
      (isRow(patches) &&
        Object.entries(patches).some(([path, value]) =>
          turnsDevicesOff(path.split('.'), value, false),
        ))
    )
  }
  if (method === 'config.apply') {
    return isRow(params.config) && turnsDevicesOff([], params.config, false)
  }
  return false
}

/**
 * A config write, setting by setting, in every shape the gateway takes
 * (`rpc_config.py`): `config.set` (path and value), `config.patch` (a merge
 * `patch`, dot-path `patches`, or both), `config.apply` (the whole config).
 * A device signs one to turn paired devices off (`config_commit.py`), so
 * that is said in words of its own whichever shape carries it. Whatever
 * else the params hold is listed too.
 */
function describeConfig(method: string, params: Row): SignTerms | null {
  const lines: string[] = []
  const used = new Set<string>()
  let off = false
  let head = 'Change these gateway settings:'
  if (method === 'config.set') {
    const path = typeof params.path === 'string' ? params.path : ''
    if (!path || !Object.hasOwn(params, 'value')) return null
    used.add('path').add('value')
    flatten(params.value, text(path, 120), lines)
    off = turnsDevicesOff(path.split('.'), params.value, false)
  } else if (method === 'config.patch') {
    const { patch, patches } = params
    // As the gateway reads them: a missing or empty one is not there.
    const merged = isRow(patch) && Object.keys(patch).length > 0 ? patch : null
    const byPath = isRow(patches) && Object.keys(patches).length > 0 ? patches : null
    if ((patch != null && !isRow(patch)) || (patches != null && !isRow(patches))) return null
    if (!merged && !byPath) return null
    used.add('patch').add('patches')
    if (merged) {
      flatten(merged, '', lines)
      off = turnsDevicesOff([], merged, true)
    }
    for (const [path, value] of Object.entries(byPath ?? {})) {
      flatten(value, text(path, 120) || '(everything)', lines)
      off = off || turnsDevicesOff(path.split('.'), value, false)
    }
  } else if (method === 'config.apply') {
    const config = params.config
    if (!isRow(config)) return null
    used.add('config')
    flatten(config, '', lines)
    off = turnsDevicesOff([], config, false)
    head = 'REPLACE the whole gateway configuration with:'
  } else {
    return null
  }
  const settings = lines.length
  lines.unshift(head)
  const extra = Object.keys(params).filter((key) => !used.has(key))
  if (extra.length) {
    lines.push('Also in the request:')
    for (const key of extra) lines.push(`${under('', key)} = ${shown(params[key])}`)
  }
  if (off) lines.push('', DEVICES_OFF)
  if (lines.length > MAX_LINES) return null
  return {
    reason: off
      ? 'turn OFF paired devices on your AgentOS gateway'
      : `change ${settings} gateway setting${settings === 1 ? '' : 's'}, shown before this`,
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
 * method, or params, there are no words for here.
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
    case 'wallet.unlock':
      // The password is not in what is signed (it travels beside it), so
      // an unlock has no params at all: one that carries any is not this.
      if (Object.keys(params).length > 0) return null
      terms = {
        reason: 'unlock the wallet vault on your AgentOS gateway',
        lines: [
          'Unlock the wallet vault on your AgentOS gateway.',
          'While it is unlocked, orders you approve can be signed with its wallets.',
          'The vault password you typed is sent with this request. It is not part of what is signed.',
        ],
      }
      break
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
    case 'env.set':
    case 'env.unset':
    case 'env.import': {
      // A variable is named as the gateway reads it (trimmed), and by a name
      // that can be one: what follows it on the line is not the name's.
      const name = typeof params.name === 'string' ? params.name.trim() : ''
      if (!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(name)) return null
      used.add('name')
      if (method === 'env.set') {
        terms = {
          reason: `set the variable ${name} on your AgentOS gateway`,
          lines: [
            `Set the environment variable ${name} in your gateway's .env file.`,
            'Its value, as you typed it, is sent with this request. It is not part of what is signed, and is not shown here.',
            'Agents and tools on the gateway can use it from then on.',
          ],
        }
      } else if (method === 'env.unset') {
        terms = {
          reason: `remove the variable ${name} from your AgentOS gateway`,
          lines: [`Remove the environment variable ${name} from your gateway's .env file.`],
        }
      } else {
        const source = typeof params.sourceId === 'string' ? params.sourceId.trim() : ''
        if (!source || text(source, 80) !== source) return null
        used.add('sourceId')
        terms = {
          reason: `copy the credential ${name} into your AgentOS gateway`,
          lines: [
            `Copy the credential ${name} into your gateway's .env file.`,
            `From: ${source} (a place on the gateway's machine that already holds it)`,
            'Agents and tools on the gateway can use it from then on.',
          ],
        }
      }
      break
    }
    default:
      return null
  }
  // Whatever else the request carries is signed too, so it is shown too.
  const extra = Object.keys(params).filter((key) => !used.has(key))
  if (extra.length) {
    terms.lines.push('Also in the request:')
    for (const key of extra) terms.lines.push(`${under('', key)} = ${shown(params[key])}`)
  }
  return terms
}

/**
 * Whether an approval's canonical terms are those of `id`: one of the
 * order's legs, the mandate, the trigger, or (a bracket is named by its
 * legs, which carry its id as their group) both triggers' group.
 */
function names(approval: Approved, canonical: Row, id: unknown): boolean {
  if (typeof id !== 'string' || !id) return false
  if (approval === 'order') {
    return Array.isArray(canonical.legs) && canonical.legs.some((l) => isRow(l) && l.orderId === id)
  }
  const rows = standingRows(canonical) ?? []
  if (approval === 'mandate') return rows.some((row) => row.mandate_id === id)
  if (approval === 'trigger') return rows.some((row) => row.trigger_id === id)
  return rows.length > 0 && rows.every((row) => row.group_id === id)
}

/**
 * The most of a command shown whole on the sheet. A longer one is shown by
 * its start and its end, with the count of what lies between: what a command
 * does can sit in its last words, and padding must not push them off the
 * sheet. Counted in characters as the gateway counts them (code points).
 */
const MAX_COMMAND_SHOWN = 1200
const COMMAND_START_SHOWN = 800
const COMMAND_END_SHOWN = 400
const plural = (count: number, one: string, many: string): string =>
  `${exactNumber(count)} ${count === 1 ? one : many}`
const HEX_64 = /^[0-9a-f]{64}$/
const ELEVATIONS: Readonly<Record<string, readonly string[]>> = {
  elevatedMode: ['on', 'bypass', 'full'],
  permissionMode: ['ask', 'auto', 'bypass'],
}

/**
 * An answer to an approval prompt, from the prompt's canonical terms and the
 * answer's own params. `mismatch` for terms that are not this prompt's or
 * not of the shape the gateway writes; `unsupported` for an answer that
 * carries what there are no words for.
 */
function describePrompt(method: string, params: Row, canonical: Row | null): DescribedRequest {
  const plugin = method === 'plugin.approval.resolve'
  const known = new Set(
    plugin
      ? ['id', 'approvalDigest', 'approved']
      : ['id', 'approvalDigest', 'approved', 'allowAlways', 'rememberIntent', 'payload'].concat(
          Object.keys(ELEVATIONS),
        ),
  )
  if (Object.keys(params).some((key) => !known.has(key)))
    return { ok: false, reason: 'unsupported' }
  if (!canonical) return { ok: false, reason: 'mismatch' }
  const c = canonical
  const words = ['id', 'namespace', 'tool', 'command', 'commandDigest', 'agent', 'session']
  if (
    c.v !== 1 ||
    c.kind !== 'prompt' ||
    words.some((key) => typeof c[key] !== 'string') ||
    typeof params.id !== 'string' ||
    !params.id ||
    c.id !== params.id ||
    whole(c.commandChars) === null ||
    whole(c.argsChars) === null ||
    (c.commandChars as number) < 0 ||
    (c.argsChars as number) < 0 ||
    typeof c.argsDigest !== 'string' ||
    !HEX_64.test(c.argsDigest) ||
    (c.namespace === 'plugin') !== plugin
  )
    return { ok: false, reason: 'mismatch' }
  // Characters as the gateway counts them: code points, not UTF-16 units.
  const command = Array.from(c.command as string)
  const length = c.commandChars as number
  // A command the gateway cut names its whole length and hash, and carries
  // its end; one it did not cut is as long as it says and carries no end.
  const ending = Object.hasOwn(c, 'commandEnd') ? c.commandEnd : undefined
  if (length < command.length || (length > 0 && !HEX_64.test(c.commandDigest as string)))
    return { ok: false, reason: 'mismatch' }
  if (length === command.length ? ending !== undefined : typeof ending !== 'string' || !ending)
    return { ok: false, reason: 'mismatch' }
  const end = Array.from(typeof ending === 'string' ? ending : '')
  // The kept start and the kept end overlap in a command just over the
  // gateway's cut; what is shown (the first 800 and that end) never does.
  if (end.length > COMMAND_END_SHOWN) return { ok: false, reason: 'mismatch' }
  if (typeof params.approved !== 'boolean') return { ok: false, reason: 'unsupported' }
  for (const flag of ['allowAlways', 'rememberIntent'])
    if (params[flag] !== undefined && typeof params[flag] !== 'boolean')
      return { ok: false, reason: 'unsupported' }

  const yes = params.approved
  const tool = remark(c.tool, 80)
  const lines = [
    `${yes ? 'ALLOW' : 'DENY'} what an agent asked to do on your AgentOS gateway.`,
    `Request: ${remark(c.id, 80)} (${remark(c.namespace, 40)})`,
  ]
  if (tool) lines.push(`${plugin ? 'Plugin' : 'Tool'}: ${tool}`)
  const rest = 'this signature covers all of it, and the approval card shows it'
  if (command.length) {
    if (length <= MAX_COMMAND_SHOWN) lines.push(`Command: ${ascii(command.join(''))}`)
    else {
      // Its two ends. Of a command the page holds whole, the end is its own
      // last characters; of one the gateway cut, the end the gateway kept.
      const start = command.slice(0, COMMAND_START_SHOWN)
      const last = end.length ? end : command.slice(-COMMAND_END_SHOWN)
      lines.push(
        `Command: ${exactNumber(length)} characters, too long to show whole; ${rest}.`,
        `It starts: ${ascii(start.join(''))}`,
        `(${plural(length - start.length - last.length, 'character is', 'characters are')} left out here)`,
        `It ends: ${ascii(last.join(''))}`,
      )
    }
    lines.push(`With it: the request's other details (where it runs, its options); ${rest}.`)
  } else {
    lines.push(
      `What it asks: ${exactNumber(c.argsChars as number)} characters of details, not shown here; ${rest}.`,
    )
  }
  const agent = remark(c.agent, 80)
  const session = remark(c.session, 120)
  if (agent || session)
    lines.push(`Asked by: ${agent || 'an agent'}${session ? `, in session ${session}` : ''}`)
  if (params.allowAlways === true)
    lines.push('Also: ALWAYS allow requests like this one, without asking again.')
  if (params.rememberIntent === true) lines.push('Also: remember this answer for the same request.')
  for (const [field, values] of Object.entries(ELEVATIONS)) {
    const value = params[field]
    if (value === undefined || value === null) continue
    if (typeof value !== 'string' || !values.includes(value))
      return { ok: false, reason: 'unsupported' }
    lines.push(
      `Also: switch the session's permission mode (${field} = "${value}"). In auto, bypass or full, later commands run WITHOUT asking you.`,
    )
  }
  if (params.payload !== undefined && params.payload !== null) {
    if (!isRow(params.payload)) return { ok: false, reason: 'unsupported' }
    lines.push('With the answers you entered in its form (shown below, value by value).')
  }
  return {
    ok: true,
    reason: `${yes ? 'allow' : 'deny'} ${tool ? `"${tool}"` : 'a request'} asked by an agent, shown before this`,
    lines,
  }
}

/** Why a request is not described, and so not signed. */
export type TermsRefusal = 'invalid' | 'mismatch' | 'unsupported'

export type DescribedRequest = ({ ok: true } & SignTerms) | { ok: false; reason: TermsRefusal }

const YAML_PARAMS = ['config_yaml', 'baseline_yaml'] as const

/**
 * The terms of one request, or why it has none.
 *
 * `params` are the signed params, parsed. `canonical` is an approval's
 * canonical text, parsed, and only when the caller has checked that the
 * text hashes to `params.approvalDigest`; null otherwise.
 *
 * `invalid`: the params carry a password or a key, which are never signed.
 * `mismatch`: an approval with no checked text, or text that is not of the
 * shape its method approves. `unsupported`: a method, or terms, there are
 * no words for here.
 */
export function describeRequest(
  method: string,
  params: Record<string, unknown>,
  canonical: Record<string, unknown> | null,
): DescribedRequest {
  cut = false
  for (const name of secretParamNames(method)) {
    if (Object.hasOwn(params, name)) return { ok: false, reason: 'invalid' }
  }
  if (PROMPT_ANSWERS.has(method)) return describePrompt(method, params, canonical)
  // YAML text is one long string to whoever reads the sheet, and what it
  // turns off is not said: the gateway takes no signed YAML, so none is
  // signed. A console reads the text first (`config.parse`).
  if (method === 'config.apply' && YAML_PARAMS.some((name) => Object.hasOwn(params, name))) {
    return { ok: false, reason: 'invalid' }
  }
  const approval = Object.hasOwn(APPROVALS, method) ? APPROVALS[method] : undefined
  let terms: SignTerms | null
  if (!approval) {
    terms = describeOther(method, params)
    if (!terms) return { ok: false, reason: 'unsupported' }
  } else {
    // An approval is its subject, the digest of the terms, and nothing else:
    // a param nobody is shown is not signed.
    const idField = APPROVAL_ID[approval]
    const known = new Set([idField, 'approvalDigest', 'wait'])
    if (Object.keys(params).some((key) => !known.has(key))) {
      return { ok: false, reason: 'unsupported' }
    }
    if (!canonical) return { ok: false, reason: 'mismatch' }
    // The terms read back are those of the thing being approved, not of another.
    if (!names(approval, canonical, params[idField])) return { ok: false, reason: 'mismatch' }
    terms = approval === 'order' ? describeOrders(canonical) : describeStanding(approval, canonical)
    // Terms that cannot be read are not approved blind.
    if (!terms) return { ok: false, reason: cut ? 'unsupported' : 'mismatch' }
  }
  if (cut || terms.lines.length > MAX_LINES) return { ok: false, reason: 'unsupported' }
  return { ok: true, reason: terms.reason, lines: terms.lines }
}
