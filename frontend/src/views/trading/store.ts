import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { useRpc } from '@/app/providers'
import { createEventInvalidator } from '@/lib/event-invalidation'
import { useConnection } from '@/stores/connection'
import { QUOTE_REFRESH_MS } from './logic'
import { CHAINS } from './types'
import type {
  AllowanceList,
  Balance,
  Bracket,
  BridgeQuote,
  BracketListPayload,
  ChainRead,
  Chart,
  ChartRange,
  Decoded,
  Entry,
  Limits,
  LpBook,
  Mandate,
  MandateListPayload,
  MarketsParams,
  MarketsPayload,
  NetworkStatus,
  Order,
  OrderApproval,
  OrderKind,
  OrderStatus,
  Portfolio,
  ProbeResult,
  Quote,
  SearchToken,
  Token,
  TradingStatus,
  Trigger,
  TriggerListPayload,
  Wallet,
  WalletStatus,
} from './types'

/**
 * Everything the Trading page reads from the gateway, as react-query hooks
 * over the wallet.* / trading.* RPC. Each hook names its query key so the
 * event listener below can knock the right ones stale: the gateway
 * broadcasts `trading.changed` after every order, sync, wallet or config
 * change, and `_hello` on reconnect.
 */

export const TRADING_KEYS = {
  status: ['trading', 'status'] as const,
  walletStatus: ['trading', 'wallet-status'] as const,
  wallets: ['trading', 'wallets'] as const,
  portfolio: (wallet?: string, includeHidden = false) =>
    ['trading', 'portfolio', wallet ?? 'all', includeHidden ? 'with-hidden' : 'shown'] as const,
  balances: (wallet?: string, includeHidden = false) =>
    ['trading', 'balances', wallet ?? 'all', includeHidden ? 'hidden' : 'visible'] as const,
  // `limit` and `wallet` shape the answer, so two callers asking for
  // different pages must not share one cache entry.
  orders: (status?: OrderStatus, limit?: number, wallet?: string, kind?: OrderKind) =>
    [
      'trading',
      'orders',
      status ?? 'any',
      limit ?? 'default',
      wallet ?? 'all',
      kind ?? 'any',
    ] as const,
  history: (wallet?: string, chainId?: number) =>
    ['trading', 'history', wallet ?? 'all', chainId ?? 'all'] as const,
  limits: (wallet: string) => ['trading', 'limits', wallet] as const,
  chart: (chainId: number, token: string, range: string) =>
    ['trading', 'chart', chainId, token.toLowerCase(), range] as const,
  allowances: (wallet?: string, chainId?: number) =>
    ['trading', 'allowances', wallet ?? 'primary', chainId ?? 'all'] as const,
  network: ['trading', 'network'] as const,
  /** The liquidity book (docs/lp-book.md), per wallet and chain filter. */
  lpBook: (wallet?: string, chainId?: number) =>
    ['trading', 'lp-book', wallet ?? 'all', chainId ?? 'all'] as const,
  /** DCA mandates (docs/dca.md): the live ones, or every one ever made. */
  dca: (all = false) => ['trading', 'dca', all ? 'all' : 'live'] as const,
  /** Price triggers (docs/triggers.md): the live ones, or every one ever made. */
  trigger: (all = false) => ['trading', 'trigger', all ? 'all' : 'live'] as const,
  /** Brackets (docs/brackets.md): the live ones, or every one ever made. */
  bracket: (all = false) => ['trading', 'bracket', all ? 'all' : 'live'] as const,
}

/** Gateway events after which trading data is stale. */
export const TRADING_EVENTS = [
  'trading.changed',
  'trading.approval.requested',
  'trading.order.finished',
  'trading.dca.changed',
  'trading.trigger.changed',
  'trading.trigger.fired',
  'trading.bracket.changed',
  '_hello',
] as const

/**
 * The part of a `QueryClient` the helpers below need, spelled out: the
 * desktop calls them with its own copy of the query library, and two copies
 * of the class are not the same type (see `@/lib/event-invalidation`).
 */
export interface TradingCache {
  invalidateQueries(filters: { queryKey: readonly unknown[] }): Promise<void>
  cancelQueries(filters: { queryKey: readonly unknown[] }): Promise<void>
  setQueryData<T>(
    queryKey: readonly unknown[],
    updater: (prev: T | undefined) => T | undefined,
  ): unknown
}

export function invalidateTrading(queryClient: Pick<TradingCache, 'invalidateQueries'>): void {
  void queryClient.invalidateQueries({ queryKey: ['trading'] })
}

const FINISHED_STATUSES: ReadonlySet<string> = new Set(['done', 'stopped', 'rejected', 'expired'])

