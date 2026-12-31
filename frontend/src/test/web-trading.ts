// Fake trading engine answers for the web console's Trading page tests: a
// FakeRpc that answers every read of the page's allow-list with small,
// realistic figures, each overridable per test.
import { readFileSync } from 'node:fs'
import type { TradeApproval } from '@/lib/trade-approvals'
import type {
  Bracket,
  ChainRead,
  Entry,
  Holding,
  LpBook,
  LpPosition,
  Mandate,
  Order,
  Portfolio,
  Token,
  Totals,
  TradingStatus,
  Trigger,
  Wallet,
  WalletStatus,
} from '@/views/trading/types'
import { FakeRpc } from './fake-rpc'

export const WALLET_A = `0x${'a1'.repeat(20)}`
export const WALLET_B = `0x${'b2'.repeat(20)}`
export const TX_HASH = `0x${'c3'.repeat(32)}`

export function token(symbol: string, over: Partial<Token> = {}): Token {
  return {
    chainId: 8453,
    address: `0x${symbol
      .toLowerCase()
      .padEnd(40, '0')
      .slice(0, 40)
      .replace(/[^0-9a-f]/g, 'e')}`,
    symbol,
    name: symbol,
    decimals: 18,
    logoUrl: null,
    native: false,
    verified: true,
    ...over,
  }
}

export const ETH = token('ETH', { name: 'Ether', native: true, address: `0x${'0'.repeat(40)}` })
export const USDC = token('USDC', { name: 'USD Coin', decimals: 6 })

const NOW = 1_763_900_000

export function totals(over: Partial<Totals> = {}): Totals {
  return {
    valueUsd: 12_480.52,
    costUsd: 11_200,
    unrealizedUsd: 1280.52,
    realizedUsd: -84.1,
    gasUsd: 3.42,
    change24hUsd: 210.4,
    change24hPct: 1.71,
    ...over,
  }
}

export function holding(t: Token, over: Partial<Holding> = {}): Holding {
  return {
    chainId: t.chainId,
    wallet: WALLET_A,
    token: t,
    amount: '1.5',
    raw: '1500000000000000000',
    priceUsd: 3200,
    valueUsd: 4800,
    costUsd: 4500,
    avgCostUsd: 3000,
    unrealizedUsd: 300,
    unrealizedPct: 6.67,
    realizedUsd: 0,
    change24hPct: 2.1,
    allocationPct: 38.5,
    ...over,
  }
}

export function wallet(address: string, label: string, primary = false): Wallet {
  return { address, label, primary, createdAt: NOW - 86_400 * 30, chains: [8453] }
}

export function portfolio(over: Partial<Portfolio> = {}): Portfolio {
  return {
    totals: totals(),
    holdings: [
      holding(ETH),
      holding(USDC, {
        amount: '7680.52',
        raw: '7680520000',
        priceUsd: 1,
        valueUsd: 7680.52,
        costUsd: 7680.52,
        unrealizedUsd: 0,
        unrealizedPct: 0,
        change24hPct: 0,
        allocationPct: 61.5,
      }),
    ],
    wallets: [{ wallet: wallet(WALLET_A, 'Main', true), totals: totals() }],
    updatedAt: NOW,
    syncing: false,
    ...over,
  }
}

export function order(over: Partial<Order> = {}): Order {
  return {
    orderId: 'ord_1',
    // Milliseconds, as the engine sends order and ledger times.
    createdAt: (NOW - 600) * 1000,
    updatedAt: (NOW - 590) * 1000,
    chainId: 8453,
    wallet: WALLET_A,
    kind: 'swap',
    tokenIn: USDC,
    tokenOut: ETH,
    amountIn: '250',
    amountInRaw: '250000000',
    expectedOut: '0.078',
    minOut: '0.077',
    receivedOut: '0.0781',
    valueUsd: 250,
    priceImpactPct: 0.04,
    gasUsd: 0.02,
    status: 'confirmed',
    reason: null,
    initiator: 'manual',
    sessionKey: null,
    note: null,
    txHash: TX_HASH,
    explorerUrl: `https://basescan.org/tx/${TX_HASH}`,
    expiresAt: null,
    ...over,
  }
}

export function entry(over: Partial<Entry> = {}): Entry {
  return {
    id: 'e1',
    ts: (NOW - 600) * 1000,
    chainId: 8453,
    wallet: WALLET_A,
    kind: 'swap',
    txHash: TX_HASH,
    explorerUrl: null,
    tokenIn: USDC,
    amountIn: '250',
    tokenOut: ETH,
    amountOut: '0.0781',
    valueUsd: 250,
    gasUsd: 0.02,
    initiator: 'manual',
    orderId: 'ord_1',
    note: null,
    ...over,
  }
}

