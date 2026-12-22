/**
 * The trading RPC contract (wallet.* / trading.*), as the gateway returns it.
 * Amounts are decimal strings in human units unless the key ends in `Raw`;
 * money is USD as a number or null when no price is known. Nothing here is
 * computed: every derived figure lives in logic.ts.
 */

export type ChainId = 8453 | 4663

export interface Token {
  chainId: number
  address: string
  symbol: string
  name: string
  decimals: number
  logoUrl: string | null
  native: boolean
  verified: boolean
  /** A Robinhood Stock Token (the engine's `stock_token`); older engines omit it. */
  stockToken?: boolean
}

export interface SearchToken extends Token {
  priceUsd: number | null
  liquidityUsd: number | null
}

export interface Wallet {
  address: string
  label: string
  primary: boolean
  createdAt: number
  chains: number[]
}

export interface Balance {
  chainId: number
  token: Token
  raw: string
  amount: string
  priceUsd: number | null
  valueUsd: number | null
  change24hPct: number | null
  /** When the engine last read this row from the chain (ms). */
  updatedAt?: number
  /** Junk the engine keeps out of the portfolio; only present when asked for. */
  hidden?: boolean
}

/**
 * How the engine's last chain read of one wallet/chain went. Anything but
 * `ok` means the amounts on that chain are the last good values, not fresh.
 */
export interface ChainRead {
  chainId: number
  wallet: string
  status: 'ok' | 'partial' | 'failed'
  reason: string | null
  readAt: number
}

export type OrderStatus =
  | 'quoted'
  | 'awaiting_approval'
  | 'approved'
  | 'rejected'
  | 'expired'
  | 'submitted'
  | 'confirmed'
  | 'failed'

export type Initiator = 'manual' | 'agent' | 'external'

/** A swap trades through a provider; a send moves one token to an address;
 *  a revoke sets an ERC-20 allowance to zero; the three `lp_*` kinds collect
 *  fees from, take liquidity out of, or put liquidity into a Uniswap V4
 *  position (docs/lp-write.md). Older engines omit `kind`. */
export type OrderKind =
  'swap' | 'send' | 'revoke' | 'lp_collect' | 'lp_remove' | 'lp_add' | 'bridge'

/** Where a bridge's destination fill stands, as the bridge reports it (docs/bridge.md). */
export type BridgeFillStatus = 'waiting' | 'pending' | 'success' | 'failure' | 'refund' | 'unknown'

/** The destination chain of a bridge, the same shape as the chain objects in `trade status`. */
export interface BridgeChain {
  chainId: number
  key: string
  name: string
  nativeSymbol?: string | null
  explorerUrl?: string | null
}

/**
 * The `bridge` block of a `kind: "bridge"` order: the same asset moving
 * from the origin chain (the order's `chainId`/`tokenIn`) to `destinationChain`
 * through the AgentOS DEX, which deposits into `source` (Relay or Across).
 * The deposit is the order's own tx; the destination tx arrives when the
 * bridge reports the fill.
 */
export interface BridgeInfo {
  originChainId: number
  destinationChainId: number
  destinationChain: BridgeChain | null
  /** The asset family crossing: ETH→ETH, or USD (USDC on Base ↔ USDG on Robinhood Chain). */
  asset: 'ETH' | 'USD' | string
  /** The bridge the AgentOS DEX chose: `relay` or `across`. */
  source?: string | null
  sourceLabel?: string | null
  /** False when the bridge does not promise a refund if the transfer fails. */
  refundGuaranteed?: boolean | null
  /** The AgentOS fee, in basis points of what leaves the wallet. */
  feeBps?: number | null
  requestId: string | null
  fillStatus: BridgeFillStatus | null
  feesUsd: number | null
  /** `relayerUsd` is what the bridge keeps, `appUsd` the AgentOS fee. */
  fees?: { gasUsd: number | null; relayerUsd: number | null; appUsd: number | null } | null
  /** Destination units per origin unit, as a decimal string; null when unknown. */
  rate?: string | number | null
  timeEstimateSeconds?: number | null
  approvalTxHash?: string | null
  depositTxHash?: string | null
  depositExplorerUrl?: string | null
  destinationTxHash?: string | null
  destinationExplorerUrl?: string | null
  /** When the engine last asked about the fill (ms). */
  checkedAt?: number | null
}

/** A chain value as the LP plan carries it: raw base units, the decimal string, USD or null. */
export interface LpPlanAmount {
  raw: string
  human: string
  usd: number | null
}

export interface LpPlanToken {
  address: string
  symbol: string
  decimals: number
  priceUsd: number | null
}

/**
 * What an LP write will do, as the engine planned it (`LpPlan` in
 * docs/lp-write.md). `base` is the token the user named, `quote` the other
 * side; bounds are raw integers — maxima on an add, minima on a remove.
 */