/**
 * Writes one refreshed object (a trigger, a bracket) straight into its cached
 * lists, before the invalidation refetches them. Every trigger and bracket
 * write answers with the full object, yet the desk waited for a list read (5–8 s
 * on a live engine) and a just-stopped bracket read "Armed" all along, its
 * Stop offered again. A fetch already in flight is cancelled first: it may
 * have started before the write and would land the old state over the new.
 * The live list drops an object that has finished; a list that does not hold
 * it is left to the refetch.
 */
export async function primeTradingList<T extends { id: string; status: string }>(
  queryClient: Pick<TradingCache, 'cancelQueries' | 'setQueryData'>,
  keyOf: (all?: boolean) => readonly unknown[],
  field: 'triggers' | 'brackets',
  item: T | null | undefined,
): Promise<void> {
  if (!item?.id) return
  await queryClient.cancelQueries({ queryKey: keyOf().slice(0, 2) })
  for (const all of [false, true]) {
    queryClient.setQueryData<Record<string, unknown>>(keyOf(all), (prev) => {
      const list = prev?.[field]
      if (!prev || !Array.isArray(list)) return prev
      const rows = list as T[]
      const at = rows.findIndex((row) => row?.id === item.id)
      if (at < 0) return prev
      const next =
        !all && FINISHED_STATUSES.has(item.status)
          ? rows.filter((row) => row?.id !== item.id)
          : rows.map((row, i) => (i === at ? item : row))
      return { ...prev, [field]: next }
    })
  }
}

/**
 * Bind once from a mounted page: every trading event refetches whatever is
 * on screen (debounced, so a burst of order updates is one round). A read
 * still in flight is not sent again: see `createEventInvalidator`.
 */
export function useTradingInvalidation(enabled = true): void {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  useEffect(() => {
    if (!enabled) return
    const invalidator = createEventInvalidator(queryClient, ['trading'])
    const offs = TRADING_EVENTS.map((event) => rpc.on(event, invalidator.notify))
    return () => {
      offs.forEach((off) => off())
      invalidator.dispose()
    }
  }, [rpc, queryClient, enabled])
}

function useConnected(): boolean {
  return useConnection((s) => s.state === 'connected')
}

export function useTradingStatus(enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<TradingStatus>({
    queryKey: TRADING_KEYS.status,
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<TradingStatus>('trading.status', {})
    },
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
  })
}

export function useWalletStatus(enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<WalletStatus>({
    queryKey: TRADING_KEYS.walletStatus,
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<WalletStatus>('wallet.status', {})
    },
    refetchOnWindowFocus: true,
  })
}

interface WalletList {
  wallets?: Wallet[]
  primary?: string | null
}

export function useWallets(enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<WalletList>({
    queryKey: TRADING_KEYS.wallets,
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<WalletList>('wallet.list', {})
    },
    refetchOnWindowFocus: true,
  })
  const wallets = useMemo(() => query.data?.wallets ?? [], [query.data])
  return { ...query, wallets, primary: query.data?.primary ?? null }
}

/**
 * Holdings and totals. Junk tokens the engine hid are left out (and never
 * counted); `includeHidden` brings them back flagged `hidden`, for the
 * "show hidden" toggle.
 */
export function usePortfolio(wallet: string | undefined, enabled = true, includeHidden = false) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<Portfolio>({
    queryKey: TRADING_KEYS.portfolio(wallet, includeHidden),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<Portfolio>('trading.portfolio', {
        ...(wallet ? { wallet } : {}),
        ...(includeHidden ? { includeHidden: true } : {}),
      })
    },
    refetchInterval: 20_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
}

interface BalanceList {
  balances?: Balance[]
  /** Per wallet/chain freshness; see `ChainRead`. */
  chains?: ChainRead[]
  updatedAt?: number | null
}

/**
 * The ledger's view of a wallet's balances. This never makes the engine read
 * the chain: the engine's sync loop does, every settled swap does, and it
 * announces `trading.changed` when the ledger moves, which refetches this.
 * The interval is only a backstop for a missed event.
 */
/**
 * A wallet's holdings. `includeHidden` asks for the junk the engine normally
 * filters out too — flagged `hidden`, and the only way to see the dust a
 * burn is usually aimed at. It is part of the query key, so the two views
 * never overwrite each other in the cache.
 */
export function useBalances(wallet: string | undefined, enabled = true, includeHidden = false) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<BalanceList>({
    queryKey: TRADING_KEYS.balances(wallet, includeHidden),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<BalanceList>('wallet.balances', {
        ...(wallet ? { address: wallet } : {}),
        ...(includeHidden ? { includeHidden: true } : {}),
      })
    },
    refetchInterval: 60_000,
    placeholderData: (prev) => prev,
  })
  const balances = useMemo(() => query.data?.balances ?? [], [query.data])
  const chainReads = useMemo(() => query.data?.chains ?? [], [query.data])
  return { ...query, balances, chainReads }
}