export function lpPosition(over: Partial<LpPosition> = {}): LpPosition {
  const lp = (t: Token, priceUsd: number | null) => ({
    address: t.address,
    symbol: t.symbol,
    decimals: t.decimals,
    priceUsd,
  })
  return {
    id: 'base:uniswap_v3:48213',
    chain: { id: 8453, key: 'base', name: 'Base', explorer: 'https://basescan.org' },
    tokenId: '48213',
    owner: { address: WALLET_A, label: 'Main', inApp: true },
    token: lp(ETH, 3200),
    quote: lp(USDC, 1),
    pool: {
      poolId: `0x${'d4'.repeat(20)}`,
      feePct: '0.05%',
      tickSpacing: 10,
      tvlUsd: 4.2e7,
      priceUsd: 3200,
    },
    range: { priceLower: 2800, priceUpper: 3600 },
    status: 'in-range',
    principal: {
      base: { raw: '400000000000000000', human: '0.4', usd: 1280 },
      quote: { raw: '1210000000', human: '1210', usd: 1210 },
      usd: 2490,
    },
    fees: {
      base: { raw: '1000000000000000', human: '0.001', usd: 3.2 },
      quote: { raw: '2900000', human: '2.9', usd: 2.9 },
      usd: 6.1,
    },
    valueUsd: 2490,
    distancePct: null,
    protocol: { key: 'uniswap_v3', name: 'Uniswap v3', kind: 'concentrated' },
    staked: false,
    gauge: null,
    rewards: null,
    share: null,
    ...over,
  }
}

export function lpBook(
  positions: LpPosition[] = [lpPosition()],
  over: Partial<LpBook> = {},
): LpBook {
  const value = positions.reduce((sum, p) => sum + (p.valueUsd ?? 0), 0)
  return {
    version: 1,
    kind: 'book',
    ready: true,
    refreshing: false,
    readAt: NOW,
    partialScan: false,
    warnings: [],
    wallets: [{ address: WALLET_A, label: 'Main' }],
    chains: [],
    protocols: [],
    positions,
    totals: {
      valueUsd: value,
      feesUsd: positions.reduce((sum, p) => sum + (p.fees?.usd ?? 0), 0),
      rewardsUsd: null,
      count: positions.length,
      outOfRange: positions.filter((p) => p.status === 'above-range' || p.status === 'below-range')
        .length,
      unpriced: 0,
    },
    ...over,
  } as LpBook
}

/** One chain read as `wallet.balances` reports it; `ok` unless overridden. */
export function chainRead(over: Partial<ChainRead> = {}): ChainRead {
  return { chainId: 8453, wallet: WALLET_A, status: 'ok', reason: null, readAt: NOW, ...over }
}

export function tradingStatus(over: Partial<TradingStatus> = {}): TradingStatus {
  return {
    enabled: true,
    chains: [
      {
        chainId: 8453,
        key: 'base',
        name: 'Base',
        native: 'ETH',
        explorer: 'https://basescan.org',
        rpcUrl: '',
        healthy: true,
      },
    ],
    limits: { approvalThresholdUsd: 500, dailyCapUsd: 2000, approvalTtlSeconds: 600 },
    unlockMode: 'session',
    unlocked: true,
    syncing: false,
    lastSyncAt: NOW,
    ...over,
  } as TradingStatus
}

export function vaultStatus(over: Partial<WalletStatus> = {}): WalletStatus {
  return {
    initialized: true,
    unlocked: true,
    unlockMode: 'session',
    walletCount: 1,
    primary: WALLET_A,
    vaultPath: '',
    ...over,
  } as WalletStatus
}

const CARD_CHAIN = { id: 8453, key: 'base', name: 'Base', explorer: 'https://basescan.org' }
const CARD_WALLET = { address: WALLET_A, label: 'Main', inApp: true }
const card = (t: Token, priceUsd: number | null) => ({
  address: t.address,
  symbol: t.symbol,
  decimals: t.decimals,
  priceUsd,
})