export interface LpPlan {
  op: 'collect' | 'remove' | 'add'
  chain?: { id: number; key: string; name: string; explorer?: string } | null
  /** Null for a fresh mint until it confirms. */
  tokenId: string | null
  /** add: true when the deposit goes into an existing position. */
  increase?: boolean
  pool: {
    poolId: string
    poolKey?: {
      currency0: string
      currency1: string
      fee: number
      tickSpacing: number
      hooks: string
    } | null
    tick: number | null
    sqrtPriceX96?: string | null
    feePct: string
    /** The pool's hook, null for a hook-less pool (the engine's shortcut for poolKey.hooks). */
    hook?: string | null
  }
  token: LpPlanToken
  quote: LpPlanToken
  range: {
    tickLower: number
    tickUpper: number
    priceLower: number | null
    priceUpper: number | null
    mcapLower: number | null
    mcapUpper: number | null
  }
  liquidity: string
  /** Where the price sits against the range, when the engine says; else derived from the ticks. */
  status?: 'in-range' | 'above-range' | 'below-range' | 'closed' | null
  /** remove only: the share of the position's liquidity taken out. */
  pct?: number | null
  /** remove only: the position NFT is burnt (a 100 % remove). */
  burn?: boolean
  expected: { base: LpPlanAmount; quote: LpPlanAmount; usd: number | null }
  bounds: { base: string; quote: string }
  /** collect/remove: fees owed at plan time (included in `expected`). */
  fees?: { base: LpPlanAmount; quote: LpPlanAmount; usd: number | null } | null
  positionValueUsd?: number | null
  /** add only: the allowances the approve step will set, in order. */
  approvals?: {
    token: string
    symbol: string
    step: 'erc20->permit2' | 'permit2->posm'
    amountRaw: string
    needed: boolean
    txHash?: string | null
  }[]
  /** add: the range sits entirely on one side of the price, so one token is deposited. */
  oneSided?: 'base' | 'quote' | null
  simulation?: {
    ok: boolean
    gasUsed: number | null
    method: string
    revert: string | null
  } | null
  gasUsd?: number | null
  slippagePct?: number | null
  planHash?: string
  createdAtBlock?: number
}

/** What approving a proposed mandate, trigger or bracket binds to. */
export interface StandingApproval {
  digest: string
  /** The exact text `digest` hashes: what a signing device reads the terms from. */
  canonical?: string | null
}

/**
 * What approving a parked order releases (the engine's `approval` block).
 * `digest` must be echoed as `approvalDigest` on `trading.orders.approve`: a
 * single order carries it; a multisend's comes only from
 * `trading.orders.batch`, beside every leg, and the engine refuses a batch
 * approval without it.
 */
export interface OrderApproval {
  digest: string | null
  /** The exact text `digest` hashes: what a signing device reads the terms from. */
  canonical?: string | null
  batchId?: string | null
  orderIds?: string[]
  legCount?: number
  totalRaw?: string | null
  total?: string | null
  totalUsd?: number | null
  /** No USD price: the daily cap does not bound this approval. */
  unpriced?: boolean
  legs?: {
    orderId: string
    recipient: string | null
    amountRaw: string
    amount: string
    valueUsd: number | null
  }[]
}

export interface Order {
  orderId: string
  createdAt: number
  updatedAt: number
  chainId: number
  wallet: string
  kind?: OrderKind
  /** send: where the tokens go; revoke: the spender losing its allowance. */
  recipient?: string | null
  /** "Permit2", "Uniswap Universal Router" … when the engine knows the address. */
  recipientLabel?: string | null
  /** The legs of one multisend share this; decided and reported as one. */
  batchId?: string | null
  tokenIn: Token
  tokenOut: Token
  amountIn: string
  amountInRaw: string
  expectedOut: string | null
  minOut: string | null
  /** What the receipt actually delivered; null until the swap is confirmed. */
  receivedOut?: string | null
  valueUsd: number | null
  priceImpactPct: number | null
  gasUsd: number | null
  status: OrderStatus
  /** Why it failed, was rejected, or — while it waits — why it is asking
   *  (over the threshold, a heavy impact, the price moved since the quote). */
  reason: string | null
  initiator: Initiator
  sessionKey: string | null
  note: string | null
  txHash: string | null
  /** The ERC-20 approve that preceded the swap, when one was needed. */
  approvalTxHash?: string | null
  explorerUrl: string | null
  expiresAt: number | null
  /** A swap to native ETH on an L2 that delivered WETH instead names it here. */
  deliveredToken?: Token | null
  /** The swap route, or the bridge (`relay`, `across`) on a bridge order. */
  provider?: ProviderId | 'relay' | 'across'
  /** The caller's idempotency key, when it gave one. */
  clientOrderId?: string | null
  slippagePct?: number | null
  /** lp_* orders: what the engine planned (docs/lp-write.md). */
  plan?: LpPlan | null
  /** lp_* orders, once confirmed: the position (a mint's new id) and what the receipt moved. */
  tokenId?: string | null
  received?: { base: LpPlanAmount; quote: LpPlanAmount } | null
  spent?: { base: LpPlanAmount; quote: LpPlanAmount } | null
  /** A buy a DCA mandate fired carries the mandate's id (docs/dca.md); null otherwise. */
  mandateId?: string | null
  /** bridge orders: the cross-chain leg (docs/bridge.md). `tokenOut` is the destination token. */
  bridge?: BridgeInfo | null
  /** A swap a price trigger fired carries the trigger's id (docs/triggers.md); null otherwise. */
  triggerId?: string | null
  /** While it waits: what one approval of it releases, and the digest to echo. */
  approval?: OrderApproval | null
}