interface OrderList {
  orders?: Order[]
  pendingApprovals?: number
}

export function useOrders(
  status: OrderStatus | undefined,
  enabled = true,
  limit = 50,
  wallet?: string,
  kind?: OrderKind,
) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<OrderList>({
    queryKey: TRADING_KEYS.orders(status, limit, wallet, kind),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<OrderList>('trading.orders.list', {
        ...(status ? { status } : {}),
        ...(wallet ? { wallet } : {}),
        ...(kind ? { kind } : {}),
        limit,
      })
    },
    refetchInterval: 15_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
  const orders = useMemo(() => query.data?.orders ?? [], [query.data])
  return { ...query, orders, pendingApprovals: query.data?.pendingApprovals ?? 0 }
}

interface BatchResult {
  orders?: Order[]
  batchId?: string
  /** The batch's approval: every leg and the digest an approve must echo. */
  approval?: OrderApproval | null
}

const NO_BATCHES: ReadonlyMap<string, Order[]> = new Map()

/**
 * Every leg of each multisend named, keyed by batch id. The orders page is a
 * window over the newest orders, and a batch's legs can fall on both sides of
 * its edge — while the engine decides every awaiting leg as one. A card must
 * therefore be built from the batch, not from the page. Keys start with
 * `trading`, so the event listener refreshes these with everything else.
 */
export function useBatchLegs(
  batchIds: readonly string[],
  enabled = true,
): ReadonlyMap<string, Order[]> {
  const rpc = useRpc()
  const connected = useConnected()
  const results = useQueries({
    queries: batchIds.map((batchId) => ({
      queryKey: ['trading', 'batch', batchId] as const,
      enabled: connected && enabled,
      queryFn: async () => {
        await rpc.waitForConnection()
        return rpc.call<BatchResult>('trading.orders.batch', { batchId })
      },
      refetchInterval: 15_000,
      placeholderData: (prev: BatchResult | undefined) => prev,
    })),
  })
  // `results` is a new array every render; the stamps are what changes.
  const stamps = results.map((r) => r.dataUpdatedAt).join(',')
  const ids = batchIds.join(',')
  return useMemo(() => {
    if (batchIds.length === 0) return NO_BATCHES
    const map = new Map<string, Order[]>()
    results.forEach((r, i) => {
      const id = batchIds[i]
      if (id && r.data?.orders) map.set(id, r.data.orders)
    })
    return map
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stamps, ids])
}

/** The number on the sidebar badge. Cheap: one small query, event-driven. */
export function usePendingApprovals(enabled = true): number {
  const { pendingApprovals, orders } = useOrders('awaiting_approval', enabled, 20)
  return pendingApprovals || orders.length
}

interface HistoryPage {
  entries?: Entry[]
  nextBefore?: number | null
}

export function useHistory(
  wallet: string | undefined,
  chainId: number | undefined,
  enabled = true,
) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<HistoryPage>({
    queryKey: TRADING_KEYS.history(wallet, chainId),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<HistoryPage>('trading.history', {
        ...(wallet ? { wallet } : {}),
        ...(chainId ? { chainId } : {}),
        limit: 100,
      })
    },
    refetchInterval: 30_000,
    placeholderData: (prev) => prev,
  })
  const entries = useMemo(() => query.data?.entries ?? [], [query.data])
  return { ...query, entries, nextBefore: query.data?.nextBefore ?? null }
}

export function useLimits(wallet: string | null) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<Limits>({
    queryKey: TRADING_KEYS.limits(wallet ?? ''),
    enabled: connected && Boolean(wallet),
    queryFn: async () => {
      await rpc.waitForConnection()
      const raw = await rpc.call<Limits & { approvalThresholdUsd?: number }>('trading.limits', {
        wallet,
      })
      // The engine names the threshold `approvalThresholdUsd`; the desk reads `thresholdUsd`.
      return { ...raw, thresholdUsd: raw.thresholdUsd ?? raw.approvalThresholdUsd ?? 0 }
    },
    refetchInterval: 30_000,
  })
}

export function useChart(chainId: number, token: string | null, range: ChartRange) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<Chart>({
    queryKey: TRADING_KEYS.chart(chainId, token ?? '', range),
    enabled: connected && Boolean(token),
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<Chart>('trading.chart', { chainId, token, range })
    },
    staleTime: 60_000,
  })
}

export interface QuoteParams {
  chainId: number
  wallet: string
  tokenIn: string
  tokenOut: string
  amountIn: string
  slippagePct?: number
}

/**
 * A live price for the swap form. Refetches every 15 s while the form is
 * complete; `fetchedAt` drives the countdown ring so the person can see
 * the price ageing rather than being surprised by a stale one.
 */
