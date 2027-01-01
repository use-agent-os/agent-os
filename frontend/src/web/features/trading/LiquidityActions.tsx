import { useQuery } from '@tanstack/react-query'
import { useId, useState, type FormEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import type { LpPoolPayload } from '@/views/chat/transcript/lp'
import { lpActions, positionTag, type LpAction } from '@/views/trading/liquidity-logic'
import { errorText, formatUsd, sameAddress } from '@/views/trading/logic'
import { CHAINS, type LpPosition, type Token, type Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { ChainField, Field, Text } from './AutomateView'
import { positive } from './AutomationControls'
import { clampSym, clampText } from './safety'
import { TermRow, Warning, WalletField, useDebounced, usePayer } from './ticket'
import { TokenField } from './TokenField'
import { ask, isSignCancelled, useTradingWrite, type TradingWriteMethod } from './writes'

// Liquidity writes on a paired browser: collect a position's fees, take a
// position out, add to one, open one. Each is signed with the passkey and
// each only creates an order: the engine parks every liquidity order for
// approval, so nothing moves until that order is approved in Orders.

const ROW_WRITES = {
  collect: 'trading.lp.collect',
  remove: 'trading.lp.remove',
} as const satisfies Record<LpAction, TradingWriteMethod>

const ROW_LABELS: Record<LpAction, MessageKey> = {
  collect: 'webTrading.lpCollect',
  remove: 'webTrading.lpRemove',
}

/** How a position is named to a screen reader: its pair and its number. */
export function positionName(p: LpPosition): string {
  const pair = `${clampSym(p.token.symbol)}/${clampSym(p.quote.symbol)}`
  const tag = positionTag(p)
  return tag ? `${pair} ${tag}` : pair
}

/** Whether a deposit can be added to this position from this page. */
export function canAddTo(p: LpPosition): boolean {
  return p.protocol.key === 'uniswap_v4' && !!p.tokenId && p.owner.inApp && p.status !== 'closed'
}

/** The buttons on a position's row. Empty for a protocol the engine only lists. */
export function LpRowActions({
  position,
  onAdd,
  onSubmitted,
}: {
  position: LpPosition
  /** Opens the deposit form for this position. */
  onAdd: () => void
  /** The engine made the order: the page moves to Orders. */
  onSubmitted: () => void
}) {
  const write = useTradingWrite()
  const actions = lpActions(position)
  const add = canAddTo(position)
  if (actions.length === 0 && !add) return null
  const name = positionName(position)
  return (
    <div className="flex flex-wrap items-center justify-end gap-2" data-testid="trd-lp-actions">
      {actions.map((action) => (
        <Button
          key={action}
          type="button"
          variant="ghost"
          size="sm"
          disabled={write.isPending}
          aria-label={`${t(ROW_LABELS[action])}: ${name}`}
          onClick={() =>
            write.mutate(
              {
                method: ROW_WRITES[action],
                params: {
                  chainId: position.chain.id,
                  tokenId: position.tokenId,
                  initiator: 'manual',
                },
                done: t('webTrading.lpParked'),
              },
              { onSuccess: onSubmitted },
            )
          }
        >
          {t(ROW_LABELS[action])}
        </Button>
      ))}
      {add ? (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={write.isPending}
          aria-label={`${t('webTrading.lpAdd')}: ${name}`}
          onClick={onAdd}
        >
          {t('webTrading.lpAdd')}
        </Button>
      ) : null}
    </div>
  )
}

/** Sends one deposit and reports it; a closed sheet leaves the form as it was. */
function useDeposit(onSubmitted: () => void) {
  const write = useTradingWrite()
  const [problem, setProblem] = useState<string | null>(null)
  const deposit = (params: Record<string, unknown>) => {
    setProblem(null)
    write.mutate(
      {
        method: 'trading.lp.add',
        params: { ...params, initiator: 'manual' },
        done: t('webTrading.lpParked'),
        quiet: true,
      },
      {
        onSuccess: onSubmitted,
        onError: (err) => {
          if (!isSignCancelled(err)) setProblem(errorText(err))
        },
      },
    )
  }
  return { deposit, problem, pending: write.isPending }
}

function DepositFooter({
  problem,
  pending,
  ready,
  usd,
}: {
  problem: string | null
  pending: boolean
  ready: boolean
  usd: string
}) {
  return (
    <>
      {problem ? (
        <p role="alert" className="text-small text-danger" data-testid="trd-lp-problem">
          {problem}
        </p>
      ) : null}
      <Button type="submit" variant="primary" disabled={!ready || pending}>
        {pending
          ? t('webTrading.swapSending')
          : ready
            ? t('webTrading.lpSubmit', { usd })
            : t('webTrading.lpSubmitIdle')}
      </Button>
      <p className="trd-note">{t('webTrading.lpSignNote')}</p>
    </>
  )
}

/** A deposit into a position that exists: its pool and its range stay as they are. */
export function LpTopUpForm({
  position,
  onClose,
  onSubmitted,
}: {
  position: LpPosition
  onClose: () => void
  onSubmitted: () => void
}) {
  const id = useId()
  const [usdText, setUsdText] = useState('')
  const { deposit, problem, pending } = useDeposit(onSubmitted)
  const usd = positive(usdText)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (usd === null || !position.tokenId) return
    deposit({
      chainId: position.chain.id,
      toPosition: position.tokenId,
      usd,
      wallet: position.owner.address,
    })
  }
  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-lp-topup">
        <CardHeader
          title={t('webTrading.lpTopUpTitle', { name: positionName(position) })}
          action={
            <Button type="button" variant="ghost" size="sm" onClick={onClose}>
              {t('webTrading.lpClose')}
            </Button>
          }
        />
        <Field id={`${id}-usd`} label={t('webTrading.lpUsd')} hint={t('webTrading.lpUsdHint')}>
          <Text
            id={`${id}-usd`}
            value={usdText}
            onChange={setUsdText}
            bad={usdText.trim() !== '' && usd === null}
            placeholder="100"
          />
        </Field>
        <DepositFooter
          problem={problem}
          pending={pending}
          ready={usd !== null}
          usd={usdText.trim()}
        />
      </form>
    </Card>
  )
}