/* ── DCA mandates (docs/dca.md) ──────────────────────────────────────────── */

export type MandateStatus =
  'awaiting_approval' | 'active' | 'paused' | 'completed' | 'stopped' | 'rejected' | 'expired'

/** `pending`: the order is placed and not settled yet; `parked`: it waits for the user. */
export type MandateRunStatus =
  'pending' | 'filled' | 'parked' | 'skipped' | 'failed' | 'expired' | 'rejected'

/** The card payload's chain, as the LP cards carry it. */
export interface CardChain {
  id: number
  key: string
  name: string
  explorer?: string
}

/** The card payload's token: priced when the engine knows it, null otherwise. */
export interface CardToken {
  address: string
  symbol: string
  decimals: number
  priceUsd: number | null
}

export interface CardWallet {
  address: string
  label: string | null
  inApp?: boolean
}

/** One attempt of a mandate: a buy, a skip, a failure, or a buy waiting on the user. */
export interface MandateRun {
  n: number
  at: string
  manual: boolean
  status: MandateRunStatus
  /** Human-readable: "ETH at $3,120 above $3,000". */
  reason: string | null
  /** Machine-readable: max_price | daily_cap | insufficient_balance | cap_reached | trading.<code>. */
  reasonCode?: string | null
  usd: number | null
  amount: LpPlanAmount | null
  priceUsd: number | null
  orderId: string | null
  txHash: string | null
  explorerUrl: string | null
  gasUsd: number | null
}

/**
 * A recurring buy the engine owns and runs by itself. Every figure is the
 * engine's: the desk never counts a budget, it reads `budget`.
 */
export interface Mandate {
  id: string
  /** While it is proposed: the digest of its terms, echoed on approve. Null once decided. */
  approval?: StandingApproval | null
  name: string
  status: MandateStatus
  statusReason: string | null
  chain: CardChain
  wallet: CardWallet
  /** What is bought. */
  token: CardToken
  /** What is spent. */
  quote: CardToken
  schedule: {
    everySeconds: number
    label: string
    startNow: boolean
    anchorAt: string | null
    nextRunAt: string | null
    lastRunAt: string | null
  }
  budget: {
    usdPerRun: number
    capUsd: number
    spentUsd: number
    reservedUsd: number
    remainingUsd: number
    /** spent / cap, 0–1. */
    progress: number
  }
  runs: { done: number; max: number | null; skipped: number; failed: number; attempts: number }
  guards: {
    maxPriceUsd: number | null
    approvalThresholdUsd: number
    dailyCapUsd: number
    slippagePct: number | null
    buysNeedApproval: boolean
  }
  acquired: {
    amount: LpPlanAmount
    avgPriceUsd: number | null
    currentPriceUsd: number | null
    vsAvgPct: number | null
    unrealizedUsd: number | null
    gasUsd: number
  }
  /** Newest first, at most 50. */
  history: MandateRun[]
  initiator: 'agent' | 'manual'
  sessionKey: string | null
  createdAt: string
  updatedAt: string
  approvedAt: string | null
  expiresAt: string | null
}

interface MandateEnvelope {
  version: number
  fetchedAt: string
  warnings: string[]
  request?: { kind: 'get' | 'list'; params: Record<string, unknown> }
}

/** What every `trading.dca.*` write and `trading.dca.get` answer. */
export interface MandatePayload extends MandateEnvelope {
  kind: 'mandate'
  mandate: Mandate
  /** Only in the answer of `trading.dca.run`. */
  run?: MandateRun
}

/** What `trading.dca.list` answers: live first, then newest. */
export interface MandateListPayload extends MandateEnvelope {
  kind: 'mandates'
  mandates: Mandate[]
  totals: {
    count: number
    active: number
    spentUsd: number
    capUsd: number
    acquiredUsd: number | null
  }
}

/** Still the user's to act on: awaiting a decision, running, or paused. */
export function isLiveMandate(status: MandateStatus): boolean {
  return status === 'awaiting_approval' || status === 'active' || status === 'paused'
}

/* ── Price triggers (docs/triggers.md) ───────────────────────────────────── */

export type TriggerStatus =
  | 'awaiting_approval'
  | 'armed'
  | 'triggered'
  | 'paused'
  | 'done'
  | 'stopped'
  | 'rejected'
  | 'expired'

/** What fires: a sell (token → quote), a buy (quote → token) or a notification. */
export type TriggerKind = 'sell' | 'buy' | 'alert'

export type TriggerDirection = 'below' | 'above' | 'trail'

/** `pending`: the order is placed and not settled yet; `parked`: it waits for the user. */
export type TriggerFireStatus =
  'pending' | 'filled' | 'parked' | 'alerted' | 'skipped' | 'failed' | 'expired' | 'rejected'

/** One attempt to act: the condition held (or a manual Fire now). */
export interface TriggerFire {
  n: number
  at: string
  manual: boolean
  status: TriggerFireStatus
  /** Machine-readable: insufficient_balance | trading.<code>. */
  reasonCode: string | null
  reason: string | null
  /** The spot price seen at the fire. */
  priceUsd: number | null
  orderId: string | null
  txHash: string | null
  explorerUrl: string | null
}