export function useQuote(params: QuoteParams | null) {
  const rpc = useRpc()
  const connected = useConnected()
  const key = params
    ? [
        'trading',
        'quote',
        params.chainId,
        params.wallet,
        params.tokenIn.toLowerCase(),
        params.tokenOut.toLowerCase(),
        params.amountIn,
        params.slippagePct ?? 'auto',
      ]
    : ['trading', 'quote', 'none']
  const query = useQuery<Quote>({
    queryKey: key,
    enabled: connected && params !== null,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<Quote>('trading.quote', { ...params, initiator: 'manual' })
    },
    refetchInterval: QUOTE_REFRESH_MS,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: QUOTE_REFRESH_MS,
    placeholderData: (prev) => prev,
  })
  // A price shown from the previous params is about another swap: it is
  // already expired as far as the countdown is concerned.
  const fetchedAt = query.isPlaceholderData ? 0 : query.dataUpdatedAt
  return { ...query, fetchedAt }
}

export interface SwapParams {
  chainId: number
  wallets?: string[] | 'all'
  tokenIn: string
  tokenOut: string
  amountIn?: string
  amountPct?: number
  slippagePct?: number
  note?: string
  /** The quote the person confirmed, in base units: the engine re-quotes and
   *  answers `trading.price_moved` instead of filling at a worse price. */
  expectedOutRaw?: string
  minOutRaw?: string
  quoteId?: string
}

interface SwapResult {
  orders: Order[]
}

/**
 * A swap typed by the user: it runs at once, so with Touch ID on the
 * fingerprint comes first (`touchId` names it in the sheet; never sent).
 */
export function useSwap() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ touchId, ...params }: SwapParams & { touchId?: WriteContext }) =>
      gatedCall<SwapResult>(
        (m, p) => rpc.call(m, p),
        'trading.swap',
        { ...params, initiator: 'manual' },
        touchId,
      ),
    onSettled: () => invalidateTrading(queryClient),
  })
}

export interface BridgeParams {
  /** The origin chain; `toChainId` is where the same asset lands. */
  chainId: number
  toChainId: number
  /** The origin token's address (the gas coin's zero address for ETH). */
  token: string
  amount: string
  wallet: string
}

/**
 * A live price for the bridge form (docs/bridge.md), on the swap quote's
 * cadence: Relay is asked again every 15 s while the form is complete.
 */
export function useBridgeQuote(params: BridgeParams | null) {
  const rpc = useRpc()
  const connected = useConnected()
  const key = params
    ? [
        'trading',
        'bridge-quote',
        params.chainId,
        params.toChainId,
        params.wallet,
        params.token.toLowerCase(),
        params.amount,
      ]
    : ['trading', 'bridge-quote', 'none']
  const query = useQuery<BridgeQuote>({
    queryKey: key,
    enabled: connected && params !== null,
    queryFn: async () => {
      await rpc.waitForConnection()
      const res = await rpc.call<{ quote: BridgeQuote }>('trading.bridge.quote', {
        ...params,
        initiator: 'manual',
      })
      return res.quote
    },
    refetchInterval: QUOTE_REFRESH_MS,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: QUOTE_REFRESH_MS,
    placeholderData: (prev) => prev,
  })
  // As for a swap: a price kept from the previous params is already expired.
  const fetchedAt = query.isPlaceholderData ? 0 : query.dataUpdatedAt
  return { ...query, fetchedAt }
}

/**
 * A bridge typed by the user: it runs at once, so with Touch ID on the
 * fingerprint comes first (`touchId` names it in the sheet; never sent).
 * `minOutRaw` / `expectedOutRaw` are the quote the person confirmed, in base
 * units of the token that arrives: the engine answers `trading.price_moved`
 * instead of bridging at a worse price.
 */
export function useBridge() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({
      touchId,
      ...params
    }: BridgeParams & { minOutRaw?: string; expectedOutRaw?: string; touchId?: WriteContext }) =>
      gatedCall<{ order: Order }>(
        (m, p) => rpc.call(m, p),
        'trading.bridge.create',
        { ...params, initiator: 'manual' },
        touchId,
      ),
    onSettled: () => invalidateTrading(queryClient),
  })
}

export interface SendRecipient {
  to: string
  amount?: string
  amountUsd?: number
}

export interface SendParams {
  chainId: number
  wallet?: string
  token: string
  recipients: SendRecipient[]
  note?: string
}

interface SendResult {
  orders: Order[]
  batchId: string | null
}

/**
 * A send typed by the user: it runs at once, one leg per recipient, so with
 * Touch ID on the fingerprint comes first (`touchId` names it; never sent).
 */
export function useSend() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ touchId, ...params }: SendParams & { touchId?: WriteContext }) =>
      gatedCall<SendResult>(
        (m, p) => rpc.call(m, p),
        'trading.send',
        { ...params, initiator: 'manual' },
        touchId,
      ),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/**
 * What a wallet has approved others to spend. The engine scans the wallet's
 * own Approval logs incrementally and reads each allowance live, so a row
 * that shows here is spendable right now.
 */
