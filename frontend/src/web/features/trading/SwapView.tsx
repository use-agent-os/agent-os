import { useQuery } from '@tanstack/react-query'
import { TriangleAlert } from 'lucide-react'
import { useEffect, useId, useMemo, useState, type FormEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import {
  PRICE_MOVED,
  QUOTE_REFRESH_MS,
  activeFirst,
  chainName,
  compareAmounts,
  errorCode,
  errorText,
  formatAmount,
  formatPct,
  formatUsd,
  gasReserveEth,
  impactTone,
  isPositiveAmount,
  maxSpendable,
  parseAmount,
  sameAddress,
  shortAddress,
  walletLabel,
} from '@/views/trading/logic'
import type { Holding, Order, Quote, SearchToken, Token, Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { Input } from '@/web/components/ui/input'
import { usePortfolio } from './data'
import { Amount } from './parts'
import { clampSym, clampText } from './safety'
import { ask, isSignCancelled, useTradingWrite } from './writes'

// A swap typed on a paired browser. The form reads a live price from the
// engine and sends back the figures the person saw (`expectedOutRaw`,
// `minOutRaw`), so the engine refuses to fill at a worse one. The request is
// signed with the passkey: the sheet shows it from the request itself, by
// address and smallest unit, after this form showed it by symbol.

/** Characters of a search before the engine is asked. */
const SEARCH_MIN = 2
const SEARCH_DEBOUNCE_MS = 220
const SEARCH_MAX = 8
/** The engine's own bounds on a typed slippage (percent). */
const SLIPPAGE_MAX = 50

const holdingKey = (h: Pick<Holding, 'chainId' | 'token'>): string =>
  `${h.chainId}:${h.token.address.toLowerCase()}`

function useDebounced(value: string, delay: number): string {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(id)
  }, [value, delay])
  return debounced
}

/** A typed slippage: null for "let the engine choose", NaN for one it would refuse. */
export function parseSlippage(text: string): number | null {
  const parsed = parseAmount(text)
  if (text.trim() === '') return null
  if (parsed === null) return Number.NaN
  const n = Number(parsed)
  return n > 0 && n <= SLIPPAGE_MAX ? n : Number.NaN
}

interface SwapRequest {
  chainId: number
  wallet: string
  tokenIn: string
  tokenOut: string
  amountIn: string
  slippagePct?: number
}

function useSwapQuote(request: SwapRequest | null) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  return useQuery<Quote>({
    // Outside the page's prefix: a trading event does not make a price stale,
    // its own clock does.
    queryKey: ['web-trading-quote', request],
    enabled: connected && request !== null,
    queryFn: () => ask<Quote>(rpc, 'trading.quote', { ...request, initiator: 'manual' }),
    refetchInterval: QUOTE_REFRESH_MS,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: QUOTE_REFRESH_MS,
    gcTime: 0,
  })
}

function useTokenSearch(chainId: number | null, query: string) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  const debounced = useDebounced(query.trim(), SEARCH_DEBOUNCE_MS)
  const result = useQuery<{ tokens?: SearchToken[] }>({
    queryKey: ['web-trading-tokens', chainId, debounced.toLowerCase()],
    enabled: connected && chainId !== null && debounced.length >= SEARCH_MIN,
    queryFn: () => ask(rpc, 'trading.tokens.search', { chainId, query: debounced }),
    staleTime: 30_000,
    retry: false,
  })
  return { ...result, debounced }
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="trd-note">{label}</dt>
      <dd className="trd-num text-right">{children}</dd>
    </div>
  )
}