type RangeKind = 'pct' | 'above' | 'below' | 'full'

const RANGES: readonly { value: RangeKind; key: MessageKey }[] = [
  { value: 'pct', key: 'webTrading.lpRangePct' },
  { value: 'above', key: 'webTrading.lpRangeAbove' },
  { value: 'below', key: 'webTrading.lpRangeBelow' },
  { value: 'full', key: 'webTrading.lpRangeFull' },
]

/** The fee tiers a pool is asked for by; none asks for the token's deepest one. */
const FEES = ['0.01%', '0.05%', '0.3%', '1%'] as const

/**
 * A range as the gateway reads it, or null for a width it would refuse:
 * a percent above 0, and below 100 wherever the price would have to fall by it.
 */
export function rangeSpec(kind: RangeKind, widthText: string): string | null {
  if (kind === 'full') return 'full'
  const width = positive(widthText)
  if (width === null) return null
  if (kind !== 'above' && width >= 100) return null
  return `${kind}:${width}`
}

interface PoolRequest {
  chainId: number
  target: string
  quote?: string
  feePct?: string
}

const POOL_ID = /^0x[0-9a-fA-F]{64}$/
const ADDRESS = /^0x[0-9a-fA-F]{40}$/

/**
 * Whether what the engine read is a pool this form can show and pin: a whole
 * pool id, for the token asked about, paired with the one chosen if one was.
 */
function isPoolOf(read: LpPoolPayload, asked: PoolRequest): boolean {
  const quote = read.quote?.address ?? ''
  return (
    POOL_ID.test(read.pool?.poolId ?? '') &&
    read.chain?.id === asked.chainId &&
    sameAddress(read.token?.address, asked.target) &&
    ADDRESS.test(quote) &&
    (!asked.quote || sameAddress(quote, asked.quote))
  )
}

/** The pool a new position would go into: the deepest one that fits the form. */
function useDepositPool(request: PoolRequest | null) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  return useQuery<LpPoolPayload>({
    // Outside the page's prefix, and never refetched by itself: the pool on
    // screen is the one the deposit names, so it changes only with the form.
    queryKey: ['web-trading-lp-pool', request],
    enabled: connected && request !== null,
    queryFn: async () => {
      if (!request) throw new Error('no pool asked for')
      const read = await ask<LpPoolPayload>(rpc, 'trading.lp.pool', { ...request })
      if (!isPoolOf(read, request)) throw new Error(t('webTrading.lpPoolMismatch'))
      return read
    },
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
  })
}

function PoolTerms({ read }: { read: LpPoolPayload }) {
  const { pool, token, quote } = read
  return (
    <div className="flex flex-col gap-1.5" data-testid="trd-lp-pool">
      <dl className="flex flex-col gap-1.5">
        <TermRow label={t('webTrading.lpPool')}>
          {clampSym(token.symbol)}/{clampSym(quote.symbol)} · {clampText(pool.feePct, 10)}
        </TermRow>
        <TermRow label={t('webTrading.lpPoolTvl')}>
          {pool.tvlUsd === null ? t('webTrading.swapUnknown') : formatUsd(pool.tvlUsd)}
        </TermRow>
      </dl>
      {/* Whole, as the signing sheet shows them. */}
      <p className="trd-note">
        {t('webTrading.lpPoolPaired')}
        <span className="trd-mono block break-all">{quote.address}</span>
      </p>
      <p className="trd-note">
        {t('webTrading.lpPoolId')}
        <span className="trd-mono block break-all">{pool.poolId}</span>
      </p>
      {pool.hook ? (
        <Warning>
          {t('webTrading.lpPoolHook')}{' '}
          <span className="trd-mono break-all">{clampText(pool.hook, 42)}</span>
        </Warning>
      ) : null}
    </div>
  )
}