/**
 * A conditional order the engine watches and fires by itself. Every figure is
 * the engine's: the desk never evaluates a condition, it reads `market`.
 */
export interface Trigger {
  id: string
  /** While it is proposed: the digest of its terms, echoed on approve. Null once decided. */
  approval?: StandingApproval | null
  name: string
  kind: TriggerKind
  status: TriggerStatus
  statusReason: string | null
  chain: CardChain
  wallet: CardWallet
  /** Watched and traded. */
  token: CardToken
  /** What a sell receives / a buy spends. */
  quote: CardToken
  condition: {
    direction: TriggerDirection
    /** below/above threshold. */
    priceUsd: number | null
    trailPct: number | null
    /** The price at creation, when a percent was given. */
    fromPriceUsd: number | null
    /** trail: the highest price since arming. */
    peakPriceUsd: number | null
    /** trail: peak × (1 − trailPct/100), what it would fire at now. */
    stopPriceUsd: number | null
    confirmTicks: number
    hits: number
    /** "under $3,800" | "over $5,000" | "10 % below peak". */
    label: string
  }
  action: {
    kind: TriggerKind
    amountUsd: number | null
    amountPct: number | null
    amount: LpPlanAmount | null
    /**
     * What the fire would move at the current price; once terminal with a
     * result, what the order actually moved.
     */
    estimatedUsd: number | null
    slippagePct: number | null
    needsApproval: boolean
    approvalThresholdUsd: number
    dailyCapUsd: number
    /** "sell 50 % of ETH → USDC" | "buy $50 of ETH with USDC" | "notify". */
    label: string
  }
  market: {
    /** The last price seen. */
    priceUsd: number | null
    armedPriceUsd: number | null
    /** Signed % move from priceUsd needed to fire: −2.1 must fall, +4.0 must rise; 0 when met. */
    distancePct: number | null
    checkedAt: string | null
    /** The wallet's token (sell) / quote (buy) balance now; null for an alert and once terminal. */
    balance: LpPlanAmount | null
  }
  /** Newest first, at most 20. */
  fires: TriggerFire[]
  /** When an order finished it. */
  result: {
    orderId: string
    txHash: string | null
    explorerUrl: string | null
    amountIn: LpPlanAmount
    amountOut: LpPlanAmount | null
    priceUsd: number | null
    gasUsd: number | null
  } | null
  validUntil: string | null
  initiator: 'agent' | 'manual'
  sessionKey: string | null
  createdAt: string
  updatedAt: string
  approvedAt: string | null
  armedAt: string | null
  triggeredAt: string | null
  expiresAt: string | null
  /**
   * Set when the trigger is one leg of a bracket (docs/brackets.md): its writes
   * are refused, the bracket is acted on instead. Absent from older engines.
   */
  bracket?: { id: string; name: string; leg: BracketLeg } | null
}

/** What every `trading.trigger.*` write and `trading.trigger.get` answer. */
export interface TriggerPayload extends MandateEnvelope {
  kind: 'trigger'
  trigger: Trigger
  /** Only in the answer of `trading.trigger.fire`. */
  fire?: TriggerFire
}

/** What `trading.trigger.list` answers: live first, then newest. */
export interface TriggerListPayload extends MandateEnvelope {
  kind: 'triggers'
  triggers: Trigger[]
  totals: { count: number; armed: number; awaiting: number; triggered: number }
}

/** Still the user's to act on: awaiting a decision, armed, firing, or paused. */
export function isLiveTrigger(status: TriggerStatus): boolean {
  return (
    status === 'awaiting_approval' ||
    status === 'armed' ||
    status === 'triggered' ||
    status === 'paused'
  )
}

/* ── Brackets: take-profit + stop-loss as one OCO object (docs/brackets.md) ─ */

/** The take-profit leg (fires above) or the stop-loss leg (fires below / trail). */
export type BracketLeg = 'tp' | 'sl'

/** A bracket sells the position, or (alert) tells the user the range was left. */
export type BracketKind = 'sell' | 'alert'

/**
 * Two price triggers on one position that know about each other: when one
 * fills, the other is stopped. The status is derived by the engine from the
 * legs; the desk never re-derives it.
 */
