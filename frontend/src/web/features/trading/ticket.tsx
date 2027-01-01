import { TriangleAlert } from 'lucide-react'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import {
  activeFirst,
  chainName,
  compareAmounts,
  formatAmount,
  gasReserveEth,
  isPositiveAmount,
  maxSpendable,
  parseAmount,
  sameAddress,
  walletLabel,
} from '@/views/trading/logic'
import type { Holding, Wallet } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { usePortfolio } from './data'
import { Amount } from './parts'
import { clampSym, clampText } from './safety'

// What the tickets of a paired browser (swap, send, bridge) share: the
// wallet that pays, the holding it pays with, and the amount.

export const TICKET_DEBOUNCE_MS = 220

export const holdingKey = (h: Pick<Holding, 'chainId' | 'token'>): string =>
  `${h.chainId}:${h.token.address.toLowerCase()}`

export function useDebounced(value: string, delay = TICKET_DEBOUNCE_MS): string {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const id = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(id)
  }, [value, delay])
  return debounced
}

/** One term of a price: its name and its figure. */
export function TermRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="trd-note">{label}</dt>
      <dd className="trd-num text-right">{children}</dd>
    </div>
  )
}

export function Warning({ children }: { children: ReactNode }) {
  return (
    <p className="trd-note flex items-start gap-1.5" data-warning>
      <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  )
}

/**
 * The wallet a ticket pays from, and what it holds. The page's wallet filter
 * decides when it names one; otherwise the ticket has its own picker, on the
 * primary wallet first.
 */
export function usePayer(wallets: readonly Wallet[], wallet: string | undefined) {
  const ordered = useMemo(() => activeFirst(wallets), [wallets])
  const [picked, setPicked] = useState('')
  const from = wallet || picked || ordered[0]?.address || ''
  const portfolio = usePortfolio(from || undefined, from !== '')
  const holdings = useMemo(
    () =>
      (portfolio.data?.holdings ?? []).filter(
        (h) => sameAddress(h.wallet, from) && isPositiveAmount(parseAmount(h.amount)),
      ),
    [portfolio.data, from],
  )
  return {
    from,
    holdings,
    reading: portfolio.isPending,
    /** Wallets to offer in the ticket's own picker; empty when the page already names one. */
    choices: !wallet && ordered.length > 1 ? ordered : [],
    pick: setPicked,
  }
}

export type Payer = ReturnType<typeof usePayer>

export function WalletField({
  id,
  payer,
  onChange,
}: {
  id: string
  payer: Payer
  onChange: () => void
}) {
  if (payer.choices.length === 0) return null
  return (
    <label className="flex flex-col gap-1" htmlFor={id}>
      <span className="trd-note">{t('webTrading.swapFrom')}</span>
      <select
        id={id}
        className="field trd-select"
        value={payer.from}
        onChange={(e) => {
          payer.pick(e.target.value)
          onChange()
        }}
      >
        {payer.choices.map((w) => (
          <option key={w.address} value={w.address}>
            {clampText(walletLabel(w), 32)}
          </option>
        ))}
      </select>
    </label>
  )
}

export function HoldingField({
  id,
  label,
  payer,
  holdings = payer.holdings,
  value,
  onChange,
}: {
  id: string
  label: string
  payer: Payer
  /** A ticket that takes only some holdings (a bridge) passes those. */
  holdings?: readonly Holding[]
  value: Holding | null
  onChange: (key: string) => void
}) {
  return (
    <label className="flex flex-col gap-1" htmlFor={id}>
      <span className="trd-note">{label}</span>
      <select
        id={id}
        className="field trd-select"
        value={value ? holdingKey(value) : ''}
        onChange={(e) => onChange(e.target.value)}
      >
        <option value="">
          {payer.reading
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
  )
}

/** A typed amount of a holding: parsed, and whether the wallet holds that much. */
export function readAmount(text: string, holding: Holding | null) {
  const amount = parseAmount(text)
  const over =
    !!holding &&
    amount !== null &&
    compareAmounts(amount, holding.amount, holding.token.decimals) > 0
  return { amount, over, ok: isPositiveAmount(amount) && !over }
}

/** The most of a holding a ticket may spend: all of it, less gas when it is the gas coin. */
export function spendable(holding: Holding): string {
  const reserve = holding.token.native ? gasReserveEth(holding.chainId) : null
  return maxSpendable(holding.amount, holding.token.decimals, reserve)
}

export function AmountField({
  id,
  holding,
  value,
  onChange,
}: {
  id: string
  holding: Holding
  value: string
  onChange: (text: string) => void
}) {
  const { over } = readAmount(value, holding)
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-baseline justify-between gap-2">
        <label className="trd-note" htmlFor={id}>
          {t('webTrading.swapAmount')}
        </label>
        <span className="trd-note">
          {t('webTrading.swapBalance')}{' '}
          <Amount text={`${formatAmount(holding.amount)} ${clampSym(holding.token.symbol)}`} />
        </span>
      </div>
      <div className="flex gap-2">
        <Input
          id={id}
          inputMode="decimal"
          autoComplete="off"
          placeholder="0"
          value={value}
          aria-invalid={over || undefined}
          onChange={(e) => onChange(e.target.value)}
        />
        <Button type="button" variant="outline" onClick={() => onChange(spendable(holding))}>
          {t('webTrading.swapMax')}
        </Button>
      </div>
      {over ? (
        <p role="alert" className="text-small text-danger">
          {t('webTrading.swapOverBalance')}
        </p>
      ) : null}
    </div>
  )
}