export function useAllowances(wallet: string | undefined, chainId?: number, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<AllowanceList>({
    queryKey: TRADING_KEYS.allowances(wallet, chainId),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<AllowanceList>('trading.allowances.list', {
        ...(wallet ? { wallet } : {}),
        ...(chainId ? { chainId } : {}),
      })
    },
    // A first pass over an old wallet takes a while; while the engine is
    // still walking blocks the list is re-read often, then settles down.
    refetchInterval: (q) => (q.state.data?.scanning ? 3_000 : 60_000),
    placeholderData: (prev) => prev,
  })
  const allowances = useMemo(() => query.data?.allowances ?? [], [query.data])
  return {
    ...query,
    allowances,
    unlimitedCount: query.data?.unlimitedCount ?? 0,
    scanning: query.data?.scanning === true,
  }
}

/** `approve(spender, 0)`, typed by the user: runs at once. */
export function useRevoke() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { chainId: number; wallet?: string; token: string; spender: string }) =>
      gatedCall<{ order: Order }>((m, p) => rpc.call(m, p), 'trading.allowances.revoke', {
        ...params,
        initiator: 'manual',
      }),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/** Head block, block age, gas and RPC latency per chain; the engine caches it briefly. */
export function useNetwork(enabled = true, intervalMs = 20_000) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<NetworkStatus>({
    queryKey: TRADING_KEYS.network,
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<NetworkStatus>('trading.network', {})
    },
    refetchInterval: intervalMs,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
  const chains = useMemo(() => query.data?.chains ?? [], [query.data])
  return { ...query, chains }
}

/** Explain a transaction hash, or raw calldata, on a chain. */
export function useDecode() {
  const rpc = useRpc()
  return useMutation({
    mutationFn: (params: { chainId: number; txHash?: string; data?: string; to?: string }) =>
      rpc.call<Decoded>('trading.decode', params),
  })
}

/* ── The one door every write goes through ───────────────────────────────── */

/**
 * What the caller of a write already holds, so the confirmation in front of
 * it (the desktop's Touch ID sheet) can name what is being approved without
 * a read. Never sent to the engine.
 */
export interface WriteContext {
  order?: Order
  /** A batch's legs: the engine approves every one at once. */
  legs?: readonly Order[]
  mandate?: Mandate
  trigger?: Trigger
  bracket?: Bracket
  /** A swap or send typed at the desk: its words ("0.5 ETH → USDC")… */
  what?: string
  /** …and what it moves in USD, when known (unknown is high-risk). */
  valueUsd?: number | null
  /** The wallet's name, for a vault write. */
  label?: string
  /**
   * A batch's approval block: the digest and the text it hashes, for a
   * surface that signs the approval (a paired desktop) to bind to.
   */
  approval?: { digest?: string | null; canonical?: string | null } | null
}

export type RpcCall = (method: string, params: Record<string, unknown>) => Promise<unknown>

/**
 * Every trading/wallet write a console sends: the names, and nothing about
 * them. Which of these a person confirms, and how, belongs to the surface
 * that sends it and to the gateway: the desktop has its own Touch ID table
 * (`stores/trading.ts`), and from a paired device the gateway asks for a
 * signed request for the methods of its own `signed` class
 * (`gateway/rpc/device_classes.py`). Nothing here says a write needs no
 * confirmation.
 *
 * The desktop's table is typed against these names, so a write added here
 * does not compile there until it is classified.
 */
export const TRADING_WRITES = [
  'trading.orders.approve',
  'trading.orders.reject',
  'trading.swap',
  'trading.send',
  'trading.bridge.create',
  'trading.allowances.revoke',
  'trading.unwrap',
  'trading.sync',
  'trading.tokens.hide',
  'trading.probe',
  'trading.lp.add',
  'trading.lp.collect',
  'trading.lp.remove',
  'trading.dca.create',
  'trading.dca.update',
  'trading.dca.approve',
  'trading.dca.run',
  'trading.dca.resume',
  'trading.dca.reject',
  'trading.dca.pause',
  'trading.dca.stop',
  'trading.trigger.create',
  'trading.trigger.approve',
  'trading.trigger.fire',
  'trading.trigger.resume',
  'trading.trigger.reject',
  'trading.trigger.pause',
  'trading.trigger.stop',
  'trading.bracket.create',
  'trading.bracket.approve',
  'trading.bracket.fire',
  'trading.bracket.resume',
  'trading.bracket.reject',
  'trading.bracket.pause',
  'trading.bracket.stop',
  'wallet.changePassword',
  'wallet.export',
  'wallet.remove',
  'wallet.removeBatch',
  'wallet.create',
  'wallet.createBatch',
  'wallet.exportBatch',
  'wallet.import',
  'wallet.importBatch',
  'wallet.lock',
  'wallet.rename',
  'wallet.setPrimary',
  'wallet.setUnlockMode',
  'wallet.setup',
  'wallet.unlock',
] as const