export interface Bracket {
  id: string
  /** While it is proposed: the digest of its terms, echoed on approve. Null once decided. */
  approval?: StandingApproval | null
  name: string
  kind: BracketKind
  status: TriggerStatus
  statusReason: string | null
  chain: CardChain
  wallet: CardWallet
  token: CardToken
  quote: CardToken
  /** The take-profit leg, a full trigger with `bracket` set. */
  takeProfit: Trigger
  /** The stop-loss leg. */
  stopLoss: Trigger
  lines: {
    takeProfitUsd: number | null
    /** The stop line now: the threshold, or a trail's peak × (1 − trailPct/100). */
    stopLossUsd: number | null
    trailPct: number | null
    fromPriceUsd: number | null
    /** "over $4,560". */
    takeProfitLabel: string
    /** "under $3,420" | "10 % below peak". */
    stopLossLabel: string
  }
  action: {
    kind: BracketKind
    amountPct: number | null
    amount: LpPlanAmount | null
    amountUsd: number | null
    /** The partial take-profit share, when under amountPct. */
    tpPct: number | null
    /** What the stop-loss leg would move now; terminal: what the filled leg moved. */
    estimatedUsd: number | null
    slippagePct: number | null
    needsApproval: boolean
    approvalThresholdUsd: number
    dailyCapUsd: number
    label: string
  }
  market: {
    priceUsd: number | null
    armedPriceUsd: number | null
    checkedAt: string | null
    balance: LpPlanAmount | null
    /** % rise to the take-profit line; 0 when met. */
    upsidePct: number | null
    /** % fall to the stop line (negative); 0 when met. */
    downsidePct: number | null
    /** 0 = at the stop, 100 = at the take-profit, clamped. */
    positionPct: number | null
    rewardRisk: number | null
    /** The leg closer to firing. */
    nearest: BracketLeg | null
  }
  /** The leg whose fire ended (or, partial take-profit, advanced) the bracket. */
  fired: BracketLeg | null
  result: Trigger['result']
  validUntil: string | null
  initiator: 'agent' | 'manual'
  sessionKey: string | null
  createdAt: string
  updatedAt: string
  approvedAt: string | null
  armedAt: string | null
  expiresAt: string | null
}

/** What every `trading.bracket.*` write and `trading.bracket.get` answer. */
export interface BracketPayload extends MandateEnvelope {
  kind: 'bracket'
  bracket: Bracket
  /** Only in the answer of `trading.bracket.fire`. */
  fire?: TriggerFire
}

/** What `trading.bracket.list` answers: live first, then newest. */
export interface BracketListPayload extends MandateEnvelope {
  kind: 'brackets'
  brackets: Bracket[]
  totals: { count: number; armed: number; awaiting: number; triggered: number }
}

export function isLpKind(kind: OrderKind | undefined | null): boolean {
  return kind === 'lp_collect' || kind === 'lp_remove' || kind === 'lp_add'
}

export type EntryKind =
  | 'swap'
  | 'deposit'
  | 'withdraw'
  | 'approval'
  | 'gas'
  | 'unwrap'
  | 'lp_add'
  | 'lp_collect'
  | 'lp_remove'

/** A wrapped-ETH holding an L2 handed back: one click turns it into ETH. */
export function isWrappedEth(token: Pick<Token, 'symbol' | 'native'>): boolean {
  return !token.native && token.symbol.toUpperCase() === 'WETH'
}

export interface Entry {
  id: string
  ts: number
  chainId: number
  wallet: string
  kind: EntryKind
  txHash: string | null
  explorerUrl: string | null
  tokenIn: Token | null
  amountIn: string | null
  tokenOut: Token | null
  amountOut: string | null
  valueUsd: number | null
  gasUsd: number | null
  initiator: Initiator
  orderId: string | null
  note: string | null
}

export interface Holding {
  chainId: number
  wallet: string | null
  token: Token
  amount: string
  raw: string
  priceUsd: number | null
  valueUsd: number | null
  costUsd: number | null
  avgCostUsd: number | null
  unrealizedUsd: number | null
  unrealizedPct: number | null
  realizedUsd: number
  change24hPct: number | null
  allocationPct: number
  /** Junk the engine (or the user) hid; only present when asked for. Never counted. */
  hidden?: boolean
}

export interface Totals {
  valueUsd: number
  costUsd: number
  unrealizedUsd: number
  realizedUsd: number
  gasUsd: number
  change24hUsd: number | null
  change24hPct: number | null
}

/**
 * Why the engine's ledger sync is running: its own clock (`background`),
 * someone asked (`requested`), or a wallet/chain is swept for the first
 * time or rebuilt (`initial`). `null` while no pass runs.
 */
export type SyncKind = 'background' | 'requested' | 'initial'

export interface Portfolio {
  totals: Totals
  holdings: Holding[]
  /** Held junk tokens left out of `holdings` and the totals. */
  hiddenCount?: number
  /** Positions with no known price: held, listed, but worth nothing in the totals. */
  unpricedCount?: number
  wallets: { wallet: Wallet; totals: Totals; unpricedCount?: number }[]
  updatedAt: number
  syncing: boolean
  /** Why the pass in flight runs; older engines omit it. */
  syncKind?: SyncKind | null
}

export type GuardDecision = 'allow' | 'needs_approval' | 'blocked_daily_cap'

export interface SwapFee {
  bps: number | null
  pct: number | null
  symbol: string
  /** In `symbol`, as a decimal string. */
  amount: string | null
  amountRaw: string | null
}

export interface Quote {
  quoteId: string
  routing: string
  chainId: number
  wallet: string
  tokenIn: Token
  tokenOut: Token
  amountIn: string
  amountOut: string
  /** The same figures in base units, as the confirm sends them back so the
   *  engine can refuse a swap whose price moved since this was read. */
  amountOutRaw?: string
  minOut: string
  minOutRaw?: string
  priceImpactPct: number | null
  gasUsd: number | null
  /** The AgentOS DEX fee the aggregator takes on the swap itself (not gas),
   *  paid in `symbol` (the sell token); absent on providers that charge none. */
  swapFee?: SwapFee | null
  valueUsd: number | null
  /** One tokenIn priced in tokenOut, as a decimal string; null when there is
   *  no input amount to divide by. */
  rate: string | null
  slippagePct: number
  /** When the engine stops honouring this price (ms). */
  expiresAt: number
  provider?: ProviderId
  /** Provider-side notes (a clamped slippage, a route that could not be fully
   *  simulated), for the confirm sheet. */
  warnings?: string[]
  guard: {
    decision: GuardDecision
    spentTodayUsd: number
    dailyCapUsd: number
    thresholdUsd: number
  }
}

