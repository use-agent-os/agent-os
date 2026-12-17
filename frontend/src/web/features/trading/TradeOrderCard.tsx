import { ArrowLeftRight, ArrowRight, ArrowUpRight, Hourglass } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useNow } from '@/lib/useNow'
import { cn } from '@/lib/utils'
import { tradeDecisionId } from '@/lib/waiting-trades'
import {
  approvalSecondsLeft,
  formatAmount,
  formatClock,
  formatPct,
  impactTone,
  shortAddress,
} from '@/views/trading/logic'
import type { Order } from '@/views/trading/types'
import { sessionKeyToPath } from '@/web/shell/session-url'
import '@/web/styles/page-trading.css'
import { Decision } from './Decision'
import { Amount, ChainChip, EngineNote, kindLabel, Money } from './parts'
import { clampSym, clampText } from './safety'
import { useCanWrite } from './writes'

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
      <dt className="text-text-muted">{label}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]">{children}</dd>
    </div>
  )
}

const IMPACT_CLASS = { ok: undefined, warn: 'text-warn', danger: 'text-danger' } as const

/**
 * One trade order waiting for the owner, outside the Trading page: above the
 * composer of the chat that placed it, and in the Inbox. A paired browser
 * approves or rejects it here, exactly as in Trading › Orders (the approval
 * is signed, after the sheet has shown the terms read back from the
 * gateway); any other connection is told where to decide.
 */
export function TradeOrderCard({
  order,
  showSession = false,
  className,
}: {
  order: Order
  /** Link to the chat that placed it (the Inbox). */
  showSession?: boolean
  className?: string
}) {
  const canWrite = useCanWrite()
  const now = useNow(1000, order.expiresAt !== null, order.expiresAt ?? undefined)
  const left = approvalSecondsLeft(order, now)
  const expired = left === 0
  const legs = order.batchId ? (order.approval?.legCount ?? 0) : 0
  const batch = legs > 1
  const transfer = order.kind === 'send' || order.kind === 'revoke'
  // A multisend's card stands for every leg: its figures are the batch's.
  const amountIn = batch ? (order.approval?.total ?? null) : order.amountIn
  const value = batch ? (order.approval?.totalUsd ?? null) : order.valueUsd
  const kind = kindLabel(order.kind)
  return (
    <li
      data-trade-id={tradeDecisionId(order)}
      data-testid="trade-order-card"
      aria-label={kind}
      className={cn(
        'flex min-w-0 flex-col gap-2.5 rounded-card border border-border bg-surface-1 p-3 shadow-card',
        className,
      )}
    >
      <div className="flex min-w-0 items-start gap-2.5">
        <span
          aria-hidden
          className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full border border-border bg-surface-2 text-text-muted [&_svg]:size-3.5"
        >
          <ArrowLeftRight />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="font-semibold">{kind}</span>
            <ChainChip chainId={order.chainId} />
            {batch ? (
              <span className="text-small text-text-muted">
                {t('webTrading.cardLegs', { count: legs })}
              </span>
            ) : null}
            <Money value={value} className="ml-auto font-semibold" />
          </div>
          <p className="mt-1 flex min-w-0 flex-wrap items-center gap-x-1.5">
            {amountIn === null ? null : <Amount text={formatAmount(amountIn)} />}
            <span>{clampSym(order.tokenIn.symbol)}</span>
            {transfer || order.expectedOut === null ? null : (
              <>
                <ArrowRight aria-hidden className="size-3.5 shrink-0 text-text-muted" />
                <span className="text-text-muted">{t('webTrading.cardEstimate')}</span>
                <Amount text={formatAmount(order.expectedOut)} />
                <span>{clampSym(order.tokenOut.symbol)}</span>
                {order.tokenOut.chainId !== order.chainId ? (
                  <ChainChip chainId={order.tokenOut.chainId} />
                ) : null}
              </>
            )}
          </p>
        </div>
      </div>
      <dl className="flex min-w-0 flex-wrap gap-x-4 gap-y-1 text-small">
        <Fact label={t('webTrading.cardWallet')}>
          <span className="trd-mono" title={order.wallet}>
            {shortAddress(order.wallet)}
          </span>
        </Fact>
        {transfer && !batch && order.recipient ? (
          // Whole: a shortened address is how a lookalike gets approved.
          <Fact label={t(order.kind === 'revoke' ? 'webTrading.cardSpender' : 'webTrading.cardTo')}>
            <span className="trd-mono">{order.recipient}</span>
            {order.recipientLabel ? ` (${clampText(order.recipientLabel)})` : null}
          </Fact>
        ) : null}
        {!transfer && order.minOut !== null ? (
          <Fact label={t('webTrading.cardLeast')}>
            <Amount text={formatAmount(order.minOut)} /> {clampSym(order.tokenOut.symbol)}
          </Fact>
        ) : null}
        {order.priceImpactPct !== null && !transfer ? (
          <Fact label={t('webTrading.cardImpact')}>
            <span className={cn('trd-num', IMPACT_CLASS[impactTone(order.priceImpactPct)])}>
              {formatPct(order.priceImpactPct)}
            </span>
          </Fact>
        ) : null}
        {order.gasUsd !== null ? (
          <Fact label={t('webTrading.cardFee')}>
            <Money value={order.gasUsd} />
          </Fact>
        ) : null}
      </dl>
      <EngineNote text={order.reason} />
      <EngineNote text={order.note} />
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {left === null ? null : (
          <span className="inline-flex items-center gap-1.5 text-small text-warn tabular-nums">
            <Hourglass aria-hidden className="size-3.5" />
            {expired
              ? t('webTrading.statusExpired')
              : t('webTrading.cardExpires', { time: formatClock(left) })}
          </span>
        )}
        {showSession && order.sessionKey ? (
          <Link
            to={sessionKeyToPath(order.sessionKey)}
            viewTransition
            className="target inline-flex items-center gap-0.5 text-small font-medium text-accent underline-offset-2 hover:underline"
          >
            {t('webTrading.cardOpenSession')}
            <ArrowUpRight className="size-3.5" aria-hidden />
          </Link>
        ) : null}
        {expired ? null : (
          <div className="ml-auto">
            {canWrite ? (
              <Decision
                kind="order"
                id={order.orderId}
                digest={order.approval?.digest}
                legs={legs}
              />
            ) : (
              <p className="text-small text-text-muted">{t('webTrading.autoAwaitingDesktop')}</p>
            )}
          </div>
        )}
      </div>
    </li>
  )
}