export type TradingWrite = (typeof TRADING_WRITES)[number]

/**
 * How a surface sends one write: whatever stands in front of it first (the
 * desktop's fingerprint), then the RPC. It resolves with the RPC's answer,
 * and throws with nothing sent when the person said no. It is handed the
 * call, not asked for a yes or no, because what stands in front of a write
 * may decide what is sent with it.
 */
export type TradingWriteGate = (
  call: RpcCall,
  method: string,
  params: Record<string, unknown>,
  ctx: WriteContext,
) => Promise<unknown>

let writeGate: TradingWriteGate | null = null

/**
 * A surface installs its gate once, at module load (the desktop does in its
 * `stores/trading.ts`). Null takes it away again, for tests.
 */
export function installTradingWriteGate(gate: TradingWriteGate | null): void {
  writeGate = gate
}

/**
 * Send one write through the surface's gate. The store sends writes no other
 * way, so a surface that installed no gate sends none at all: it fails
 * closed instead of letting a write through unasked.
 */
export async function gatedCall<T>(
  call: RpcCall,
  method: string,
  params: Record<string, unknown>,
  ctx: WriteContext = {},
): Promise<T> {
  if (!writeGate) throw new Error(`No write gate is installed; ${method} was not sent.`)
  return (await writeGate(call, method, params, ctx)) as T
}

/** One decision on an order. `order` (and a batch's `legs`) name an approval in the Touch ID sheet. */
export interface OrderDecision {
  orderId: string
  approve: boolean
  order?: Order
  legs?: readonly Order[]
}

/**
 * The one door every order decision goes through (the desk's cards, the
 * BOOK, the Trading tab), so an approval cannot skip Touch ID: with the
 * setting on, the prompt comes first and a cancelled or failed one throws
 * `TouchIdDeclined` (already toasted) without sending anything. A batch leg
 * decided without its legs reads them from the cache, as the card does.
 */
export function useOrderDecision() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    // A reject carries no reason here: the engine records the bare "user"
    // itself, and a placeholder reason was stored as "user: user".
    mutationFn: async ({ orderId, approve, order, legs }: OrderDecision) => {
      const batchId = order?.batchId
      if (!approve) {
        return gatedCall<{ order: Order }>(
          (m, p) => rpc.call(m, p),
          'trading.orders.reject',
          { orderId },
          { order, legs },
        )
      }
      let batch = batchId
        ? queryClient.getQueryData<BatchResult>(['trading', 'batch', batchId])
        : undefined
      if (batchId && !batch?.approval?.digest) {
        // One approve runs every leg, so the engine takes it only with the
        // digest it serves beside all of them (trading.orders.batch).
        batch = await queryClient.fetchQuery({
          queryKey: ['trading', 'batch', batchId] as const,
          queryFn: () => rpc.call<BatchResult>('trading.orders.batch', { batchId }),
          staleTime: 0,
        })
      }
      const cached = batch?.orders
      const digest = batchId ? batch?.approval?.digest : order?.approval?.digest
      return gatedCall<{ order: Order }>(
        (m, p) => rpc.call(m, p),
        'trading.orders.approve',
        digest ? { orderId, approvalDigest: digest } : { orderId },
        { order, legs: legs?.length ? legs : cached, approval: batchId ? batch?.approval : null },
      )
    },
    onSettled: () => invalidateTrading(queryClient),
  })
}

/**
 * Hide a junk token, or show one the engine hid. The user's call is final:
 * the engine's classifier never reverses it.
 */
export function useTokenVisibility() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { chainId: number; address: string; hidden: boolean }) =>
      gatedCall<{ token: Token & { hidden: boolean } }>(
        (m, p) => rpc.call(m, p),
        'trading.tokens.hide',
        params,
      ),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/** WETH an L2 handed back instead of ETH, turned into ETH (amount omitted = all). */
export function useUnwrap() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { chainId: number; wallet: string; amount?: string }) =>
      gatedCall<{ txHash: string }>((m, p) => rpc.call(m, p), 'trading.unwrap', params),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/**
 * Every LP position of the desk's wallets (Uniswap, Aero, Aerodrome), from
 * the engine's cache. The engine reads the chain only while someone asks:
 * keep this disabled unless the Liquidity tab is on screen. It answers at
 * once and refreshes behind the answer; `trading.changed` (which knocks every
 * `['trading']` key stale) says when the fresh rows are in, so the interval
 * is only what keeps the engine's cache warm while the tab stays open.
 */
