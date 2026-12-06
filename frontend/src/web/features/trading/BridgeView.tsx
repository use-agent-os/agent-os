import { useQuery } from '@tanstack/react-query'
import { useId, useState, type FormEvent } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import {
  PRICE_MOVED,
  QUOTE_REFRESH_MS,
  chainName,
  errorCode,
  errorText,
  formatAmount,
  formatUsd,
} from '@/views/trading/logic'
import type { BridgeQuote, Holding, Order, Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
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

// A bridge typed on a paired browser: the gas coin or the USD stable, from
// one of the two networks to the other, into the same wallet. The engine
// alone decides which tokens cross (it refuses any other route); the list
// here only keeps the picker short.

/** The two networks a bridge joins (docs/bridge.md). */
const BRIDGE_CHAINS = [8453, 4663] as const
/** The USD stable's symbol per network. Only a holding the engine verified counts. */
export const USD_STABLE: Readonly<Record<number, string>> = { 8453: 'USDC', 4663: 'USDG' }

export function bridgeable(h: Holding): boolean {
  if (!BRIDGE_CHAINS.some((id) => id === h.chainId)) return false
  return h.token.native || (h.token.verified && h.token.symbol === USD_STABLE[h.chainId])
}

export function otherChain(chainId: number): number {
  return chainId === 8453 ? 4663 : 8453
}

/** "~2s", "~3 min"; null when the bridge gave no estimate. */
function eta(seconds: number | null | undefined): string | null {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return null
  return seconds < 90 ? `~${Math.max(1, Math.round(seconds))}s` : `~${Math.round(seconds / 60)} min`
}

interface BridgeRequest {
  chainId: number
  toChainId: number
  token: string
  amount: string
  wallet: string
}

function useBridgeQuote(request: BridgeRequest | null) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  return useQuery<BridgeQuote>({
    queryKey: ['web-trading-bridge-quote', request],
    enabled: connected && request !== null,
    queryFn: async () =>
      (
        await ask<{ quote: BridgeQuote }>(rpc, 'trading.bridge.quote', {
          ...request,
          initiator: 'manual',
        })
      ).quote,
    refetchInterval: QUOTE_REFRESH_MS,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: QUOTE_REFRESH_MS,
    gcTime: 0,
  })
}

function BridgeTerms({ quote }: { quote: BridgeQuote }) {
  const time = eta(quote.timeEstimateSeconds)
  return (
    <dl className="flex flex-col gap-1.5" data-testid="trd-bridge-quote">
      <TermRow label={t('webTrading.bridgeArrives')}>
        {formatAmount(quote.expectedOut)} {clampSym(quote.tokenOut.symbol)}
      </TermRow>
      <TermRow label={t('webTrading.swapAtLeast')}>
        {formatAmount(quote.minOut)} {clampSym(quote.tokenOut.symbol)}
      </TermRow>
      <TermRow label={t('webTrading.bridgeFees')}>
        {quote.feesUsd === null ? t('webTrading.swapUnknown') : formatUsd(quote.feesUsd)}
      </TermRow>
      {time ? <TermRow label={t('webTrading.bridgeTime')}>{time}</TermRow> : null}
      {quote.provider ? (
        <TermRow label={t('webTrading.swapRoute')}>{clampText(quote.provider, 24)}</TermRow>
      ) : null}
    </dl>
  )
}