/** One bridge's answer in a quote's comparison (`routes`). */
export interface BridgeRouteOffer {
  source: string
  label: string
  available: boolean
  selected: boolean
  expectedOut?: string | null
  timeEstimateSeconds?: number | null
  refundGuaranteed?: boolean
  reason?: string | null
}

/**
 * `trading.bridge.quote` (docs/bridge.md): what `amountIn` of `tokenIn` on the
 * origin chain is expected to deliver on the destination, and what it costs.
 */
export interface BridgeQuote {
  wallet: string
  originChainId: number
  destinationChainId: number
  tokenIn: Token
  tokenOut: Token
  amountIn: string
  amountInRaw?: string
  expectedOut: string
  expectedOutRaw?: string
  /** The least the engine lets the bridge commit to before it signs. */
  minOut: string
  minOutRaw?: string
  /** Destination units per origin unit; null when unknown. */
  rate: string | number | null
  feesUsd: number | null
  /** `relayerUsd` is what the bridge keeps, `appUsd` the AgentOS fee. */
  fees?: { gasUsd: number | null; relayerUsd: number | null; appUsd: number | null } | null
  /** The AgentOS fee, taken on-chain from what leaves the wallet. */
  fee?: { bps: number; amount: string; amountRaw?: string } | null
  timeEstimateSeconds: number | null
  /** False when the bridge does not promise a refund if the transfer fails. */
  refundGuaranteed?: boolean | null
  requestId?: string | null
  valueUsd: number | null
  /** When the AgentOS DEX answered (ms). */
  fetchedAt?: number
  /** The bridge the quote is built from: `relay` or `across`. */
  provider?: string
  source?: string
  /** Both bridges' answers, whichever was chosen. */
  routes?: BridgeRouteOffer[]
  guard: Quote['guard']
}

export type UnlockMode = 'auto' | 'manual'

export interface WalletStatus {
  initialized: boolean
  unlocked: boolean
  unlockMode: UnlockMode
  walletCount: number
  primary: string | null
  vaultPath: string
}

export interface ChainStatus {
  chainId: number
  key: string
  name: string
  native: string
  explorer: string
  rpcUrl: string
  /** Where `rpcUrl` was read: the chain's env variable, `trading.rpc_urls`, or
   *  the public default. A gateway older than this field leaves it out. */
  rpcSource?: 'env' | 'config' | 'default'
  healthy: boolean | null
}

/** Who routed and built a swap. Swaps go through the AgentOS DEX (`aggregator`);
 *  `uniswap` is history, the provider of orders filled before it was removed. */
export type ProviderId = 'aggregator' | 'uniswap'

/** The labels of both, for the order rows that name them. */
export const PROVIDERS: readonly { id: ProviderId; label: string }[] = [
  { id: 'aggregator', label: 'AgentOS DEX' },
  { id: 'uniswap', label: 'Uniswap' },
]

export const DEFAULT_PROVIDER: ProviderId = 'aggregator'

/** The bridges' labels; neither is a swap provider. */
const ROUTE_LABELS: Record<string, string> = { relay: 'Relay', across: 'Across' }

export function providerLabel(id: string | null | undefined): string {
  return PROVIDERS.find((p) => p.id === id)?.label ?? (id ? (ROUTE_LABELS[id] ?? String(id)) : '')
}

export interface ProviderStatus {
  id: ProviderId
  label: string
  needsKey: boolean
  keyConfigured: boolean
  healthy: boolean | null
}

export interface TradingStatus {
  enabled: boolean
  chains: ChainStatus[]
  limits: { approvalThresholdUsd: number; dailyCapUsd: number; approvalTtlSeconds: number }
  unlockMode: UnlockMode
  unlocked: boolean
  syncing: boolean
  /** Why the pass in flight runs; older engines omit it. */
  syncKind?: SyncKind | null
  lastSyncAt: number | null
  /** Older engines omit these; the app then assumes the default provider. */
  provider?: ProviderId
  providers?: ProviderStatus[]
}

export interface ProbeResult {
  ok: boolean
  latencyMs: number | null
  error: string | null
}

/** One close, in unix *seconds* — the units both producers emit. */
export interface ChartPoint {
  t: number
  c: number
}

export type ChartRange = '1h' | '6h' | '1d' | '1w' | 'all'

/** The figures above the line. Every one rides on a response the chart's own
 *  price lookup already made, so none of them costs a request. */
export interface ChartStats {
  priceUsd: number | null
  priceNative: number | null
  /** The pool's quote token, which a WETH/USDC pair reports as USDC — not
   *  necessarily the chain's gas coin. */
  quoteSymbol: string
  marketCapUsd: number | null
  /** The venue, as DexScreener names it: "Uniswap v4". */
  market: string | null
  /** Move across the selected range, not a fixed 24h. */
  changePct: number | null
}