export function useLpBook(wallet: string | undefined, chainId: number | undefined, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<LpBook>({
    queryKey: TRADING_KEYS.lpBook(wallet, chainId),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<LpBook>('trading.lp.book', {
        ...(wallet ? { wallet } : {}),
        ...(chainId ? { chainId } : {}),
      })
    },
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
}

/**
 * Collect a Uniswap V4 position's fees, or take the whole position out. Either
 * parks an order for approval: nothing is signed until its card is approved
 * (which is where Touch ID stands), so the write itself is not gated.
 */
export function useLpWrite() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { action: 'collect' | 'remove'; chainId: number; tokenId: string }) =>
      gatedCall<{ order: Order }>(
        (m, p) => rpc.call(m, p),
        params.action === 'collect' ? 'trading.lp.collect' : 'trading.lp.remove',
        { chainId: params.chainId, tokenId: params.tokenId, initiator: 'manual' },
      ),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/** Ask the engine to re-read the chain now (it honours one every few seconds). */
export function useLpRefresh() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { wallet?: string; chainId?: number }) =>
      rpc.call<LpBook>('trading.lp.book', { ...params, refresh: true }),
    onSuccess: (book, params) =>
      queryClient.setQueryData(TRADING_KEYS.lpBook(params.wallet, params.chainId), book),
  })
}

export function useSync() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (params: { wallet?: string; full?: boolean }) =>
      gatedCall<{ started: boolean }>((m, p) => rpc.call(m, p), 'trading.sync', params),
    onSettled: () => invalidateTrading(queryClient),
  })
}

/**
 * One mutation for every vault/wallet write; the sheet picks the method.
 * A private-key export and a wallet removal ask for Touch ID
 * first whenever Settings › Security is not Off, whatever the risk: the
 * prompt runs before the password leaves the renderer, and a declined one
 * throws `TouchIdDeclined` (already toasted) with nothing sent.
 */
export function useWalletMutation<T = unknown>() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      method,
      params,
      label,
    }: {
      method: string
      params: Record<string, unknown>
      /** The wallet's name, for the Touch ID sheet; never sent. */
      label?: string
    }) => {
      const address = typeof params.address === 'string' ? params.address : ''
      const known =
        label ??
        queryClient
          .getQueryData<WalletList>(TRADING_KEYS.wallets)
          ?.wallets?.find((w) => w.address.toLowerCase() === address.toLowerCase())?.label
      return gatedCall<T>((m, p) => rpc.call(m, p), method, params, { label: known })
    },
    onSettled: () => invalidateTrading(queryClient),
  })
}

/** Is the swap route (the AgentOS DEX) reachable from the gateway? */
export function useProbe() {
  const rpc = useRpc()
  return useMutation({
    mutationFn: () => gatedCall<ProbeResult>((m, p) => rpc.call(m, p), 'trading.probe', {}),
  })
}

interface SearchResult {
  tokens?: SearchToken[]
}

/** Debounced token search for the picker. */
/**
 * Token search across every chain the desk trades, not just the ticket's.
 *
 * A symbol or an address is a poor place to make someone guess which network
 * they are on — a Robinhood Chain address pasted while the ticket sits on Base
 * used to find nothing. One query per chain, run together and merged; each
 * result carries its own chainId, so the picker can show where it lives and
 * move the ticket if you take it. `first` is only an ordering preference: the
 * chain already on screen leads.
 */