/** A weekly ETH buy, two buys in, as `trading.dca.list` answers it. */
export function mandate(over: Partial<Mandate> = {}): Mandate {
  return {
    id: 'dca_1',
    approval: null,
    name: 'Weekly ETH',
    status: 'active',
    statusReason: null,
    chain: CARD_CHAIN,
    wallet: CARD_WALLET,
    token: card(ETH, 3200),
    quote: card(USDC, 1),
    schedule: {
      everySeconds: 604800,
      label: 'every week',
      startNow: true,
      anchorAt: null,
      nextRunAt: '2026-11-30T10:00:00Z',
      lastRunAt: '2026-11-23T10:00:00Z',
    },
    budget: {
      usdPerRun: 50,
      capUsd: 500,
      spentUsd: 100,
      reservedUsd: 0,
      remainingUsd: 400,
      progress: 0.2,
    },
    runs: { done: 2, max: 10, skipped: 1, failed: 0, attempts: 3 },
    guards: {
      maxPriceUsd: 3500,
      approvalThresholdUsd: 500,
      dailyCapUsd: 2000,
      slippagePct: null,
      buysNeedApproval: false,
    },
    acquired: {
      amount: { raw: '32000000000000000', human: '0.032', usd: 102.4 },
      avgPriceUsd: 3125,
      currentPriceUsd: 3200,
      vsAvgPct: 2.4,
      unrealizedUsd: 2.4,
      gasUsd: 0.04,
    },
    history: [
      {
        n: 3,
        at: '2026-11-23T10:00:00Z',
        manual: false,
        status: 'filled',
        reason: null,
        usd: 50,
        amount: { raw: '16000000000000000', human: '0.016', usd: 50 },
        priceUsd: 3125,
        orderId: 'ord_1',
        txHash: TX_HASH,
        explorerUrl: null,
        gasUsd: 0.02,
      },
      {
        n: 2,
        at: '2026-11-16T10:00:00Z',
        manual: true,
        status: 'skipped',
        reason: 'holds 12.5 USDC, needs 50',
        usd: null,
        amount: null,
        priceUsd: null,
        orderId: null,
        txHash: null,
        explorerUrl: null,
        gasUsd: null,
      },
    ],
    initiator: 'manual',
    sessionKey: null,
    createdAt: '2026-11-09T10:00:00Z',
    updatedAt: '2026-11-23T10:00:00Z',
    approvedAt: null,
    expiresAt: null,
    ...over,
  }
}

/** An armed stop on ETH, as `trading.trigger.list` answers it. */
export function trigger(over: Partial<Trigger> = {}): Trigger {
  return {
    id: 'trg_1',
    approval: null,
    name: 'Stop',
    kind: 'sell',
    status: 'armed',
    statusReason: null,
    chain: CARD_CHAIN,
    wallet: CARD_WALLET,
    token: card(ETH, 3200),
    quote: card(USDC, 1),
    condition: {
      direction: 'below',
      priceUsd: 3000,
      trailPct: null,
      fromPriceUsd: null,
      peakPriceUsd: null,
      stopPriceUsd: null,
      confirmTicks: 2,
      hits: 0,
      label: 'under $3,000',
    },
    action: {
      kind: 'sell',
      amountUsd: null,
      amountPct: 100,
      amount: null,
      estimatedUsd: 4800,
      slippagePct: null,
      needsApproval: false,
      approvalThresholdUsd: 500,
      dailyCapUsd: 2000,
      label: 'sell 100 % of ETH → USDC',
    },
    market: {
      priceUsd: 3200,
      armedPriceUsd: 3300,
      distancePct: -6.25,
      checkedAt: '2026-11-23T10:00:00Z',
      balance: null,
    },
    fires: [],
    result: null,
    validUntil: null,
    initiator: 'manual',
    sessionKey: null,
    createdAt: '2026-11-20T10:00:00Z',
    updatedAt: '2026-11-20T10:00:00Z',
    approvedAt: null,
    armedAt: '2026-11-20T10:00:00Z',
    triggeredAt: null,
    expiresAt: null,
    bracket: null,
    ...over,
  }
}

/** A paused bracket on ETH, as `trading.bracket.list` answers it. */
export function bracket(over: Partial<Bracket> = {}): Bracket {
  const base = trigger()
  const id = 'brk_1'
  const name = 'ETH bracket'
  return {
    ...base,
    id,
    name,
    kind: 'sell',
    status: 'paused',
    takeProfit: trigger({ id: 'trg_tp', bracket: { id, name, leg: 'tp' } }),
    stopLoss: trigger({ id: 'trg_sl', bracket: { id, name, leg: 'sl' } }),
    lines: {
      takeProfitUsd: 4000,
      stopLossUsd: 2800,
      trailPct: null,
      fromPriceUsd: null,
      takeProfitLabel: 'over $4,000',
      stopLossLabel: 'under $2,800',
    },
    action: { ...base.action, kind: 'sell', tpPct: null },
    market: {
      priceUsd: 3200,
      armedPriceUsd: 3300,
      checkedAt: '2026-11-23T10:00:00Z',
      balance: null,
      upsidePct: 25,
      downsidePct: -12.5,
      positionPct: 33,
      rewardRisk: 2,
      nearest: 'sl',
    },
    fired: null,
    ...over,
  }
}

const ENVELOPE = { version: 1, fetchedAt: '2026-11-23T10:00:00Z', warnings: [] }

