import { useQuery } from '@tanstack/react-query'
import { useId, useState, type FormEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import {
  PRICE_MOVED,
  QUOTE_REFRESH_MS,
  errorCode,
  errorText,
  formatAmount,
  formatPct,
  formatUsd,
  impactTone,
  parseAmount,
  sameAddress,
  shortAddress,
} from '@/views/trading/logic'
import type { Order, Quote, SearchToken, Token, Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { Input } from '@/web/components/ui/input'
import { clampSym, clampText } from './safety'
import {
  AmountField,
  HoldingField,
  TermRow,
  WalletField,
  Warning,
  holdingKey,
  readAmount,
  useDebounced,
  usePayer,
} from './ticket'
import { ask, isSignCancelled, useTradingWrite } from './writes'

// A swap typed on a paired browser. The form reads a live price from the
// engine and sends back the figures the person saw (`expectedOutRaw`,
// `minOutRaw`), so the engine refuses to fill at a worse one. The request is
// signed with the passkey: the sheet shows it from the request itself, by
// address and smallest unit, after this form showed it by symbol.

/** Characters of a search before the engine is asked. */
const SEARCH_MIN = 2
const SEARCH_MAX = 8
/** The engine's own bounds on a typed slippage (percent). */
const SLIPPAGE_MAX = 50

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
  const debounced = useDebounced(query.trim())
  const result = useQuery<{ tokens?: SearchToken[] }>({
    queryKey: ['web-trading-tokens', chainId, debounced.toLowerCase()],
    enabled: connected && chainId !== null && debounced.length >= SEARCH_MIN,
    queryFn: () => ask(rpc, 'trading.tokens.search', { chainId, query: debounced }),
    staleTime: 30_000,
    retry: false,
  })
  return { ...result, debounced }
}

function QuoteTerms({ quote }: { quote: Quote }) {
  const tone = impactTone(quote.priceImpactPct)
  return (
    <dl className="flex flex-col gap-1.5" data-testid="trd-swap-quote">
      <TermRow label={t('webTrading.swapReceive')}>
        {formatAmount(quote.amountOut)} {clampSym(quote.tokenOut.symbol)}
      </TermRow>
      <TermRow label={t('webTrading.swapAtLeast')}>
        {formatAmount(quote.minOut)} {clampSym(quote.tokenOut.symbol)}
      </TermRow>
      {quote.rate ? (
        <TermRow label={t('webTrading.swapRate')}>
          1 {clampSym(quote.tokenIn.symbol)} = {formatAmount(quote.rate)}{' '}
          {clampSym(quote.tokenOut.symbol)}
        </TermRow>
      ) : null}
      <TermRow label={t('webTrading.swapSlippage')}>
        {formatPct(quote.slippagePct, { signed: false })}
      </TermRow>
      <TermRow label={t('webTrading.swapImpact')}>
        <span data-tone={tone === 'ok' ? undefined : 'down'}>
          {quote.priceImpactPct === null
            ? t('webTrading.swapUnknown')
            : formatPct(quote.priceImpactPct, { signed: false })}
        </span>
      </TermRow>
      <TermRow label={t('webTrading.swapGas')}>
        {quote.gasUsd === null ? t('webTrading.swapUnknown') : formatUsd(quote.gasUsd)}
      </TermRow>
      {quote.swapFee?.amount ? (
        <TermRow label={t('webTrading.swapFee')}>
          {formatAmount(quote.swapFee.amount)} {clampSym(quote.swapFee.symbol)}
        </TermRow>
      ) : null}
      {quote.provider ? (
        <TermRow label={t('webTrading.swapRoute')}>{clampText(quote.provider, 24)}</TermRow>
      ) : null}
    </dl>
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
  const payer = usePayer(wallets, wallet)
  const { from, holdings } = payer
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
  const { amount, ok: amountOk } = readAmount(amountText, sell)
  const slippage = parseSlippage(slippageText)
  const sameToken = !!sell && !!buyHere && sameAddress(sell.token.address, buyHere.address)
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
  const settled = useDebounced(JSON.stringify(request))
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

  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-swap">
        <CardHeader title={t('webTrading.swapTitle')} />
        <WalletField id={`${id}-from`} payer={payer} onChange={() => setSellKey('')} />
        <HoldingField
          id={`${id}-sell`}
          label={t('webTrading.swapSell')}
          payer={payer}
          value={sell}
          onChange={(key) => {
            setSellKey(key)
            setAmountText('')
            setProblem(null)
          }}
        />
        {sell ? (
          <AmountField
            id={`${id}-amount`}
            holding={sell}
            value={amountText}
            onChange={(text) => {
              setAmountText(text)
              setProblem(null)
            }}
          />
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