export function useTokenSearch(first: number, query: string) {
  const rpc = useRpc()
  const connected = useConnected()
  const [debounced, setDebounced] = useState(query)
  useEffect(() => {
    const id = setTimeout(() => setDebounced(query.trim()), 220)
    return () => clearTimeout(id)
  }, [query])
  const results = useQueries({
    queries: CHAINS.map((c) => ({
      // Outside the `trading` prefix, like Markets: what a symbol means does
      // not move with an order, and every `trading.*` event refetching six
      // lookups made the Markets board fall back to "Looking up…" each time.
      queryKey: ['trading-tokens', c.id, debounced.toLowerCase()],
      enabled: connected && debounced.length >= 2,
      queryFn: async () => {
        await rpc.waitForConnection()
        return rpc.call<SearchResult>('trading.tokens.search', {
          chainId: c.id,
          query: debounced,
        })
      },
      staleTime: 30_000,
      retry: false,
    })),
  })
  const isFetching = results.some((r) => r.isFetching)
  // A first read with nothing in hand yet. A background refresh of an answer
  // already shown is `isFetching` but not this, so callers can keep showing it.
  const isLoading = results.some((r) => r.isLoading)
  // `results` is a new array on every render, so memoising on it would never
  // hit. The stamps are what actually change when a chain answers.
  const stamps = results.map((r) => r.dataUpdatedAt).join(',')
  const rows = results.flatMap((r) => r.data?.tokens ?? [])
  const tokens = useMemo(
    // The ticket's own chain leads; within a chain the engine's own ranking
    // survives, so an exact symbol match still comes first.
    () => [...rows].sort((a, b) => Number(b.chainId === first) - Number(a.chainId === first)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [stamps, first, debounced],
  )
  return { isFetching, isLoading, tokens, debounced }
}

/* ── Markets (docs/markets.md) ───────────────────────────────────────────── */

/**
 * The query key of one Markets read: every param, with the engine's defaults
 * filled in so `{}` and `{ side: 'all' }` share an entry. Deliberately outside
 * the `trading` prefix: `trading.changed` fires on every order, and a refetch
 * per order would spend GeckoTerminal's 30 requests a minute on nothing new.
 */
export function marketsKey(p: MarketsParams) {
  return [
    'trading-markets',
    p.chainId,
    p.target.trim().toLowerCase(),
    p.side ?? 'all',
    p.minTvlUsd ?? 10_000,
    p.limit ?? 50,
    Boolean(p.lookalikes),
    Boolean(p.deep),
  ] as const
}

/**
 * Every pool a token trades in, on every DEX of the chain (`trading.markets`).
 * A minute fresh: the engine caches the source pages for two, so a refetch
 * inside that is free and outside it is one rate-limited call.
 */
export function useMarkets(params: MarketsParams, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  return useQuery<MarketsPayload>({
    queryKey: marketsKey(params),
    enabled: connected && enabled && params.target.trim().length > 0,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<MarketsPayload>('trading.markets', { ...params })
    },
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  })
}

/* ── DCA mandates (docs/dca.md) ──────────────────────────────────────────── */

const NO_MANDATES: Mandate[] = []

/**
 * The engine's DCA mandates: live ones (awaiting approval, active, paused),
 * or every one with `all`. The key starts with `trading`, so `trading.changed`
 * — which the engine emits on every mandate change — refreshes it, and
 * `trading.dca.changed` is in TRADING_EVENTS for the same reason.
 */
export function useMandates(all = false, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<MandateListPayload>({
    queryKey: TRADING_KEYS.dca(all),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<MandateListPayload>('trading.dca.list', all ? { all: true } : {})
    },
    // A countdown lives on the row; the list itself only moves when the
    // engine says so (events), with a slow backstop for a missed one.
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
  const mandates = useMemo(
    () => (Array.isArray(query.data?.mandates) ? query.data.mandates : NO_MANDATES),
    [query.data],
  )
  return { ...query, mandates, totals: query.data?.totals ?? null }
}

/* ── Price triggers (docs/triggers.md) ───────────────────────────────────── */

const NO_TRIGGERS: Trigger[] = []

/**
 * The engine's price triggers: live ones (awaiting approval, armed,
 * triggered, paused), or every one with `all`. `trading.changed` (emitted on
 * every trigger change) and `trading.trigger.changed` / `.fired` (in
 * TRADING_EVENTS) refresh it; the price and distance move with the engine's
 * own checks, so a slow poll backs up the events.
 */
export function useTriggers(all = false, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<TriggerListPayload>({
    queryKey: TRADING_KEYS.trigger(all),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<TriggerListPayload>('trading.trigger.list', all ? { all: true } : {})
    },
    // The engine re-reads the price every 30 s without an event per check.
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
  const triggers = useMemo(
    () => (Array.isArray(query.data?.triggers) ? query.data.triggers : NO_TRIGGERS),
    [query.data],
  )
  return { ...query, triggers, totals: query.data?.totals ?? null }
}

/* ── Brackets: take-profit + stop-loss as one object (docs/brackets.md) ──── */

const NO_BRACKETS: Bracket[] = []

/**
 * The engine's brackets: live ones, or every one with `all`. A bracket's legs
 * never appear in `trading.trigger.list`; this list is where they are seen.
 * `trading.changed` and `trading.bracket.changed` (in TRADING_EVENTS) refresh
 * it; the distances move with the engine's own checks, so a slow poll backs
 * up the events as for triggers.
 */
export function useBrackets(all = false, enabled = true) {
  const rpc = useRpc()
  const connected = useConnected()
  const query = useQuery<BracketListPayload>({
    queryKey: TRADING_KEYS.bracket(all),
    enabled: connected && enabled,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<BracketListPayload>('trading.bracket.list', all ? { all: true } : {})
    },
    refetchInterval: 30_000,
    refetchOnWindowFocus: true,
    placeholderData: (prev) => prev,
  })
  const brackets = useMemo(
    () => (Array.isArray(query.data?.brackets) ? query.data.brackets : NO_BRACKETS),
    [query.data],
  )
  return { ...query, brackets, totals: query.data?.totals ?? null }
}