/** A USDC / WETH deposit an agent proposed, as the engine plans it. */
export function lpAddOrder(over: Partial<Order> = {}): Order {
  const side = (human: string, raw: string, usd: number) => ({ human, raw, usd })
  return order({
    orderId: 'lp1',
    kind: 'lp_add',
    status: 'awaiting_approval',
    // What the engine files on an LP order: the position's raw liquidity.
    amountIn: '0.0000281172',
    expectedOut: null,
    minOut: null,
    valueUsd: 50,
    priceImpactPct: null,
    slippagePct: 1,
    plan: {
      op: 'add',
      tokenId: null,
      pool: { poolId: TX_HASH, tick: 0, feePct: '1%', hook: null },
      token: { address: ETH.address, symbol: 'WETH', decimals: 18, priceUsd: 2500 },
      quote: { address: USDC.address, symbol: 'USDC', decimals: 6, priceUsd: 1 },
      range: {
        tickLower: -100,
        tickUpper: 100,
        priceLower: 2000,
        priceUpper: 3000,
        mcapLower: null,
        mcapUpper: null,
      },
      liquidity: '28117200000000',
      expected: {
        base: side('0.01', '10000000000000000', 25),
        quote: side('25', '25000000', 25),
        usd: 50,
      },
      bounds: { base: '10100000000000000', quote: '25250000' },
      approvals: [
        {
          token: USDC.address,
          symbol: 'USDC',
          step: 'erc20->permit2',
          amountRaw: '25250000',
          needed: true,
        },
      ],
      oneSided: null,
    },
    ...over,
  })
}

/** One entry of `trading.approvals.list`, built from the item as the engine does. */
export function tradeApproval<K extends TradeApproval['kind']>(
  kind: K,
  item: Extract<TradeApproval, { kind: K }>['item'],
): TradeApproval {
  const row = item as Order & Mandate
  const ms = (v: number | string | null) => (typeof v === 'string' ? Date.parse(v) : v)
  return {
    kind,
    id: kind === 'order' ? row.orderId : row.id,
    sessionKey: row.sessionKey,
    createdAt: ms(row.createdAt) ?? 0,
    expiresAt: ms(row.expiresAt),
    digest: row.approval?.digest ?? null,
    legs: (row.approval as Order['approval'])?.legCount ?? 1,
    item,
  } as TradeApproval
}

/** Per signed trading write, the params the gateway accepts (`signed_requests.py`). */
const ACCEPTED: { params: Record<string, string[]>; recipient: string[] } = JSON.parse(
  readFileSync('../tests/fixtures/signed_trading_params.json', 'utf8'),
)

/** Refuses, as the gateway does, a signed trading write with a param no handler reads. */
class TradingRpc extends FakeRpc {
  override callSigned<T = unknown>(
    method: string,
    params: Record<string, unknown> = {},
  ): Promise<T> {
    const accepted = ACCEPTED.params[method]
    if (method.startsWith('trading.') && !accepted) throw new Error(`${method} is not signed`)
    const unread = accepted ? Object.keys(params).filter((name) => !accepted.includes(name)) : []
    for (const row of accepted && Array.isArray(params.recipients) ? params.recipients : [])
      unread.push(...Object.keys(row).filter((name) => !ACCEPTED.recipient.includes(name)))
    if (unread.length) throw new Error(`${method} does not read ${unread.join(', ')}`)
    return super.callSigned<T>(method, params)
  }
}

/** A FakeRpc answering every read of the Trading page with a healthy engine. */
export function tradingRpc(): FakeRpc {
  return new TradingRpc()
    .handle('trading.status', tradingStatus())
    .handle('wallet.status', vaultStatus())
    .handle('wallet.list', { wallets: [wallet(WALLET_A, 'Main', true)], primary: WALLET_A })
    .handle('trading.portfolio', portfolio())
    .handle('wallet.balances', { balances: [], chains: [chainRead()], updatedAt: NOW })
    .handle('trading.orders.list', { orders: [order()] })
    .handle('trading.history', { entries: [entry()] })
    .handle('trading.chart', {
      source: 'snapshots',
      range: '1d',
      points: [],
      stats: {
        priceUsd: 3200,
        priceNative: null,
        quoteSymbol: 'USDC',
        marketCapUsd: null,
        market: null,
        changePct: null,
      },
    })
    .handle('trading.lp.book', lpBook())
    .handle('trading.dca.list', {
      ...ENVELOPE,
      kind: 'mandates',
      mandates: [],
      totals: { count: 0, active: 0, spentUsd: 0, capUsd: 0, acquiredUsd: null },
    })
    .handle('trading.trigger.list', {
      ...ENVELOPE,
      kind: 'triggers',
      triggers: [],
      totals: { count: 0, armed: 0, awaiting: 0, triggered: 0 },
    })
    .handle('trading.bracket.list', {
      ...ENVELOPE,
      kind: 'brackets',
      brackets: [],
      totals: { count: 0, armed: 0, awaiting: 0, triggered: 0 },
    })
}