export function BridgeView({
  wallets,
  wallet,
  onSubmitted,
}: {
  wallets: readonly Wallet[]
  wallet: string | undefined
  onSubmitted: () => void
}) {
  const payer = usePayer(wallets, wallet)
  const holdings = payer.holdings.filter(bridgeable)
  const [tokenKey, setTokenKey] = useState('')
  const token = holdings.find((h) => holdingKey(h) === tokenKey) ?? null
  const [amountText, setAmountText] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const write = useTradingWrite()
  const id = useId()

  const { amount, ok } = readAmount(amountText, token)
  const request: BridgeRequest | null =
    token && ok && amount
      ? {
          chainId: token.chainId,
          toChainId: otherChain(token.chainId),
          token: token.token.address,
          amount,
          wallet: payer.from,
        }
      : null
  const settled = useDebounced(JSON.stringify(request))
  const asked = request && settled === JSON.stringify(request) ? request : null
  const quote = useBridgeQuote(asked)
  const blocked = quote.data?.guard.decision === 'blocked_daily_cap'
  const ready = !!asked && !!quote.data && !quote.isFetching && !blocked && !write.isPending

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !asked || !quote.data) return
    setProblem(null)
    // The figures on screen go with the request: the sheet names them, and
    // the gateway refuses the bridge if it can no longer keep to them.
    const { minOutRaw, expectedOutRaw } = quote.data
    write.mutate(
      {
        method: 'trading.bridge.create',
        params: {
          ...asked,
          ...(minOutRaw ? { minOutRaw } : {}),
          ...(expectedOutRaw ? { expectedOutRaw } : {}),
          initiator: 'manual',
        },
        done: t('webTrading.bridgeSent'),
        quiet: true,
      },
      {
        onSuccess: (result) => {
          setAmountText('')
          if ((result as { order?: Order } | null)?.order) onSubmitted()
        },
        onError: (err) => {
          if (isSignCancelled(err)) return
          if (errorCode(err) === PRICE_MOVED) {
            setProblem(t('webTrading.bridgePriceMoved'))
            void quote.refetch()
          } else setProblem(errorText(err))
        },
      },
    )
  }

  return (
    <Card asChild padding="md" className="mx-auto w-full max-w-xl">
      <form onSubmit={submit} className="flex flex-col gap-4" data-testid="trd-bridge">
        <CardHeader title={t('webTrading.bridgeTitle')} />
        <WalletField id={`${id}-from`} payer={payer} onChange={() => setTokenKey('')} />
        <HoldingField
          id={`${id}-token`}
          label={t('webTrading.bridgeToken')}
          payer={payer}
          holdings={holdings}
          value={token}
          onChange={(key) => {
            setTokenKey(key)
            setAmountText('')
            setProblem(null)
          }}
        />
        {token ? (
          <>
            <p className="trd-note" data-testid="trd-bridge-route">
              {t('webTrading.bridgeRoute', {
                from: chainName(token.chainId),
                to: chainName(otherChain(token.chainId)),
              })}
            </p>
            <AmountField
              id={`${id}-amount`}
              holding={token}
              value={amountText}
              onChange={(text) => {
                setAmountText(text)
                setProblem(null)
              }}
            />
          </>
        ) : (
          <p className="trd-note">{t('webTrading.bridgeWhat')}</p>
        )}

        {asked ? (
          quote.isError ? (
            <p role="alert" className="text-small text-danger" data-testid="trd-bridge-noquote">
              {errorText(quote.error)}
            </p>
          ) : !quote.data ? (
            <p className="trd-note">{t('webTrading.swapPricing')}</p>
          ) : (
            <>
              <BridgeTerms quote={quote.data} />
              {quote.data.refundGuaranteed === false ? (
                <Warning>{t('webTrading.bridgeNoRefund')}</Warning>
              ) : null}
              {blocked ? <Warning>{t('webTrading.swapOverCap')}</Warning> : null}
              <p className="trd-note">{t('webTrading.bridgePriceNote')}</p>
            </>
          )
        ) : null}

        {problem ? (
          <p role="alert" className="text-small text-danger" data-testid="trd-bridge-problem">
            {problem}
          </p>
        ) : null}
        <Button type="submit" variant="primary" disabled={!ready}>
          {write.isPending
            ? t('webTrading.swapSending')
            : token && amount && ok
              ? t('webTrading.bridgeSubmit', {
                  amount: formatAmount(amount),
                  symbol: clampSym(token.token.symbol),
                  to: chainName(otherChain(token.chainId)),
                })
              : t('webTrading.bridgeSubmitIdle')}
        </Button>
        <p className="trd-note">{t('webTrading.bridgeSignNote')}</p>
      </form>
    </Card>
  )
}