function QuoteTerms({ quote }: { quote: Quote }) {
  const tone = impactTone(quote.priceImpactPct)
  return (
    <dl className="flex flex-col gap-1.5" data-testid="trd-swap-quote">
      <Row label={t('webTrading.swapReceive')}>
        {formatAmount(quote.amountOut)} {clampSym(quote.tokenOut.symbol)}
      </Row>
      <Row label={t('webTrading.swapAtLeast')}>
        {formatAmount(quote.minOut)} {clampSym(quote.tokenOut.symbol)}
      </Row>
      {quote.rate ? (
        <Row label={t('webTrading.swapRate')}>
          1 {clampSym(quote.tokenIn.symbol)} = {formatAmount(quote.rate)}{' '}
          {clampSym(quote.tokenOut.symbol)}
        </Row>
      ) : null}
      <Row label={t('webTrading.swapSlippage')}>
        {formatPct(quote.slippagePct, { signed: false })}
      </Row>
      <Row label={t('webTrading.swapImpact')}>
        <span data-tone={tone === 'ok' ? undefined : 'down'}>
          {quote.priceImpactPct === null
            ? t('webTrading.swapUnknown')
            : formatPct(quote.priceImpactPct, { signed: false })}
        </span>
      </Row>
      <Row label={t('webTrading.swapGas')}>
        {quote.gasUsd === null ? t('webTrading.swapUnknown') : formatUsd(quote.gasUsd)}
      </Row>
      {quote.swapFee?.amount ? (
        <Row label={t('webTrading.swapFee')}>
          {formatAmount(quote.swapFee.amount)} {clampSym(quote.swapFee.symbol)}
        </Row>
      ) : null}
      {quote.provider ? (
        <Row label={t('webTrading.swapRoute')}>{clampText(quote.provider, 24)}</Row>
      ) : null}
    </dl>
  )
}

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <p className="trd-note flex items-start gap-1.5" data-warning>
      <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  )
}

