import { useId, useState, type FormEvent } from 'react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import { lpActions, positionTag, type LpAction } from '@/views/trading/liquidity-logic'
import { errorText } from '@/views/trading/logic'
import { CHAINS, type LpPosition, type Token, type Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Card, CardHeader } from '@/web/components/ui/card'
import { ChainField, Field, Text } from './AutomateView'
import { positive } from './AutomationControls'
import { clampSym } from './safety'
import { WalletField, usePayer } from './ticket'
import { TokenField } from './TokenField'
import { isSignCancelled, useTradingWrite, type TradingWriteMethod } from './writes'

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

/** The fee tiers a pool is asked for by; none leaves the pool to the engine. */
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
  const ready = !!picked && usd !== null && range !== null && payer.from !== ''

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || !picked) return
    deposit({
      chainId,
      token: picked.address,
      ...(paired ? { quote: paired.address } : {}),
      ...(fee ? { feePct: fee } : {}),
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
            className="trd-select"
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
            className="trd-select"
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