export interface Chart {
  source: 'geckoterminal' | 'snapshots'
  range: ChartRange
  points: ChartPoint[]
  stats: ChartStats
}

export interface Limits {
  dailyCapUsd: number
  spentTodayUsd: number
  thresholdUsd: number
  approvalTtlSeconds: number
}

/** One ERC-20 allowance a wallet has granted, with the amount read live. */
export interface Allowance {
  chainId: number
  wallet: string
  token: Token
  spender: string
  spenderLabel: string | null
  spenderUrl: string | null
  allowanceRaw: string | null
  /** "unlimited", a human amount, or null when the read failed. */
  allowance: string | null
  unlimited: boolean
  readFailed: boolean
  balanceRaw: string | null
  balance: string | null
  /** What the spender could take right now: min(allowance, balance), in USD. */
  exposureUsd: number | null
  lastBlock: number
  lastTxHash: string | null
  explorerUrl: string | null
}

export interface AllowanceList {
  wallet: string
  chainId: number | null
  allowances: Allowance[]
  count: number
  unlimitedCount: number
  /** The engine is still walking older blocks; the list may grow. */
  scanning?: boolean
  scannedTo?: number | null
  scanFrom?: number | null
  head?: number
  chains?: {
    chainId: number
    count: number
    scanning?: boolean
    scannedTo: number | null
    scanFrom?: number | null
    head?: number
  }[]
}

/** One chain's head as the engine's RPC saw it a moment ago. */
export interface NetworkChain {
  chainId: number
  key: string
  name: string
  native: string
  rpcUrl: string
  healthy: boolean
  latencyMs: number | null
  blockNumber: number | null
  blockAgeS: number | null
  blockTimeS: number
  baseFeeGwei: number | null
  priorityFeeGwei: number | null
  error: string | null
}

export interface NetworkStatus {
  chains: NetworkChain[]
  checkedAt: number
}

export interface DecodedArg {
  type: string
  value: unknown
  unlimited?: boolean
}

export interface DecodedCall {
  selector: string
  function: string | null
  args: DecodedArg[]
  known: boolean
  words: number
}

export interface DecodedMovement {
  token: Token
  from: string
  to: string
  amountRaw: string
  amount: string
  logIndex: number
}

export interface DecodedGrant {
  token: Token
  owner: string
  spender: string
  spenderLabel: string | null
  amountRaw: string
  amount: string
  unlimited: boolean
  logIndex: number
}

export interface DecodedTx {
  hash: string | null
  from: string | null
  to: string | null
  valueWei: string
  nonce: number | null
  blockNumber: number | null
  status: 'pending' | 'success' | 'reverted'
  gasUsed: number | null
  gasPriceWei: string | null
  gasWei: string | null
}

export interface Decoded {
  chainId: number
  call: DecodedCall
  description: string
  to: string | null
  toLabel: string | null
  toToken: Token | null
  decoded: {
    function: string
    token: Token
    counterparty: string
    counterpartyLabel: string | null
    amountRaw: string
    amount: string
    unlimited: boolean
  } | null
  tx: DecodedTx | null
  transfers: DecodedMovement[]
  approvals: DecodedGrant[]
  /** The vault's wallets that took part. */
  wallets: string[]
  explorerUrl: string | null
}

/** The zero address the API uses for the chain's native coin. */
export const NATIVE_ADDRESS = '0x0000000000000000000000000000000000000000'

export const CHAINS: readonly {
  id: ChainId
  key: string
  name: string
  short: string
  /** Two letters for a chip when the ledger is narrow. */
  abbr: string
}[] = [
  { id: 8453, key: 'base', name: 'Base', short: 'Base', abbr: 'BA' },
  { id: 4663, key: 'robinhood', name: 'Robinhood Chain', short: 'Robinhood', abbr: 'RH' },
]

/* ── Markets (docs/markets.md, "Payload") ────────────────────────────────── */

/** Which side of the pool the asked-about token is on: `quote` = it prices
 *  the counterparty (AI/NVDA), `base` = it is priced in it (NVDA/USDG). */
export type MarketsSide = 'quote' | 'base'

export interface MarketsOracle {
  usd: number
  updatedAt: string
  ageSeconds: number
  stale: boolean
  paused: boolean
}

/** The token the read is about. */
export interface MarketsToken {
  address: string
  symbol: string
  name: string
  decimals: number
  logoUrl: string | null
  verified: boolean
  stockToken: boolean
  priceUsd: number | null
  oracle: MarketsOracle | null
}

/** The other token in a pool. */
export interface MarketsCounterparty {
  address: string
  symbol: string
  name: string
  decimals: number
  logoUrl: string | null
  verified: boolean
  stockToken: boolean
  lookalike: boolean
  /** The chain's native coin (the zero address): the engine names it ETH. */
  native?: boolean
}