export function SwapView({
  wallets,
  wallet,
  onSubmitted,
}: {
  wallets: readonly Wallet[]
  /** The page's wallet filter; empty when it shows every wallet. */
  wallet: string | undefined
  /** The engine took the swap: the page moves to its orders. */
  onSubmitted: () => void
}) {
  const ordered = useMemo(() => activeFirst(wallets), [wallets])
  const [picked, setPicked] = useState<string>('')
  const from = wallet || picked || ordered[0]?.address || ''
  const portfolio = usePortfolio(from || undefined, from !== '')
  const holdings = useMemo(
    () =>
      (portfolio.data?.holdings ?? []).filter(
        (h) => sameAddress(h.wallet, from) && isPositiveAmount(parseAmount(h.amount)),
      ),
    [portfolio.data, from],
  )
  const [sellKey, setSellKey] = useState('')
  const sell = holdings.find((h) => holdingKey(h) === sellKey) ?? null
  const [buy, setBuy] = useState<Token | null>(null)
  const [search, setSearch] = useState('')
  const [amountText, setAmountText] = useState('')
  const [slippageText, setSlippageText] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const write = useTradingWrite()
  const id = useId()

  const chainId = sell?.chainId ?? null
  // A token to buy belongs to the chain of what is sold.
  const buyHere = buy && chainId !== null && buy.chainId === chainId ? buy : null
  const amount = parseAmount(amountText)
  const slippage = parseSlippage(slippageText)
  const sameToken = !!sell && !!buyHere && sameAddress(sell.token.address, buyHere.address)
  const overBalance =
    !!sell && amount !== null && compareAmounts(amount, sell.amount, sell.token.decimals) > 0
  const amountOk = isPositiveAmount(amount) && !overBalance
  const slippageOk = slippage === null || !Number.isNaN(slippage)

  const request: SwapRequest | null =
    sell && buyHere && !sameToken && amountOk && amount && slippageOk
      ? {
          chainId: sell.chainId,
          wallet: from,
          tokenIn: sell.token.address,
          tokenOut: buyHere.address,
          amountIn: amount,
          ...(slippage === null ? {} : { slippagePct: slippage }),
        }
      : null
  // The search and the quote are debounced by one clock: a price is not
  // asked for each keystroke of the amount.
  const settled = useDebounced(JSON.stringify(request), SEARCH_DEBOUNCE_MS)
  const asked = request && settled === JSON.stringify(request) ? request : null
  const quote = useSwapQuote(asked)
  const found = useTokenSearch(buyHere ? null : chainId, search)
  const hits = (found.data?.tokens ?? [])
    .filter((token) => !sell || !sameAddress(token.address, sell.token.address))
    .slice(0, SEARCH_MAX)

  const blocked = quote.data?.guard.decision === 'blocked_daily_cap'
  const ready = !!asked && !!quote.data && !quote.isFetching && !blocked && !write.isPending

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const priced = quote.data
    if (!ready || !asked || !priced) return
    setProblem(null)
    write.mutate(
      {
        method: 'trading.swap',
        params: {
          chainId: asked.chainId,
          wallets: [asked.wallet],
          tokenIn: asked.tokenIn,
          tokenOut: asked.tokenOut,
          amountIn: asked.amountIn,
          ...(asked.slippagePct === undefined ? {} : { slippagePct: asked.slippagePct }),
          // What was on screen when the person agreed: the engine quotes
          // again and refuses a worse price instead of filling at it.
          ...(priced.amountOutRaw ? { expectedOutRaw: priced.amountOutRaw } : {}),
          ...(priced.minOutRaw ? { minOutRaw: priced.minOutRaw } : {}),
          quoteId: priced.quoteId,
          initiator: 'manual',
        },
        done: t('webTrading.swapSent'),
        quiet: true,
      },
      {
        onSuccess: (result) => {
          const orders = (result as { orders?: Order[] } | null)?.orders ?? []
          setAmountText('')
          if (orders.length > 0) onSubmitted()
        },
        onError: (err) => {
          if (isSignCancelled(err)) return
          if (errorCode(err) === PRICE_MOVED) {
            setProblem(t('webTrading.swapPriceMoved'))
            void quote.refetch()
          } else setProblem(errorText(err))
        },
      },
    )
  }

  const setMax = () => {
    if (!sell) return
    const reserve = sell.token.native ? gasReserveEth(sell.chainId) : null
    setAmountText(maxSpendable(sell.amount, sell.token.decimals, reserve))
  }

  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-swap">
        <CardHeader title={t('webTrading.swapTitle')} />
        {!wallet && ordered.length > 1 ? (
          <label className="flex flex-col gap-1" htmlFor={`${id}-from`}>
            <span className="trd-note">{t('webTrading.swapFrom')}</span>
            <select
              id={`${id}-from`}
              className="trd-select"
              value={from}
              onChange={(e) => {
                setPicked(e.target.value)
                setSellKey('')
              }}
            >
              {ordered.map((w) => (
                <option key={w.address} value={w.address}>
                  {clampText(walletLabel(w), 32)}
                </option>
              ))}
            </select>
          </label>
        ) : null}

        <label className="flex flex-col gap-1" htmlFor={`${id}-sell`}>
          <span className="trd-note">{t('webTrading.swapSell')}</span>
          <select
            id={`${id}-sell`}
            className="trd-select"
            value={sell ? sellKey : ''}
            onChange={(e) => {
              setSellKey(e.target.value)
              setAmountText('')
              setProblem(null)
            }}
          >
            <option value="">
              {portfolio.isPending
                ? t('webTrading.swapReading')
                : holdings.length === 0
                  ? t('webTrading.swapNothingHeld')
                  : t('webTrading.swapPickSell')}
            </option>
            {holdings.map((h) => (
              <option key={holdingKey(h)} value={holdingKey(h)}>
                {clampSym(h.token.symbol)} · {chainName(h.chainId)}
              </option>
            ))}
          </select>
        </label>

        {sell ? (
          <div className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-2">
              <label className="trd-note" htmlFor={`${id}-amount`}>
                {t('webTrading.swapAmount')}
              </label>
              <span className="trd-note">
                {t('webTrading.swapBalance')}{' '}
                <Amount text={`${formatAmount(sell.amount)} ${clampSym(sell.token.symbol)}`} />
              </span>
            </div>
            <div className="flex gap-2">
              <Input
                id={`${id}-amount`}
                inputMode="decimal"
                autoComplete="off"
                placeholder="0"
                value={amountText}
                aria-invalid={overBalance || undefined}
                onChange={(e) => {
                  setAmountText(e.target.value)
                  setProblem(null)
                }}
              />
              <Button type="button" variant="outline" onClick={setMax}>
                {t('webTrading.swapMax')}
              </Button>
            </div>
            {overBalance ? (
              <p role="alert" className="text-small text-danger">
                {t('webTrading.swapOverBalance')}
              </p>
            ) : null}
          </div>
        ) : null}

        {sell ? (
          <div className="flex flex-col gap-1">
            <label className="trd-note" htmlFor={`${id}-buy`}>
              {t('webTrading.swapBuy')}
            </label>
            {buyHere ? (
              <div className="flex items-center justify-between gap-2" data-testid="trd-swap-buy">
                <span className="min-w-0">
                  <span className="font-medium">{clampSym(buyHere.symbol)}</span>{' '}
                  <span className="trd-note">{clampText(buyHere.name, 32)}</span>
                  {/* Whole: the ends of an address are what a look-alike copies. */}
                  <span className="trd-mono trd-note block break-all">{buyHere.address}</span>
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setBuy(null)
                    setProblem(null)
                  }}
                >
                  {t('webTrading.swapChange')}
                </Button>
              </div>
            ) : (
              <>
                <Input
                  id={`${id}-buy`}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={t('webTrading.swapSearch')}
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
                {found.debounced.length >= SEARCH_MIN ? (
                  found.isPending ? (
                    <p className="trd-note">{t('webTrading.swapSearching')}</p>
                  ) : found.isError ? (
                    <p role="alert" className="text-small text-danger">
                      {errorText(found.error)}
                    </p>
                  ) : hits.length === 0 ? (
                    <p className="trd-note">{t('webTrading.swapNoToken')}</p>
                  ) : (
                    <ul className="flex flex-col gap-1" aria-label={t('webTrading.swapResults')}>
                      {hits.map((token) => (
                        <li key={token.address}>
                          <Button
                            type="button"
                            variant="ghost"
                            className="h-auto w-full justify-between gap-3 py-1.5 text-left"
                            onClick={() => {
                              setBuy(token)
                              setSearch('')
                            }}
                          >
                            <span className="min-w-0">
                              <span className="font-medium">{clampSym(token.symbol)}</span>{' '}
                              <span className="trd-note">{clampText(token.name, 24)}</span>
                              {token.verified ? null : (
                                <span className="trd-note">
                                  {' '}
                                  · {t('webTrading.swapUnverified')}
                                </span>
                              )}
                            </span>
                            <span className="trd-mono trd-note">{shortAddress(token.address)}</span>
                          </Button>
                        </li>
                      ))}
                    </ul>
                  )
                ) : null}
              </>
            )}
          </div>
        ) : null}

        {sell && buyHere ? (
          <div className="flex flex-col gap-1">
            <label className="trd-note" htmlFor={`${id}-slip`}>
              {t('webTrading.swapSlippageField')}
            </label>
            <Input
              id={`${id}-slip`}
              inputMode="decimal"
              autoComplete="off"
              placeholder={t('webTrading.swapSlippageAuto')}
              value={slippageText}
              aria-invalid={!slippageOk || undefined}
              onChange={(e) => setSlippageText(e.target.value)}
            />
            {slippageOk ? null : (
              <p role="alert" className="text-small text-danger">
                {t('webTrading.swapSlippageBad', { max: SLIPPAGE_MAX })}
              </p>
            )}
          </div>
        ) : null}

        {sameToken ? <Warning>{t('webTrading.swapSameToken')}</Warning> : null}
        {buyHere && !buyHere.verified ? (
          <Warning>{t('webTrading.swapUnverifiedBody')}</Warning>
        ) : null}

        {asked ? (
          quote.isError ? (
            <p role="alert" className="text-small text-danger" data-testid="trd-swap-noquote">
              {errorText(quote.error)}
            </p>
          ) : !quote.data ? (
            <p className="trd-note">{t('webTrading.swapPricing')}</p>
          ) : (
            <>
              <QuoteTerms quote={quote.data} />
              {impactTone(quote.data.priceImpactPct) === 'danger' ? (
                <Warning>{t('webTrading.swapImpactHigh')}</Warning>
              ) : null}
              {(quote.data.warnings ?? []).slice(0, 4).map((warning, i) => (
                <Warning key={i}>{clampText(warning, 160)}</Warning>
              ))}
              {blocked ? <Warning>{t('webTrading.swapOverCap')}</Warning> : null}
              {quote.data.guard.decision === 'needs_approval' ? (
                <p className="trd-note">{t('webTrading.swapNeedsApproval')}</p>
              ) : null}
            </>
          )
        ) : null}

        {problem ? (
          <p role="alert" className="text-small text-danger" data-testid="trd-swap-problem">
            {problem}
          </p>
        ) : null}

        <Button type="submit" variant="primary" disabled={!ready}>
          {write.isPending
            ? t('webTrading.swapSending')
            : sell && buyHere && amount && amountOk
              ? t('webTrading.swapSubmit', {
                  amount: formatAmount(amount),
                  sell: clampSym(sell.token.symbol),
                  buy: clampSym(buyHere.symbol),
                })
              : t('webTrading.swapSubmitIdle')}
        </Button>
        <p className="trd-note">{t('webTrading.swapSignNote')}</p>
      </form>
    </Card>
  )
}
