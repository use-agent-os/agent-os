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

/**
 * Never inside what is signed: sent beside it, bound to the signature by a
 * salted commitment (`signed_requests.SECRET_PARAMS`, `secrets-commitment`).
 */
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

/** Lets one chat of a paired browser run at the gateway's permission mode for a while. */
export const CHAT_UNLOCK = 'chat.unlock'

/** Whether `method` is signed only with words of its own: never shown value by value. */
export function needsWords(method: string): boolean {
  return isApproval(method) || method === CHAT_UNLOCK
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

/** The last tick a Uniswap pool has (`v4_math.MAX_TICK`); the first is its negative. */
const LP_MAX_TICK = 887272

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
function lpPlanLines(kind: string, plan: unknown, leg: Row): string[] | null {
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
  if (!owner || owner !== address(leg.wallet)) return null
  // The plan is this order's: same chain, same slippage as the leg above it.
  if (!isRow(plan.chain) || whole(plan.chain.id) === null || plan.chain.id !== leg.chainId)
    return null
  if ((plan.slippagePct ?? null) !== (leg.slippagePct ?? null)) return null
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

  // The zero address in a pool is the chain's own coin, and is said so.
  const coin = (token: string): string =>
    ZERO_ADDRESS.test(token) ? `the chain's own coin (${token})` : token
  lines.push(`Pool token 0: ${coin(currency0)}`)
  lines.push(`Pool token 1: ${coin(currency1)}`)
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
  let prices = ''
  if (range.priceLower != null || range.priceUpper != null) {
    const low = num(range.priceLower)
    const high = num(range.priceUpper)
    if (!low || !high) return null
    prices = `, price ${low} to ${high} as the gateway worked it out`
  }
  // The widest range the pool's tick spacing allows (`lp_write.resolve_ticks`,
  // `v4_math.min_usable_tick`), told from the ticks themselves and not from
  // what the plan says was asked. Its two prices are numbers of forty digits
  // and more that say nothing a person can read, so the words stand for them.
  const widest = Math.floor(LP_MAX_TICK / spacing) * spacing
  if (spacing > 0 && widest > 0 && lower === -widest && upper === widest) {
    lines.push(
      `Range: THE FULL RANGE, every price (ticks ${lower} to ${upper}, the widest this pool allows)${asked}`,
    )
  } else {
    lines.push(`Range: ticks ${lower} to ${upper}${prices}${asked}`)
    // A price alone does not say of what in what (`lp.Side.price_at`: the
    // plan's token, priced in the token it is paired with).
    if (prices)
      lines.push(`Range prices are: how much of ${coin(paired)} one whole ${coin(base)} costs`)
  }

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
        ? `Spend at most: ${bound} base units of ${coin(which)} (expected ${hoped})`
        : `Receive at least: ${bound} base units of ${coin(which)} (expected ${hoped})`,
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
    lines.push(`One-sided: all in ${coin(plan.oneSided === 'base' ? base : paired)}`)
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
function planLines(kind: string, plan: unknown, leg: Row): string[] | null {
  if (Object.hasOwn(LP_OPS, kind)) {
    const lines = lpPlanLines(kind, plan, leg)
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
  } else if (Object.hasOwn(LP_OPS, kind)) {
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
  if (PLANNED(kind) && (leg.plan != null || Object.hasOwn(LP_OPS, kind))) {
    const plan = planLines(kind, leg.plan, leg)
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
  const liquidity = Object.hasOwn(LP_OPS, kind)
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
  if (PLANNED(kind) && (leg.plan != null || Object.hasOwn(LP_OPS, kind))) {
    const plan = planLines(kind, leg.plan, leg)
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

const plural = (count: number, one: string, many: string): string =>
  `${exactNumber(count)} ${count === 1 ? one : many}`

/** One more key on a path. A key that is not a plain name is quoted, so it cannot pass for a path. */
export const under = (path: string, key: string): string => {
  const name = PLAIN_KEY.test(key) ? key : `[${jsonAscii(JSON.stringify(key))}]`
  return path && PLAIN_KEY.test(key) ? `${path}.${name}` : `${path}${name}`
}

/**
 * The config keys whose value is a secret, as the gateway names them
 * (`is_sensitive_config_key` in `gateway/config.py`): it hides the same ones
 * from every reader of the config. A test holds the two lists together.
 */
export const CONFIG_SECRET_KEYS: readonly string[] = [
  'token',
  'password',
  'api_key',
  'authorization',
  'signing_secret',
  'app_secret',
  'verification_token',
]
export const CONFIG_SECRET_SUFFIXES: readonly string[] = [
  '_token',
  '_secret',
  '_password',
  '_api_key',
]
/** Maps of URLs that carry a provider key in their path or query (`_PUBLIC_KEYED_URL_MAPS`). */
export const CONFIG_KEYED_URL_MAPS: readonly string[] = ['rpc_urls']
/** What the gateway sends in place of a stored secret, and reads back as "keep it". */
const CONFIG_REDACTED = '[redacted]'

/**
 * A key as the gateway compares it: lower case, "-" read as "_". A request's
 * own params are written in camel case (`apiKey`, `judgeApiKey`) where the
 * config says `api_key`, so the words of a camel-case name are split first.
 */
const configKey = (key: string): string =>
  key
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z])([A-Z][a-z])/g, '$1_$2')
    .toLowerCase()
    .replace(/-/g, '_')

function isConfigSecretKey(key: string): boolean {
  const name = configKey(key)
  return (
    CONFIG_SECRET_KEYS.includes(name) || CONFIG_SECRET_SUFFIXES.some((end) => name.endsWith(end))
  )
}

/** What the gateway reads as nothing there: it hides a secret key's value only when it holds something. */
const isEmpty = (value: unknown): boolean =>
  value === null ||
  value === undefined ||
  value === false ||
  value === 0 ||
  value === '' ||
  (Array.isArray(value) && value.length === 0) ||
  (isRow(value) && Object.keys(value).length === 0)

const URL_PARTS = /^([A-Za-z][A-Za-z0-9+.-]*:\/\/)([^/?#]*)(.*)$/
const COVERED = 'not shown here; this signature covers it'

/**
 * The value under a secret key, said without printing it: the sheet is read
 * on a screen, and a signature prompt is no place to show a key. It is still
 * part of what is signed. Whatever sits there is hidden whole, a list or a
 * group of settings too, as the gateway hides it.
 */
function secretShown(value: unknown): string {
  if (typeof value !== 'string') return `(a secret, ${COVERED})`
  if (value === CONFIG_REDACTED) return '(the secret already stored, kept as it is)'
  return `(a secret, ${plural(Array.from(value).length, 'character', 'characters')}, ${COVERED})`
}

/**
 * An address in a map of keyed URLs, by its host. Null for one that is shown
 * as it is: a host alone, with nothing after it that could be a key. Read as
 * the gateway reads it, without the spaces around it.
 */
function addressShown(value: string): string | null {
  const address = value.trim()
  if (!address) return null
  const parts = URL_PARTS.exec(address)
  if (!parts) {
    return `(an address, ${plural(Array.from(address).length, 'character', 'characters')}, ${COVERED})`
  }
  const scheme = parts[1] ?? ''
  const authority = parts[2] ?? ''
  const rest = parts[3] ?? ''
  const at = authority.lastIndexOf('@')
  // A bare "/" after the host says nothing; a name and password before it do.
  const hidden =
    (rest === '/' ? 0 : Array.from(rest).length) +
    (at < 0 ? 0 : Array.from(authority.slice(0, at + 1)).length)
  if (!hidden) return null
  return `${text(`${scheme}${authority.slice(at + 1)}`, 200)} (and ${plural(hidden, 'more character', 'more characters')}, not shown here: an address like this can carry a key; this signature covers it)`
}

const inKeyedMap = (keys: readonly string[]): boolean =>
  keys.some((key) => CONFIG_KEYED_URL_MAPS.includes(configKey(key)))

/**
 * How a value reached by `keys` is said when it is not printed: whatever
 * sits under a secret key and holds something, and an address under a map of
 * keyed URLs. Null for a value that is shown as it is. For every surface
 * that prints a request's values, so none of them prints what another hides.
 */
export function hiddenShown(value: unknown, keys: readonly string[]): string | null {
  if (!isEmpty(value) && isConfigSecretKey(keys.at(-1) ?? '')) return secretShown(value)
  return typeof value === 'string' && inKeyedMap(keys) ? addressShown(value) : null
}

/** Whether anything in `value`, reached by `keys`, is said without being printed. */
function hides(value: unknown, keys: readonly string[]): boolean {
  if (isEmpty(value)) return false
  if (isConfigSecretKey(keys.at(-1) ?? '')) return true
  if (Array.isArray(value)) return value.some((item) => hides(item, keys))
  if (isRow(value)) return Object.entries(value).some(([key, item]) => hides(item, [...keys, key]))
  return typeof value === 'string' && inKeyedMap(keys) && addressShown(value) !== null
}

/**
 * The leaves of a config value as `path = value` lines. `path` is already
 * printable; `keys` are the keys that lead to the value, as they were sent
 * (an item of a list is reached by the list's keys).
 *
 * Secrets are found as the gateway finds them when it hides a config from a
 * reader (`redact_public_config`): under a secret key at any depth, inside
 * lists too. An address is hidden anywhere under a map of keyed URLs, deeper
 * than the gateway looks. A list that holds nothing to hide is one line, as
 * it is written; one that does is laid out item by item.
 */
function flatten(value: unknown, path: string, out: string[], keys: readonly string[]): void {
  if (out.length > MAX_LINES) return
  const at = path || '(everything)'
  const hidden = Array.isArray(value) || isRow(value) ? null : hiddenShown(value, keys)
  if (!isEmpty(value) && isConfigSecretKey(keys.at(-1) ?? '')) {
    out.push(`${at} = ${secretShown(value)}`)
    return
  }
  if (isRow(value)) {
    const entries = Object.entries(value)
    if (entries.length === 0) out.push(`${at} = {}`)
    for (const [key, item] of entries) flatten(item, under(path, key), out, [...keys, key])
    return
  }
  if (Array.isArray(value) && hides(value, keys)) {
    value.forEach((item, index) => flatten(item, `${path}[${index}]`, out, keys))
    return
  }
  out.push(`${at} = ${hidden ?? shown(value)}`)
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
    flatten(params.value, text(path, 120), lines, path.split('.'))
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
      flatten(merged, '', lines, [])
      off = turnsDevicesOff([], merged, true)
    }
    for (const [path, value] of Object.entries(byPath ?? {})) {
      flatten(value, text(path, 120) || '(everything)', lines, path.split('.'))
      off = off || turnsDevicesOff(path.split('.'), value, false)
    }
  } else if (method === 'config.apply') {
    const config = params.config
    if (!isRow(config)) return null
    used.add('config')
    flatten(config, '', lines, [])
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

const DECIMAL = /^\d+(\.\d+)?$/

/** A typed amount as it is sent: a plain decimal, whole. */
const decimal = (value: unknown): string | null =>
  typeof value === 'string' && DECIMAL.test(value) && value.length <= 80 ? value : null

const NATIVE = '0x0000000000000000000000000000000000000000'

/** Said of a send whose recipient is the zero address. */
export const BURN =
  'THIS SENDS TO THE ZERO ADDRESS (0x0000000000000000000000000000000000000000): NOBODY HOLDS IT, AND WHAT IS SENT THERE IS DESTROYED FOR GOOD.'

/** Said of a send of a token to that token's own contract. */
export const TO_TOKEN_CONTRACT =
  "THIS SENDS THE TOKEN TO ITS OWN CONTRACT, NOT TO A PERSON'S WALLET: A TOKEN CONTRACT DOES NOT GIVE BACK WHAT IS SENT TO IT, AND FOR MOST TOKENS IT IS LOST FOR GOOD."

/** A token by its address, whole; the zero address is the chain's own coin. */
const token = (value: unknown): string =>
  typeof value === 'string' && value.toLowerCase() === NATIVE
    ? `the chain's own coin (${NATIVE})`
    : `token ${addr(value)}`

/** Whose money a swap spends: the wallets it names, every wallet, or none named. */
function swapWallets(value: unknown): string[] | null {
  if (value === undefined || value === null)
    return ['From: no wallet is named (the gateway uses its primary wallet)']
  if (value === 'all') return ['From: EVERY wallet, each selling this']
  const list = typeof value === 'string' ? [value] : value
  if (!Array.isArray(list) || list.length === 0) return null
  if (!list.every((w) => typeof w === 'string' && ADDRESS.test(w))) return null
  return list.length === 1
    ? [`From wallet: ${addr(list[0])}`]
    : [`From ${list.length} wallets, each selling this:`, ...list.map((w) => `  ${addr(w)}`)]
}

/**
 * A swap typed by the person, from the request itself: what is sold, for
 * what, from which wallet, and the least it may come back with. The request
 * names tokens by address and the least amount in the bought token's
 * smallest unit, and that is how they are shown: a symbol or a rounded
 * figure here would be this page's word, not the request's.
 */
function swapLines(params: Row, used: Set<string>): string[] | null {
  const sizes = (['amountIn', 'amountPct', 'amountUsd'] as const).filter(
    (key) => params[key] !== undefined && params[key] !== null,
  )
  const key = sizes[0]
  if (sizes.length !== 1 || !key) return null
  let size: string | null
  if (key === 'amountIn') {
    size = decimal(params.amountIn)
  } else if (key === 'amountPct') {
    size = pct(params.amountPct) && `${pct(params.amountPct)} of the balance`
  } else {
    size = usd(params.amountUsd) && `${usd(params.amountUsd)} worth`
  }
  if (!size) return null
  if (chain(params.chainId) === '?') return null
  // By address only, as the gateway takes a signed swap: "USDC" is a name,
  // and whoever resolves it picks the contract after the signature.
  if (typeof params.tokenIn !== 'string' || !ADDRESS.test(params.tokenIn)) return null
  if (typeof params.tokenOut !== 'string' || !ADDRESS.test(params.tokenOut)) return null
  // As the gateway reads it: `wallets` when the request has one (even an
  // empty one), else `wallet`. The other, if sent, is shown with the rest.
  const walletsKey = Object.hasOwn(params, 'wallets') ? 'wallets' : 'wallet'
  const from = swapWallets(params[walletsKey])
  if (!from) return null
  for (const name of ['chainId', 'tokenIn', 'tokenOut', key, walletsKey]) used.add(name)
  const lines = [
    `Swap on chain ${chain(params.chainId)}`,
    `Sell: ${size} of ${token(params.tokenIn)}`,
    `Buy: ${token(params.tokenOut)}`,
    ...from,
  ]
  const least = params.minOutRaw
  if (least === undefined || least === null) {
    lines.push('Receive at least: NOT NAMED (only the slippage below holds the price)')
  } else {
    if (typeof least !== 'string' || !/^\d{1,80}$/.test(least)) return null
    used.add('minOutRaw')
    lines.push(`Receive at least: ${least} (in the bought token's smallest unit)`)
  }
  const quoted = params.expectedOutRaw
  if (quoted !== undefined && quoted !== null) {
    if (typeof quoted !== 'string' || !/^\d{1,80}$/.test(quoted)) return null
    used.add('expectedOutRaw')
    lines.push(`Quoted: ${quoted} (same unit); refused if the price is worse by now`)
  }
  if (params.slippagePct !== undefined && params.slippagePct !== null) {
    const slip = pct(params.slippagePct)
    if (!slip) return null
    used.add('slippagePct')
    lines.push(`Slippage: up to ${slip}`)
  } else {
    // Not in the request, so not a term of it: the gateway's own setting
    // decides, whatever it is when the swap runs.
    lines.push(
      "Slippage: NOT NAMED (the gateway's default applies: [trading] default_slippage_pct)",
    )
  }
  if (params.initiator === 'manual') used.add('initiator')
  if (typeof params.note === 'string') {
    used.add('note')
    if (params.note) lines.push(`Note: "${remark(params.note)}"`)
  }
  return lines
}

/** The one wallet a request spends from, or that it names none. */
function oneWallet(value: unknown): string | null {
  if (value === undefined || value === null)
    return 'From: no wallet is named (the gateway uses its primary wallet)'
  return typeof value === 'string' && ADDRESS.test(value) ? `From wallet: ${addr(value)}` : null
}

/** The most wallets the gateway makes in one request (`trading/service.py`). */
const MAX_NEW_WALLETS = 30

/** The most recipients a send is worded for; more are shown value by value. */
const MAX_RECIPIENTS = 20

/** How much one recipient gets: an amount of the token, or dollars' worth of it. */
function sendSize(row: Row): string | null {
  const amount = row.amount === undefined || row.amount === null ? null : row.amount
  const worth = row.amountUsd === undefined || row.amountUsd === null ? null : row.amountUsd
  if ((amount === null) === (worth === null)) return null
  if (amount !== null) return decimal(amount)
  const dollars = usd(worth)
  return dollars && `${dollars} worth`
}

/**
 * A send typed by the person: the token, the wallet, and every address with
 * what it gets. An address is shown whole and must be one: a send is the
 * request where a look-alike address is the whole attack.
 */
function sendLines(params: Row, used: Set<string>): string[] | null {
  // The token by address, as the gateway takes a signed send: a symbol is
  // a name, and whoever resolves it picks the contract after the signature.
  if (chain(params.chainId) === '?') return null
  if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
  const from = oneWallet(params.wallet)
  if (!from) return null
  let rows: unknown[]
  if (params.recipients !== undefined && params.recipients !== null) {
    // As the gateway reads it: a list wins over the one-address form.
    if (!Array.isArray(params.recipients) || params.recipients.length === 0) return null
    rows = params.recipients
    used.add('recipients')
  } else {
    rows = [{ to: params.to, amount: params.amount, amountUsd: params.amountUsd }]
    for (const key of ['to', 'amount', 'amountUsd']) used.add(key)
  }
  if (rows.length > MAX_RECIPIENTS) return null
  const sent = params.token.toLowerCase() === NATIVE ? token(params.token) : addr(params.token)
  const lines = [`Send on chain ${chain(params.chainId)}`, `Token: ${sent}`, from]
  let burns = false
  let toContract = false
  const contract = params.token.toLowerCase()
  for (const row of rows) {
    if (!isRow(row) || typeof row.to !== 'string' || !ADDRESS.test(row.to)) return null
    // A recipient carries only what is worded here.
    if (Object.keys(row).some((key) => !['to', 'amount', 'amountUsd'].includes(key))) return null
    const size = sendSize(row)
    if (!size) return null
    lines.push(`To ${addr(row.to)}: ${size}`)
    burns = burns || row.to.toLowerCase() === NATIVE
    toContract = toContract || (contract !== NATIVE && row.to.toLowerCase() === contract)
  }
  // Nobody holds the zero address: a send to it is a burn, typed on purpose
  // or by a form that filled in nothing. Said in words of its own, last.
  if (burns) lines.push('', BURN)
  // The token's address pasted where the recipient's goes: a common slip,
  // and the engine sends it. Said in words of its own too.
  if (toContract) lines.push('', TO_TOKEN_CONTRACT)
  for (const key of ['chainId', 'token', 'wallet']) used.add(key)
  if (params.initiator === 'manual') used.add('initiator')
  if (typeof params.note === 'string') {
    used.add('note')
    if (params.note) lines.push(`Note: "${remark(params.note)}"`)
  }
  return lines
}

/**
 * A bridge typed by the person. The request names what leaves and where it
 * goes; what arrives is priced by the gateway when it sends, and the request
 * holds it to nothing, which is said.
 */
function bridgeLines(params: Row, used: Set<string>): string[] | null {
  if (chain(params.chainId) === '?' || chain(params.toChainId) === '?') return null
  if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
  const sizes = (['amount', 'amountPct', 'amountUsd'] as const).filter(
    (key) => params[key] !== undefined && params[key] !== null,
  )
  const key = sizes[0]
  if (sizes.length !== 1 || !key) return null
  const size =
    key === 'amount'
      ? decimal(params.amount)
      : key === 'amountPct'
        ? pct(params.amountPct) && `${pct(params.amountPct)} of the balance`
        : usd(params.amountUsd) && `${usd(params.amountUsd)} worth`
  if (!size) return null
  const from = oneWallet(params.wallet)
  if (!from) return null
  for (const name of ['chainId', 'toChainId', 'token', key, 'wallet']) used.add(name)
  if (params.initiator === 'manual') used.add('initiator')
  const lines = [
    `Bridge from chain ${chain(params.chainId)} to chain ${chain(params.toChainId)}`,
    `Send: ${size} of ${token(params.token)}`,
    from,
    'Arrives: the same asset in the same wallet on the other chain',
  ]
  const least = params.minOutRaw
  if (least === undefined || least === null) {
    lines.push('Least that arrives: NOT NAMED (the gateway prices the bridge when it sends)')
  } else {
    if (typeof least !== 'string' || !/^\d{1,80}$/.test(least)) return null
    used.add('minOutRaw')
    lines.push(
      `Least that arrives: ${least} (in the arriving token's smallest unit); refused if the bridge commits to less`,
    )
  }
  const quoted = params.expectedOutRaw
  if (quoted !== undefined && quoted !== null) {
    if (typeof quoted !== 'string' || !/^\d{1,80}$/.test(quoted)) return null
    used.add('expectedOutRaw')
    lines.push(`Quoted: ${quoted} (same unit); refused if the bridge expects clearly less by now`)
  }
  if (typeof params.note === 'string') {
    used.add('note')
    if (params.note) lines.push(`Note: "${remark(params.note)}"`)
  }
  return lines
}

const given = (value: unknown): boolean => value !== undefined && value !== null

/**
 * A price line as it is sent: a number is dollars, text is the gateway's own
 * notation ("3800", "-10%": a percent is taken from the price when the
 * request arrives) and is shown as written.
 */
function priceLine(value: unknown): string | null {
  if (typeof value === 'number') return usd(value)
  if (typeof value !== 'string' || !/^[+-]?\d+(\.\d+)?%?$/.test(value.trim())) return null
  const v = value.trim()
  return v.endsWith('%') ? `${v} from the price when this arrives` : `$${v}`
}

/** What every standing order may also carry: the wallet, slippage, how long it lasts, its name. */
function standingTail(params: Row, used: Set<string>, lasts: boolean): string[] | null {
  const lines: string[] = []
  const from = oneWallet(params.wallet)
  if (!from) return null
  used.add('wallet')
  lines.push(from)
  if (given(params.slippagePct)) {
    const slip = pct(params.slippagePct)
    if (!slip) return null
    used.add('slippagePct')
    lines.push(`Slippage: up to ${slip}`)
  }
  if (lasts) {
    if (given(params.validForSeconds)) {
      const span = every(params.validForSeconds)
      if (!span) return null
      used.add('validForSeconds')
      lines.push(`Valid for: ${span}`)
    } else lines.push('Valid: until it fires or is stopped')
  }
  if (given(params.name)) {
    if (typeof params.name !== 'string') return null
    used.add('name')
    if (params.name) lines.push(`Name: "${text(params.name, 80)}"`)
  }
  if (params.initiator === 'manual') used.add('initiator')
  return lines
}

/** What the other side of a standing order is paid in, when the request names it. */
function quoteLine(params: Row, used: Set<string>, word: string): string | null {
  // As the gateway fills it in (`trading/service.py`): the chain's USDC, or
  // the chain's own coin when the token is that USDC itself.
  if (!given(params.quote))
    return `${word}: NOT NAMED (the gateway uses the chain's USDC, or the chain's own coin when the token is that USDC)`
  if (typeof params.quote !== 'string' || !ADDRESS.test(params.quote)) return null
  used.add('quote')
  return `${word}: ${token(params.quote)}`
}

/** A liquidity position's number, as the gateway takes it: digits, with or without "#". */
function positionId(value: unknown): string | null {
  const digits =
    typeof value === 'number' && Number.isSafeInteger(value)
      ? String(value)
      : typeof value === 'string'
        ? value.trim().replace(/^#/, '')
        : ''
  return /^[1-9]\d{0,77}$/.test(digits) ? `#${digits}` : null
}

/** Every liquidity write only creates an order, which the engine parks for approval. */
const LP_WAITS = 'This creates an order. Nothing moves until that order is approved.'

/** What a token amount is of, in a deposit into a position that exists. */
const LP_TOP_UP_BASE =
  "of the position's base token (which of its pool's two that is, the gateway decides, whatever token is named here; the order names it by address before anything moves)"
const LP_TOP_UP_QUOTE =
  "of the position's other token (the one the gateway does not take as its base; the order names it by address before anything moves)"

/** A range as it is sent, with what the gateway's notation means beside it. */
function lpRange(value: unknown): string | null {
  const unnamed = "Range: NOT NAMED (the gateway's default: 20% either side of the price)"
  if (!given(value)) return unnamed
  if (typeof value !== 'string') return null
  const written = value.trim().toLowerCase()
  // As `lp_write.parse_range` reads it: nothing written is the default,
  // and a bare `above` or `below` is 20%.
  if (written === '') return unnamed
  if (written === 'full') return 'Range: the full range'
  const bare = /^(above|below):?$/.exec(written)
  const match = bare
    ? [written, bare[1], '20']
    : /^(pct|above|below):(\d+(?:\.\d+)?)%?$/.exec(written)
  if (!match) return `Range: ${raw(value)} (as written)`
  const width = bare ? "20% (the gateway's default width)" : `${match[2]}%`
  if (match[1] === 'pct') return `Range: ${width} either side of the price when it is sent`
  return match[1] === 'above'
    ? `Range: from just above the price, up ${width} (the deposit is all the token)`
    : `Range: from just below the price, down ${width} (the deposit is all the paired token)`
}

/**
 * A fee tier as the gateway reads what is written (`lp.parse_fee`): with a
 * `%`, or as a bare number below 100, it is a percent; a whole number of 100
 * or more is the pool's own unit, a hundredth of a basis point, so `500` is
 * 0.05% and `100` is 0.01%. Null for what the gateway would refuse.
 */
function lpFee(value: unknown): string | null {
  if (typeof value !== 'string' && typeof value !== 'number') return null
  const written = String(value).trim().toLowerCase()
  if (written === 'dynamic') return "dynamic (set by the pool's hook on each swap)"
  const percent = written.endsWith('%')
  const figure = percent ? written.slice(0, -1).trim() : written
  if (!/^\d+(\.\d+)?$/.test(figure)) return null
  const number = Number(figure)
  const pips = !percent && number >= 100 && Number.isInteger(number) ? number : number * 10_000
  const fee = Math.round(pips)
  if (Math.abs(pips - fee) > 1e-6 || fee <= 0) return null
  return `${exactNumber(fee / 10_000)}% (${fee} in the pool's units; written as ${JSON.stringify(text(String(value), 20))})`
}

/** A Uniswap V4 pool id, whole: the 32-byte hash of the pool's key. */
const LP_POOL_ID = /^0x[0-9a-fA-F]{64}$/

/** A deposit into a liquidity position: a new one, or one that exists. */
function lpAddLines(params: Row, used: Set<string>): string[] | null {
  if (chain(params.chainId) === '?') return null
  used.add('chainId')
  const lines: string[] = []
  // A pool id beside the token pins the pool (`lp_write._pick_pool`): the
  // gateway deposits into that pool or refuses. Alone it would be another
  // name for the token, which the gateway does not take in a signed request.
  let pinned: string | null = null
  if (given(params.poolId)) {
    if (typeof params.poolId !== 'string' || !LP_POOL_ID.test(params.poolId)) return null
    if (!given(params.token) && !given(params.toPosition)) return null
    used.add('poolId')
    pinned = params.poolId.toLowerCase()
  }
  if (given(params.toPosition)) {
    const position = positionId(params.toPosition)
    if (!position) return null
    used.add('toPosition')
    lines.push(`Add to the liquidity position ${position} on chain ${chain(params.chainId)}`)
  } else lines.push(`Open a liquidity position on chain ${chain(params.chainId)}`)
  if (given(params.token)) {
    if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
    used.add('token')
    const own = (value: string): string =>
      value.toLowerCase() === NATIVE ? token(value) : addr(value)
    lines.push(`Token: ${own(params.token)}`)
    if (pinned && !given(params.toPosition))
      lines.push(
        `Pool: ${pinned} (pinned: the deposit goes into this pool, or the gateway refuses it)`,
      )
    if (given(params.quote)) {
      if (typeof params.quote !== 'string' || !ADDRESS.test(params.quote)) return null
      used.add('quote')
      lines.push(`Paired with: ${own(params.quote)}`)
    } else if (!given(params.toPosition))
      lines.push(
        pinned
          ? "Paired with: the pinned pool's other token (the order names it by address before anything moves)"
          : 'Paired with: NOT NAMED (the gateway picks the pool, and with it the other token)',
      )
    // A position has its pool already (`lp_write.plan_add`): nothing is
    // picked, and a token named here only has to be one of that pool's two.
    if (given(params.toPosition))
      lines.push(
        "Pool: the position's own (the gateway refuses this if a token named here is not one of its two)",
      )
  } else if (!given(params.toPosition)) return null
  if (pinned && given(params.toPosition))
    lines.push(`Pool id: ${pinned} (the gateway refuses this if the position is not in that pool)`)
  if (given(params.feePct)) {
    const fee = lpFee(params.feePct)
    if (!fee) return null
    used.add('feePct')
    lines.push(`Fee tier: ${fee}`)
  } else if (!given(params.toPosition))
    lines.push(
      pinned
        ? "Fee tier: the pinned pool's own"
        : 'Fee tier: NOT NAMED (the gateway picks the pool)',
    )
  let sized = false
  if (given(params.usd)) {
    const total = usd(params.usd)
    if (!total) return null
    used.add('usd')
    lines.push(`Deposit: about ${total} in total, across both tokens`)
    sized = true
  }
  // A new position is laid out around the token it names (`_pick_pool`), so
  // an amount is of that token or of the one paired with it. A position that
  // exists is not: the gateway lays its pool out itself (`_position`, with no
  // regard for a token named here), so which token an amount is of is the
  // gateway's to say, and the Token line above must not be read as saying it.
  const topUp = given(params.toPosition)
  for (const [key, word] of [
    ['amountBase', topUp ? LP_TOP_UP_BASE : 'of the token'],
    ['amountQuote', topUp ? LP_TOP_UP_QUOTE : 'of the paired token'],
  ] as const) {
    if (!given(params[key])) continue
    const amount = params[key]
    if (typeof amount !== 'string' || !/^\d+(\.\d+)?$/.test(amount.trim())) return null
    used.add(key)
    lines.push(`Deposit: ${amount.trim()} ${word}`)
    sized = true
  }
  if (!sized) return null
  if (!given(params.toPosition) || given(params.range)) {
    const range = lpRange(params.range)
    if (!range) return null
    if (given(params.range)) used.add('range')
    lines.push(range)
  }
  if (!given(params.wallet) && given(params.toPosition)) {
    // As the gateway reads it: no wallet named, the position's owner pays.
    lines.push('From: the wallet that owns the position (none is named)')
    used.add('wallet')
  } else {
    const from = oneWallet(params.wallet)
    if (!from) return null
    used.add('wallet')
    lines.push(from)
  }
  if (given(params.slippagePct)) {
    const slip = pct(params.slippagePct)
    if (!slip) return null
    used.add('slippagePct')
    lines.push(`Slippage: up to ${slip}`)
  }
  if (params.initiator === 'manual') used.add('initiator')
  return [...lines, LP_WAITS]
}

/** A recurring buy created by the person: it starts buying without another approval. */
function dcaCreateLines(params: Row, used: Set<string>): string[] | null {
  if (chain(params.chainId) === '?') return null
  if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
  const each = usd(params.usdPerRun)
  const span = every(params.everySeconds)
  if (!each || !span) return null
  if (!given(params.capUsd) && !given(params.runsMax)) return null
  for (const key of ['chainId', 'token', 'usdPerRun', 'everySeconds']) used.add(key)
  // A recurring buy is paid in the chain's USDC when it names nothing;
  // unlike a trigger it has no second choice (buying that USDC is refused).
  const pay = given(params.quote)
    ? quoteLine(params, used, 'Pay with')
    : "Pay with: NOT NAMED (the gateway uses the chain's USDC)"
  if (!pay) return null
  const lines = [
    `Start a recurring buy on chain ${chain(params.chainId)}`,
    `Buy: ${token(params.token)}`,
    pay,
    `Each run: ${each}`,
    `Every: ${span}`,
  ]
  if (given(params.capUsd)) {
    const cap = usd(params.capUsd)
    if (!cap) return null
    used.add('capUsd')
    lines.push(`Total cap: ${cap}`)
  } else lines.push('Total cap: NONE (only the run limit ends it)')
  if (given(params.runsMax)) {
    const runs = params.runsMax
    if (typeof runs !== 'number' || !Number.isSafeInteger(runs) || runs <= 0) return null
    used.add('runsMax')
    lines.push(`Run limit: ${runs}`)
  }
  if (given(params.maxPriceUsd)) {
    const guard = usd(params.maxPriceUsd)
    if (!guard) return null
    used.add('maxPriceUsd')
    lines.push(`Only below: ${guard}`)
  } else lines.push('Price guard: NONE (buys at any price)')
  if (given(params.startNow)) {
    if (typeof params.startNow !== 'boolean') return null
    used.add('startNow')
  }
  lines.push(params.startNow === false ? 'First buy: after one interval' : 'First buy: at once')
  const tail = standingTail(params, used, false)
  return tail && [...lines, ...tail]
}

/** How much a trigger or a bracket moves, from the one size the request names. */
function standingSize(params: Row, used: Set<string>): string | null | undefined {
  const sizes = (['amountUsd', 'amountPct', 'amount'] as const).filter((key) => given(params[key]))
  if (sizes.length === 0) return undefined
  const key = sizes[0]
  if (sizes.length !== 1 || !key) return null
  const size =
    key === 'amountUsd'
      ? usd(params.amountUsd) && `${usd(params.amountUsd)} worth`
      : key === 'amountPct'
        ? pct(params.amountPct) && `${pct(params.amountPct)} of the balance`
        : decimal(params.amount)
  if (!size) return null
  used.add(key)
  return size
}

const TRIGGER_WHEN: Readonly<Record<string, string>> = {
  below: 'falls to or below',
  above: 'rises to or above',
}

/** A price trigger created by the person: it is armed at once. */
function triggerCreateLines(params: Row, used: Set<string>): string[] | null {
  if (chain(params.chainId) === '?') return null
  if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
  const kind = params.kind
  const direction = params.direction
  if (kind !== 'sell' && kind !== 'buy' && kind !== 'alert') return null
  let when: string
  if (direction === 'trail') {
    const trail = pct(params.trailPct)
    if (!trail || kind === 'buy' || given(params.price)) return null
    used.add('trailPct')
    when = `falls ${trail} from its highest price since this is armed`
  } else {
    const word = typeof direction === 'string' ? TRIGGER_WHEN[direction] : undefined
    const price = priceLine(params.price)
    if (!word || !price || given(params.trailPct)) return null
    used.add('price')
    when = `${word} ${price}`
  }
  const size = standingSize(params, used)
  if (size === null) return null
  let then: string
  if (kind === 'alert') {
    if (size !== undefined) return null
    then = 'Then: only notify (no order is sent)'
  } else if (kind === 'buy') {
    if (!size || !given(params.amountUsd)) return null
    then = `Then: BUY ${size} of it`
  } else {
    if (!size) return null
    then = `Then: SELL ${size} of it`
  }
  for (const key of ['chainId', 'token', 'kind', 'direction']) used.add(key)
  const lines = [
    `Arm a price trigger on chain ${chain(params.chainId)}`,
    `When: the price of ${token(params.token)} ${when}`,
    then,
  ]
  if (kind !== 'alert') {
    const quote = quoteLine(params, used, kind === 'buy' ? 'Pay with' : 'Sell for')
    if (!quote) return null
    lines.push(quote)
  }
  const tail = standingTail(params, used, true)
  return tail && [...lines, ...tail]
}

/** A bracket created by the person: a take-profit and a stop on one position, armed at once. */
function bracketCreateLines(params: Row, used: Set<string>): string[] | null {
  if (chain(params.chainId) === '?') return null
  if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
  const kind = given(params.kind) ? params.kind : 'sell'
  if (kind !== 'sell' && kind !== 'alert') return null
  const take = priceLine(params.takeProfit)
  if (!take) return null
  let stop: string
  if (given(params.stopLoss)) {
    const line = priceLine(params.stopLoss)
    if (!line || given(params.trailPct)) return null
    used.add('stopLoss')
    stop = `Stop loss: at or below ${line}`
  } else {
    const trail = pct(params.trailPct)
    if (!trail) return null
    used.add('trailPct')
    stop = `Stop loss: trailing, ${trail} below the highest price since this is armed`
  }
  const size = standingSize(params, used)
  if (size === null) return null
  for (const key of ['chainId', 'token', 'kind', 'takeProfit']) used.add(key)
  const lines = [
    `Arm a bracket on chain ${chain(params.chainId)} for ${token(params.token)}`,
    `Take profit: at or above ${take}`,
    stop,
    'Whichever fires first cancels the other.',
  ]
  if (kind === 'alert') {
    if (size !== undefined || given(params.tpPct)) return null
    lines.push('Then: only notify (no order is sent)')
  } else {
    lines.push(
      size
        ? `Then: SELL ${size}`
        : 'Then: SELL ALL of the balance (no size is named, and the gateway then sells 100%)',
    )
    if (given(params.tpPct)) {
      const share = pct(params.tpPct)
      if (!share) return null
      used.add('tpPct')
      lines.push(`Take-profit share (tpPct): ${share}`)
    }
    const quote = quoteLine(params, used, 'Sell for')
    if (!quote) return null
    lines.push(quote)
  }
  const tail = standingTail(params, used, true)
  return tail && [...lines, ...tail]
}

/**
 * A signed request that is not an approval, from its own params. Null for a
 * method, or params, there are no words for here.
 */
/**
 * A decision about what the gateway learned from the owner's conversations
 * (`learning.preferences.update`). Every action carries `confirmed: true` and
 * the revision the console reviewed: a guard, not a term, so it is not shown.
 * The text an accept adds was shown in full by the console before this.
 */
function learningLines(
  params: Row,
  used: Set<string>,
  id: (field: string) => string,
): SignTerms | null {
  if (params.confirmed !== true || typeof params.revision !== 'string' || !params.revision) {
    return null
  }
  used.add('action')
  used.add('confirmed')
  used.add('revision')
  switch (params.action) {
    case 'enable':
      return {
        reason: 'turn on learning from your conversations on your AgentOS gateway',
        lines: [
          'Turn on learning: the gateway starts noting habits that repeat across your own conversations.',
          'Nothing new it learns reaches an agent until you accept it.',
          // Turning off keeps accepted preferences, inert; turning on revives them.
          'Preferences you accepted earlier and did not revoke apply again at once.',
        ],
      }
    case 'disable':
      return {
        reason: 'turn off learning on your AgentOS gateway and delete its waiting suggestions',
        lines: [
          'Turn off learning: the gateway stops noting new habits.',
          'Delete every suggestion waiting for review and the progress toward new ones; turning learning back on starts counting from zero.',
          'Accepted preferences are kept, but agents stop using them while learning is off.',
        ],
      }
    case 'clear':
      return {
        reason: 'delete everything learning recorded on your AgentOS gateway',
        lines: [
          'Delete every suggestion, accepted preference and dismissed pattern that learning recorded.',
        ],
      }
    case 'accept': {
      const which = id('id')
      return {
        reason: `accept the learned suggestion ${which}`,
        lines: [
          `Accept the learned suggestion ${which}: its text, as reviewed, reaches that agent's context on your own turns.`,
          'A correction replaces the preference it names.',
        ],
      }
    }
    case 'dismiss': {
      const which = id('id')
      return {
        reason: `dismiss the learned suggestion ${which}`,
        lines: [`Dismiss the learned suggestion ${which}: it is not suggested again.`],
      }
    }
    case 'revoke': {
      const which = id('id')
      return {
        reason: `revoke the learned preference ${which}`,
        lines: [
          `Revoke the learned preference ${which}: it no longer reaches the agent.`,
          'A correction waiting to replace it, if any, is removed too.',
        ],
      }
    }
    case 'edit': {
      const which = id('id')
      const variant = params.variant
      if (typeof variant !== 'string' || !variant.trim()) return null
      used.add('variant')
      // As JSON, escaped to ASCII: a quote or a newline in it cannot end the line.
      return {
        reason: `change the learned suggestion ${which}`,
        lines: [`Change the learned suggestion ${which} to the variant ${shown(variant, 200)}.`],
      }
    }
    default:
      return null
  }
}

function describeOther(method: string, params: Row): SignTerms | null {
  const used = new Set<string>()
  // The thing a request acts on, by its id. One that names none (or not as
  // text) acts on nothing that can be shown: it has no words.
  let unnamed = false
  const id = (field: string): string => {
    used.add(field)
    const value = params[field]
    if (typeof value !== 'string' || !value.trim() || value.length > 80) unnamed = true
    return text(value, 80) || '?'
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
    case 'trading.dca.create': {
      const lines = dcaCreateLines(params, used)
      if (!lines) return null
      terms = {
        reason: `start a recurring buy on chain ${chain(params.chainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.trigger.create': {
      const lines = triggerCreateLines(params, used)
      if (!lines) return null
      terms = {
        reason: `arm a price trigger on chain ${chain(params.chainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.bracket.create': {
      const lines = bracketCreateLines(params, used)
      if (!lines) return null
      terms = {
        reason: `arm a bracket on chain ${chain(params.chainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.lp.collect': {
      const position = positionId(params.tokenId)
      if (chain(params.chainId) === '?' || !position) return null
      used.add('chainId')
      used.add('tokenId')
      if (params.initiator === 'manual') used.add('initiator')
      const lines = [
        `Collect the fees of the liquidity position ${position} on chain ${chain(params.chainId)}`,
      ]
      if (given(params.allowEmpty)) {
        if (typeof params.allowEmpty !== 'boolean') return null
        used.add('allowEmpty')
        if (params.allowEmpty) lines.push('Even when there is nothing to collect')
      }
      terms = {
        reason: `collect the fees of the liquidity position ${position} on chain ${chain(params.chainId)}`,
        lines: [...lines, LP_WAITS],
      }
      break
    }
    case 'trading.lp.remove': {
      const position = positionId(params.tokenId)
      if (chain(params.chainId) === '?' || !position) return null
      used.add('chainId')
      used.add('tokenId')
      if (params.initiator === 'manual') used.add('initiator')
      let share = 'all'
      if (given(params.pct)) {
        const part = params.pct
        if (typeof part !== 'number' || !(part > 0 && part <= 100)) return null
        used.add('pct')
        if (part < 100) share = `${num(part)}%`
      }
      const lines = [
        `Remove ${share} of the liquidity position ${position} on chain ${chain(params.chainId)}`,
      ]
      if (given(params.slippagePct)) {
        const slip = pct(params.slippagePct)
        if (!slip) return null
        used.add('slippagePct')
        lines.push(`Slippage: up to ${slip}`)
      }
      terms = {
        reason: `remove ${share} of the liquidity position ${position} on chain ${chain(params.chainId)}`,
        lines: [...lines, LP_WAITS],
      }
      break
    }
    case 'trading.lp.add': {
      const lines = lpAddLines(params, used)
      if (!lines) return null
      terms = {
        reason: `add liquidity on chain ${chain(params.chainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.dca.run':
      terms = {
        reason: `run the recurring buy ${id('mandateId')} now`,
        lines: [`Run the recurring buy ${id('mandateId')} now: one buy, at its terms.`],
      }
      break
    case 'trading.trigger.fire':
      terms = {
        reason: `fire the trigger ${id('triggerId')} now`,
        lines: [`Fire the trigger ${id('triggerId')} now, whatever the price is.`],
      }
      break
    case 'trading.bracket.fire': {
      // No leg named: the gateway fires the one nearest to the price.
      const leg = !given(params.leg)
        ? 'nearest'
        : params.leg === 'tp'
          ? 'take-profit'
          : params.leg === 'sl'
            ? 'stop-loss'
            : null
      if (!leg) return null
      used.add('leg')
      terms = {
        reason: `fire the ${leg} leg of the bracket ${id('bracketId')} now`,
        lines: [
          `Fire the ${leg} leg of the bracket ${id('bracketId')} now, whatever the price is.`,
        ],
      }
      break
    }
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
    case 'wallet.setup':
    case 'wallet.setUnlockMode': {
      // The password travels beside the signature; what is signed is the mode.
      const key = method === 'wallet.setup' ? 'unlockMode' : 'mode'
      const mode = params[key]
      if (method === 'wallet.setUnlockMode' && !given(mode)) return null
      if (given(mode) && mode !== 'auto' && mode !== 'manual') return null
      if (given(mode)) used.add(key)
      const how =
        mode === 'auto'
          ? 'Unlock mode: auto (the gateway keeps the password on its disk and unlocks by itself)'
          : mode === 'manual'
            ? 'Unlock mode: manual (the password is asked again after each gateway start)'
            : "Unlock mode: NOT NAMED, so auto (the gateway keeps the password on its disk and unlocks by itself) unless the gateway's [trading] unlock_mode is manual"
      terms =
        method === 'wallet.setup'
          ? {
              reason: 'create the wallet vault on this gateway',
              lines: [
                'Create the wallet vault on this gateway, under the password sent with this.',
                how,
              ],
            }
          : {
              reason: `set the wallet vault's unlock mode to ${String(mode)}`,
              lines: ['Change how the wallet vault unlocks.', how],
            }
      break
    }
    case 'wallet.changePassword':
      terms = {
        reason: 'change the password of the wallet vault',
        lines: [
          'Change the password of the wallet vault.',
          'Every wallet in it is encrypted again under the new password.',
        ],
      }
      break
    case 'wallet.create':
    case 'wallet.createBatch':
    case 'wallet.import':
    case 'wallet.importBatch': {
      let first: string
      if (method === 'wallet.createBatch') {
        const count = params.count
        if (typeof count !== 'number' || !Number.isSafeInteger(count)) return null
        if (count <= 0 || count > MAX_NEW_WALLETS) return null
        used.add('count')
        first = `Create ${count} new wallet${count === 1 ? '' : 's'} in the vault.`
      } else if (method === 'wallet.create') first = 'Create one new wallet in the vault.'
      else if (method === 'wallet.import')
        first = 'Import one wallet into the vault, from the key sent with this.'
      else first = 'Import wallets into the vault, from the private keys sent with this.'
      const lines = [first]
      if (given(params.label)) {
        if (typeof params.label !== 'string') return null
        used.add('label')
        if (params.label) lines.push(`Name: "${remark(params.label)}"`)
      }
      lines.push('The keys are kept on this gateway. No money moves.')
      terms = {
        reason: `${method.startsWith('wallet.create') ? 'create' : 'import'} a wallet in the vault`,
        lines,
      }
      break
    }
    case 'wallet.rename': {
      if (typeof params.address !== 'string' || !ADDRESS.test(params.address)) return null
      if (typeof params.label !== 'string' || !params.label) return null
      used.add('address')
      used.add('label')
      terms = {
        reason: 'rename a wallet',
        lines: [
          `Rename wallet ${addr(params.address)}`,
          `New name: "${remark(params.label)}"`,
          'No money moves.',
        ],
      }
      break
    }
    case 'wallet.setPrimary': {
      if (typeof params.address !== 'string' || !ADDRESS.test(params.address)) return null
      used.add('address')
      terms = {
        reason: 'change the primary wallet',
        lines: [
          `Make wallet ${addr(params.address)} the primary wallet.`,
          'A request that names no wallet uses the primary one.',
        ],
      }
      break
    }
    case 'wallet.remove':
    case 'wallet.removeBatch': {
      const listed = method === 'wallet.remove' ? [params.address] : params.addresses
      if (!Array.isArray(listed) || listed.length === 0 || listed.length > MAX_RECIPIENTS)
        return null
      // Each wallet once, however often and in whatever case it is written.
      const gone: string[] = []
      const seen = new Set<string>()
      for (const one of listed) {
        if (typeof one !== 'string' || !ADDRESS.test(one)) return null
        if (seen.has(one.toLowerCase())) continue
        seen.add(one.toLowerCase())
        gone.push(addr(one))
      }
      used.add(method === 'wallet.remove' ? 'address' : 'addresses')
      const many = gone.length > 1
      terms = {
        reason: `REMOVE ${many ? `${gone.length} wallets` : 'a wallet'} from the vault`,
        lines: [
          `REMOVE ${many ? `${gone.length} wallets` : 'one wallet'} from the vault:`,
          ...gone,
          `${many ? 'Their keys are' : 'Its key is'} deleted from this gateway. Without a backup of ${many ? 'a' : 'the'} key, what that wallet holds cannot be moved again.`,
          `${many ? 'Their' : 'Its'} recurring buys, triggers and brackets end with ${many ? 'them' : 'it'}.`,
        ],
      }
      break
    }
    case 'work.change.approve': {
      const attempt = whole(params.attempt)
      const { commit, approvalDigest } = params
      if (attempt === null || attempt < 1) return null
      if (typeof commit !== 'string' || !/^[0-9a-f]{40,64}$/.test(commit)) return null
      if (typeof approvalDigest !== 'string' || !HEX_64.test(approvalDigest)) return null
      for (const field of ['attempt', 'commit', 'approvalDigest']) used.add(field)
      const change = `change ${attempt} of the GitHub ticket ${id('ticketId')}`
      terms = {
        reason: `publish ${change}`,
        lines: [
          `PUBLISH ${change}: push its commit to the agent's fork, and open or update a draft pull request.`,
          `Commit: ${commit}`,
          `Digest: ${approvalDigest}. It covers the commit, where it goes, every text that becomes public and how the check ended.`,
        ],
      }
      break
    }
    case 'work.change.revise': {
      const attempt = whole(params.attempt)
      if (attempt === null || attempt < 1) return null
      if (typeof params.note !== 'string' || !params.note.trim()) return null
      for (const field of ['attempt', 'note']) used.add(field)
      const change = `change ${attempt} of the GitHub ticket ${id('ticketId')}`
      terms = {
        reason: `ask the agent for another version of ${change}`,
        lines: [
          `Ask the agent for another version of ${change}.`,
          // The request does not say whether it was pushed: words for both cases.
          "Nothing more of this one is published. If its commit was pushed already, it stays public in the agent's fork.",
          // Whole: every character can take six once it is spelled out.
          `Your words, which start its next run: "${text(params.note, 24_000)}"`,
        ],
      }
      break
    }
    case 'wallet.unlock':
      // The password is not in the signed params (it travels beside them,
      // bound by its commitment), so an unlock has no params at all: one
      // that carries any is not this.
      if (Object.keys(params).length > 0) return null
      terms = {
        reason: 'unlock the wallet vault on your AgentOS gateway',
        lines: [
          'Unlock the wallet vault on your AgentOS gateway.',
          'While it is unlocked, orders you approve can be signed with its wallets.',
          'The vault password you typed is sent with this request, bound to its signature, and is not shown here.',
        ],
      }
      break
    case 'wallet.export': {
      // As the gateway reads it: nothing named is the keystore. What is
      // named must be one of the two words exactly: the gateway trims what
      // is written, so a "privateKey " read loosely here would be worded as
      // a keystore and answered with the key.
      const format = params.format ?? 'keystore'
      if (format !== 'keystore' && format !== 'privateKey') return null
      used.add('format')
      const what = format === 'privateKey' ? 'PRIVATE KEY' : 'keystore'
      if (typeof params.address !== 'string' || !ADDRESS.test(params.address)) return null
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
    case 'trading.swap': {
      const lines = swapLines(params, used)
      if (!lines) return null
      terms = { reason: `swap on chain ${chain(params.chainId)}, shown before this`, lines }
      break
    }
    case 'trading.send': {
      const lines = sendLines(params, used)
      if (!lines) return null
      terms = {
        reason: lines.includes(BURN)
          ? `DESTROY tokens on chain ${chain(params.chainId)} by sending them to the zero address`
          : lines.includes(TO_TOKEN_CONTRACT)
            ? `send tokens on chain ${chain(params.chainId)} TO THE TOKEN'S OWN CONTRACT, shown before this`
            : `send tokens on chain ${chain(params.chainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.bridge.create': {
      const lines = bridgeLines(params, used)
      if (!lines) return null
      terms = {
        reason: `bridge from chain ${chain(params.chainId)} to chain ${chain(params.toChainId)}, shown before this`,
        lines,
      }
      break
    }
    case 'trading.allowances.revoke': {
      if (chain(params.chainId) === '?') return null
      if (typeof params.token !== 'string' || !ADDRESS.test(params.token)) return null
      if (typeof params.spender !== 'string' || !ADDRESS.test(params.spender)) return null
      const from = oneWallet(params.wallet)
      if (!from) return null
      for (const key of ['chainId', 'token', 'spender', 'wallet']) used.add(key)
      if (params.initiator === 'manual') used.add('initiator')
      terms = {
        reason: `revoke a spending approval on chain ${chain(params.chainId)}`,
        lines: [
          `Revoke on chain ${chain(params.chainId)}: set to zero what a spender may take`,
          `Spender: ${addr(params.spender)}`,
          `Of: ${token(params.token)}`,
          from,
        ],
      }
      break
    }
    case 'trading.tokens.hide': {
      if (chain(params.chainId) === '?') return null
      if (typeof params.address !== 'string' || !ADDRESS.test(params.address)) return null
      const hidden = params.hidden === undefined ? true : params.hidden
      if (typeof hidden !== 'boolean') return null
      for (const key of ['chainId', 'address', 'hidden']) used.add(key)
      terms = {
        reason: `${hidden ? 'hide' : 'show'} a token in the portfolio`,
        lines: [
          `${hidden ? 'Hide' : 'Show'} ${token(params.address)} on chain ${chain(params.chainId)} in the portfolio.`,
          'No money moves.',
        ],
      }
      break
    }
    case 'learning.preferences.update': {
      const described = learningLines(params, used, id)
      if (!described) return null
      terms = described
      break
    }
    case 'config.set':
    case 'config.patch':
    case 'config.apply':
      return describeConfig(method, params)
    case 'env.set':
    case 'env.unset':
    case 'env.reveal':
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
            'Its value, as you typed it, is sent with this request, bound to its signature, and is not shown here.',
            'Agents and tools on the gateway can use it from then on.',
          ],
        }
      } else if (method === 'env.unset') {
        terms = {
          reason: `remove the variable ${name} from your AgentOS gateway`,
          lines: [`Remove the environment variable ${name} from your gateway's .env file.`],
        }
      } else if (method === 'env.reveal') {
        terms = {
          reason: `show the value of the variable ${name} from your AgentOS gateway`,
          lines: [
            `Show the value of the environment variable ${name}, as your gateway holds it.`,
            'The gateway sends it to this browser in clear, and this page shows it on screen.',
            'Nothing on the gateway changes.',
          ],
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
  if (unnamed) return null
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
const HEX_64 = /^[0-9a-f]{64}$/
const ELEVATIONS: Readonly<Record<string, readonly string[]>> = {
  elevatedMode: ['on', 'bypass', 'full'],
  permissionMode: ['ask', 'auto', 'bypass'],
}

/** Said of a prompt whose request names a command and a different argument list. */
export const TWO_COMMANDS =
  'THIS REQUEST NAMES A COMMAND AND, APART FROM IT, A LIST OF ARGUMENTS THAT IS NOT THAT COMMAND. WHICH OF THE TWO RUNS IS UP TO THE PROGRAM THAT ASKED: READ BOTH.'

interface CommandShown {
  /** Its whole length, in characters as the gateway counts them (code points). */
  length: number
  digest: string
  lines: (label: string) => string[]
}

/**
 * A command as the gateway's terms carry it (`command`, `commandChars`,
 * `commandDigest`, and `commandEnd` when it was cut), or null for a shape
 * the gateway does not write.
 */
function commandShown(c: Row, rest: string): CommandShown | null {
  const length = whole(c.commandChars)
  if (typeof c.command !== 'string' || typeof c.commandDigest !== 'string') return null
  if (length === null || length < 0) return null
  // Characters as the gateway counts them: code points, not UTF-16 units.
  const command = Array.from(c.command)
  // A command the gateway cut names its whole length and hash, and carries
  // its end; one it did not cut is as long as it says and carries no end.
  const ending = Object.hasOwn(c, 'commandEnd') ? c.commandEnd : undefined
  if (length < command.length || (length > 0 && !HEX_64.test(c.commandDigest))) return null
  if (length === command.length ? ending !== undefined : typeof ending !== 'string' || !ending)
    return null
  const end = Array.from(typeof ending === 'string' ? ending : '')
  // The kept start and the kept end overlap in a command just over the
  // gateway's cut; what is shown (the first 800 and that end) never does.
  if (end.length > COMMAND_END_SHOWN) return null
  return {
    length,
    digest: c.commandDigest,
    lines: (label) => {
      if (length <= MAX_COMMAND_SHOWN) return [`${label}: ${ascii(command.join(''))}`]
      // Its two ends. Of a command the page holds whole, the end is its own
      // last characters; of one the gateway cut, the end the gateway kept.
      const start = command.slice(0, COMMAND_START_SHOWN)
      const last = end.length ? end : command.slice(-COMMAND_END_SHOWN)
      return [
        `${label}: ${exactNumber(length)} characters, too long to show whole; ${rest}.`,
        `It starts: ${ascii(start.join(''))}`,
        `(${plural(length - start.length - last.length, 'character is', 'characters are')} left out here)`,
        `It ends: ${ascii(last.join(''))}`,
      ]
    },
  }
}

/** The modes an unlocked chat can run at, as the sheet and the lock chip name them. */
export const UNLOCK_MODES: Readonly<Record<string, string>> = {
  ask: 'Ask',
  auto: 'Auto',
  bypass: 'Bypass',
}

/** The longest chat key named on the sheet; a longer one is not signed. */
const MAX_CHAT_KEY_SHOWN = 200

/** A chat key as the sheet names it, or null for one it cannot show whole. */
function chatKey(value: unknown): string | null {
  if (typeof value !== 'string' || !value.trim() || value.length > MAX_CHAT_KEY_SHOWN) return null
  const shown = ascii(value)
  return shown === value ? shown : null
}

/** The gateway's bounds on `unlock_idle_minutes` and `unlock_max_hours`. */
const MAX_UNLOCK_IDLE_MINUTES = 24 * 60
const MAX_UNLOCK_HOURS = 7 * 24

const inRange = (value: unknown, max: number): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value > 0 && value <= max

/**
 * The lines of an unlock of `chat`, from the terms in the signed params
 * themselves (the gateway refuses them when they are not what it grants
 * now), or null for terms of a shape it does not take.
 */
function unlockLines(chat: string, mode: unknown, idle: unknown, hours: unknown): string[] | null {
  const name =
    typeof mode === 'string' && Object.hasOwn(UNLOCK_MODES, mode) ? UNLOCK_MODES[mode] : null
  if (!name || !inRange(idle, MAX_UNLOCK_IDLE_MINUTES) || !inRange(hours, MAX_UNLOCK_HOURS))
    return null
  const lines = [
    `Let this chat run commands and change files at this gateway's permission mode (${name}) until it has been idle for ${plural(idle, 'minute', 'minutes')}, and for ${plural(hours, 'hour', 'hours')} at most.`,
    `Chat: ${chat}, from this browser only.`,
  ]
  if (mode === 'bypass') lines.push('In Bypass, its commands run WITHOUT asking you.')
  else
    lines.push(
      'What that mode still asks about (a command that cannot be undone, a protected path) still asks.',
    )
  lines.push(
    'It does not unlock money, keys or settings: from this browser, trading and wallet writes, config, environment, skills, agents, schedules and pairing still ask for your passkey each time.',
    'Lock now ends it at once, as does signing out.',
  )
  return lines
}

const UNLOCK_PARAMS = new Set(['sessionKey', 'mode', 'idleMinutes', 'maxHours'])

/** What an answer to a prompt carries to also unlock its chat: the same terms. */
const PROMPT_UNLOCK_PARAMS = ['unlock', 'unlockMode', 'unlockIdleMinutes', 'unlockMaxHours']

/** `chat.unlock`: one chat and the terms it is unlocked on, all named in the signed params. */
function describeUnlock(params: Row): DescribedRequest {
  if (Object.keys(params).some((key) => !UNLOCK_PARAMS.has(key)))
    return { ok: false, reason: 'unsupported' }
  const key = chatKey(params.sessionKey)
  if (!key) return { ok: false, reason: 'unsupported' }
  const lines = unlockLines(key, params.mode, params.idleMinutes, params.maxHours)
  if (!lines) return { ok: false, reason: 'unsupported' }
  return {
    ok: true,
    reason: `unlock this chat until it has been idle for ${plural(params.idleMinutes as number, 'minute', 'minutes')}`,
    lines: ['UNLOCK this chat on your AgentOS gateway.', ...lines],
  }
}

/**
 * An answer to an approval prompt, from the prompt's canonical terms and the
 * answer's own params. `mismatch` for terms that are not this prompt's or
 * not of the shape the gateway writes; `unsupported` for an answer that
 * carries what there are no words for. An answer that also unlocks the chat
 * (`unlock: true`) is worded from the terms it signs beside it (`unlockMode`,
 * `unlockIdleMinutes`, `unlockMaxHours`), for `chat`: the chat the prompt
 * came from, as the gateway's queue names it.
 */
function describePrompt(
  method: string,
  params: Row,
  canonical: Row | null,
  chat: string | null,
): DescribedRequest {
  const plugin = method === 'plugin.approval.resolve'
  const known = new Set(
    (plugin
      ? ['id', 'approvalDigest', 'approved']
      : ['id', 'approvalDigest', 'approved', 'allowAlways', 'rememberIntent', 'payload'].concat(
          Object.keys(ELEVATIONS),
        )
    ).concat(PROMPT_UNLOCK_PARAMS),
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
  const rest = 'this signature covers all of it, and the approval card shows it'
  const command = commandShown(c, rest)
  if (!command) return { ok: false, reason: 'mismatch' }
  // A request that names a command and, apart from it, a list of arguments
  // that is not that command: the gateway sends the list too, and only then.
  let argv: CommandShown | null = null
  if (Object.hasOwn(c, 'argv')) {
    argv = isRow(c.argv) ? commandShown(c.argv, rest) : null
    if (!argv || !argv.length || !command.length || argv.digest === command.digest)
      return { ok: false, reason: 'mismatch' }
  }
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
  if (command.length) {
    if (argv) lines.push(TWO_COMMANDS)
    lines.push(...command.lines('Command'))
    if (argv) lines.push(...argv.lines('Argument list'))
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
  // Unlocking the chat comes only with a plain yes: not with a no, an
  // "always", or a mode of its own.
  const unlocks = PROMPT_UNLOCK_PARAMS.some((field) => params[field] !== undefined)
  if (unlocks) {
    const plain =
      params.unlock === true &&
      yes &&
      params.allowAlways !== true &&
      params.rememberIntent !== true &&
      Object.keys(ELEVATIONS).every((field) => params[field] === undefined)
    if (!plain) return { ok: false, reason: 'unsupported' }
    const key = chatKey(chat)
    const more = key
      ? unlockLines(key, params.unlockMode, params.unlockIdleMinutes, params.unlockMaxHours)
      : null
    if (!more) return { ok: false, reason: 'unsupported' }
    lines.push('Also: UNLOCK the chat this request came from.', ...more)
  }
  return {
    ok: true,
    reason: unlocks
      ? `allow ${tool ? `"${tool}"` : 'a request'} asked by an agent and unlock its chat, shown before this`
      : `${yes ? 'allow' : 'deny'} ${tool ? `"${tool}"` : 'a request'} asked by an agent, shown before this`,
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
 *
 * `chat` is the chat a prompt came from, as the gateway's queue names it:
 * an answer that also unlocks it (`unlock: true`) has no words without it.
 * The terms of an unlock are read from the signed params alone, so what the
 * sheet says is what is signed.
 */
export function describeRequest(
  method: string,
  params: Record<string, unknown>,
  canonical: Record<string, unknown> | null,
  chat: string | null = null,
): DescribedRequest {
  cut = false
  for (const name of secretParamNames(method)) {
    if (Object.hasOwn(params, name)) return { ok: false, reason: 'invalid' }
  }
  if (PROMPT_ANSWERS.has(method)) return describePrompt(method, params, canonical, chat)
  if (method === CHAT_UNLOCK) return describeUnlock(params)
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