export interface MarketsPool {
  /** GeckoTerminal's address; for a v4 pool the poolId. */
  poolAddress: string
  /** Counterparty first on quote rows, the token first on base rows. */
  pair: string
  side: MarketsSide
  dex: { id: string; label: string; version: 'v2' | 'v3' | 'v4' | null }
  launcher: string | null
  viaUniswap: boolean
  feePct: number | null
  counterparty: MarketsCounterparty
  tvlUsd: number | null
  volume24hUsd: number | null
  txns24h: { buys: number; sells: number } | null
  /** quote rows: the counterparty's USD price; base rows: the token's. */
  priceUsd: number | null
  /** quote rows: the counterparty priced in the token; base rows: the token priced in the counterparty. */
  priceInToken: number | null
  change24hPct: number | null
  /** base rows of a Stock Token only: the pool's price against the oracle. */
  premiumPct: number | null
  createdAt: string | null
  url: string
  /** What the Swap button prefills: sell the token, buy the counterparty. */
  swap: { chainId: number; tokenIn: string; tokenOut: string }
}

export interface MarketsCounts {
  scanned: number
  shown: number
  belowMinTvl: number
  hiddenLookalikes: number
  /** Rows above the floor that `limit` cut ("· 12 more over the limit"); older engines omit it. */
  limited?: number
  pages: number
  pageCap: number
  /** The page cap, not `limit`, ended a read that had more pools: Deeper is offered (not yet deep). */
  pageCapHit?: boolean
  /**
   * A 429 cut the read short: Deeper is offered again on a read that was not
   * deep, *Read again* on one that was; older engines omit it.
   */
  rateLimited?: boolean
}

export interface MarketsParams {
  target: string
  chainId: number
  side?: 'all' | MarketsSide
  minTvlUsd?: number
  limit?: number
  lookalikes?: boolean
  deep?: boolean
}

export interface MarketsPayload {
  version: number
  kind: 'markets'
  chain: { id: number; key: string; name: string; explorer: string }
  fetchedAt: string
  /** Paging stopped early (rate limit / cap). */
  partial: boolean
  warnings: string[]
  token: MarketsToken
  counts: MarketsCounts
  sections: { quote: MarketsPool[]; base: MarketsPool[] }
  request: { kind: 'markets'; params: MarketsParams }
}

// ── Liquidity (the engine's liquidity book; docs/lp-book.md) ────────────────

export type LpStatus = 'in-range' | 'above-range' | 'below-range' | 'full-range' | 'closed'

export interface LpAmount {
  /** Base units, as a decimal string. */
  raw: string
  human: string
  /** `null` when no price is known; never `0` for "unknown". */
  usd: number | null
}

export interface LpToken {
  address: string
  symbol: string
  decimals: number
  priceUsd: number | null
}

export interface LpSides {
  base: LpAmount
  quote: LpAmount
  usd: number | null
}

export interface LpProtocol {
  /** `uniswap_v4`, `uniswap_v3`, `uniswap_v2`, `aero_slipstream`, `aero_basic`, … */
  key: string
  name: string
  /** A ranged NFT position, or a share of a full-range pair. */
  kind: 'concentrated' | 'pair'
}

export interface LpPosition {
  /** Stable across refreshes: chain, protocol, position and owner. */
  id: string
  chain: { id: number; key: string; name: string; explorer: string }
  /** The position NFT's id; `null` for a pair (its balance is the position). */
  tokenId: string | null
  owner: { address: string; label: string | null; inApp: boolean }
  token: LpToken
  quote: LpToken
  pool: {
    poolId: string
    /** `"0.3%"`, `"dynamic"`, or `"stable"` / `"volatile"` for an Aero basic pool. */
    feePct: string | null
    tickSpacing: number | null
    tvlUsd: number | null
    priceUsd: number | null
  }
  /**
   * Quote per one base token; `null` for a pair. The market-cap bounds are
   * the base token's USD market cap at each end of the range: `null` when its
   * supply or the quote's price is not known, absent from an older gateway.
   */
  range: {
    priceLower: number | null
    priceUpper: number | null
    mcapLower?: number | null
    mcapUpper?: number | null
  } | null
  status: LpStatus
  principal: LpSides
  /** Uncollected trading fees; `null` where they compound or could not be read. */
  fees: LpSides | null
  valueUsd: number | null
  /** How far the price is outside the range, in percent; `null` in range. */
  distancePct: number | null
  protocol: LpProtocol
  /** Deposited in a gauge: it earns `rewards`, not trading fees. */
  staked: boolean
  gauge: string | null
  rewards: { token: LpToken; amount: LpAmount } | null
  /** Share of the pool (pairs only), 0–1. */
  share: number | null
}

export interface LpBook {
  version: number
  kind: 'book'
  /** Every wallet/chain asked for has been read at least once. */
  ready: boolean
  /** A refresh is running; `trading.changed` announces its end. */
  refreshing: boolean
  /** Unix seconds of the oldest read behind this answer; `null` until `ready`. */
  readAt: number | null
  partialScan: boolean
  warnings: string[]
  wallets: { address: string; label: string | null }[]
  chains: {
    id: number
    key: string
    name: string
    explorer: string
    readAt: number | null
    asOfBlock: number
  }[]
  protocols: { key: string; name: string; count: number; valueUsd: number | null }[]
  /** Out of range first, then by value; at most 200 rows. */
  positions: LpPosition[]
  /** Over every position, listed or not. */
  totals: {
    valueUsd: number | null
    feesUsd: number | null
    rewardsUsd: number | null
    count: number
    outOfRange: number
    unpriced: number
  }
}