/** A new position: a token, optionally what it is paired with, a deposit and a range. */
export function LpNewForm({
  wallets,
  wallet,
  onSubmitted,
}: {
  wallets: readonly Wallet[]
  /** The page's wallet filter; empty when it shows every wallet. */
  wallet: string | undefined
  onSubmitted: () => void
}) {
  const id = useId()
  const payer = usePayer(wallets, wallet)
  const [chainId, setChainId] = useState<number>(CHAINS[0]?.id ?? 8453)
  const [token, setToken] = useState<Token | null>(null)
  const [quote, setQuote] = useState<Token | null>(null)
  const [fee, setFee] = useState('')
  const [usdText, setUsdText] = useState('')
  const [kind, setKind] = useState<RangeKind>('pct')
  const [width, setWidth] = useState('20')
  const { deposit, problem, pending } = useDeposit(onSubmitted)

  const picked = token && token.chainId === chainId ? token : null
  const paired = quote && quote.chainId === chainId ? quote : null
  const usd = positive(usdText)
  const range = rangeSpec(kind, width)

  const request: PoolRequest | null = picked
    ? {
        chainId,
        target: picked.address,
        ...(paired ? { quote: paired.address } : {}),
        ...(fee ? { feePct: fee } : {}),
      }
    : null
  const settled = useDebounced(JSON.stringify(request))
  const asked = request && settled === JSON.stringify(request) ? request : null
  const pool = useDepositPool(asked)
  const shown = asked ? pool.data : undefined
  const ready = !!shown && usd !== null && range !== null && payer.from !== ''

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !asked || !shown) return
    deposit({
      chainId,
      token: asked.target,
      // The pool on screen: the gateway deposits into that one, with that
      // paired token (and on that tier, when one was chosen), or refuses.
      poolId: shown.pool.poolId,
      quote: shown.quote.address,
      ...(asked.feePct ? { feePct: asked.feePct } : {}),
      usd,
      range,
      wallet: payer.from,
    })
  }

  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-lp-new">
        <CardHeader title={t('webTrading.lpNewTitle')} />
        <p className="trd-note">{t('webTrading.lpNewBody')}</p>
        <WalletField id={`${id}-from`} payer={payer} onChange={() => undefined} />
        <ChainField id={`${id}-chain`} value={chainId} onChange={setChainId} />
        <TokenField
          id={`${id}-token`}
          label={t('webTrading.lpToken')}
          chainId={chainId}
          value={picked}
          exclude={paired?.address}
          testId="trd-lp-token"
          onChange={setToken}
        />
        <TokenField
          id={`${id}-quote`}
          label={t('webTrading.lpQuote')}
          chainId={chainId}
          value={paired}
          exclude={picked?.address}
          testId="trd-lp-quote"
          onChange={setQuote}
        />
        <Field id={`${id}-fee`} label={t('webTrading.lpFee')}>
          <select
            id={`${id}-fee`}
            className="field trd-select"
            value={fee}
            onChange={(e) => setFee(e.target.value)}
          >
            <option value="">{t('webTrading.lpFeeAny')}</option>
            {FEES.map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>
        </Field>
        {!picked ? null : shown ? (
          <PoolTerms read={shown} />
        ) : asked && pool.isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p role="alert" className="text-small text-danger" data-testid="trd-lp-nopool">
              {errorText(pool.error)}
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={pool.isFetching}
              onClick={() => void pool.refetch()}
            >
              {t('webCommon.retry')}
            </Button>
          </div>
        ) : (
          <p className="trd-note">{t('webTrading.lpPoolReading')}</p>
        )}
        <Field id={`${id}-usd`} label={t('webTrading.lpUsd')} hint={t('webTrading.lpUsdHint')}>
          <Text
            id={`${id}-usd`}
            value={usdText}
            onChange={setUsdText}
            bad={usdText.trim() !== '' && usd === null}
            placeholder="100"
          />
        </Field>
        <Field id={`${id}-range`} label={t('webTrading.lpRange')}>
          <select
            id={`${id}-range`}
            className="field trd-select"
            value={kind}
            onChange={(e) => setKind(e.target.value as RangeKind)}
          >
            {RANGES.map((r) => (
              <option key={r.value} value={r.value}>
                {t(r.key)}
              </option>
            ))}
          </select>
        </Field>
        {kind === 'full' ? null : (
          <Field id={`${id}-width`} label={t('webTrading.lpRangeWidth')}>
            <Text id={`${id}-width`} value={width} onChange={setWidth} bad={range === null} />
          </Field>
        )}
        <DepositFooter problem={problem} pending={pending} ready={ready} usd={usdText.trim()} />
      </form>
    </Card>
  )
}
