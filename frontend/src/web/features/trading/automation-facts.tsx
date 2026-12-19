import type { ReactNode } from 'react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import { formatAmount, formatPct, formatPrice, formatUsd } from '@/views/trading/logic'
import { isLiveTrigger, type Bracket, type Mandate, type Trigger } from '@/views/trading/types'
import { Amount, formatWhen, Money } from './parts'
import { clampSym, clampText, namesFigure } from './safety'

// What a standing order says about itself, wherever it is shown: a row of
// Trading › Automations, and the card of one that waits for approval.

export type Automation =
  | { type: 'dca'; item: Mandate }
  | { type: 'trigger'; item: Trigger }
  | { type: 'bracket'; item: Bracket }

export const TYPE_KEY: Record<Automation['type'], MessageKey> = {
  dca: 'webTrading.dca',
  trigger: 'webTrading.trigger',
  bracket: 'webTrading.bracket',
}

export function Fact({ label, children }: { label: MessageKey; children: ReactNode }) {
  return (
    <div>
      <dt>{t(label)}</dt>
      <dd>{children}</dd>
    </div>
  )
}

/** A price: never masked. */
export function Price({ value }: { value: number | null }) {
  return <span className="trd-num">{formatPrice(value)}</span>
}

/** A price line, with the move from the price now that reaches it, while that is known. */
function Line({ price, away }: { price: number | null; away: number | null }) {
  return (
    <>
      <Price value={price} />
      {away !== null ? (
        <span className="trd-note"> ({formatPct(away, { signed: true })})</span>
      ) : null}
    </>
  )
}

function DcaFacts({ m }: { m: Mandate }) {
  const { runs, acquired, schedule } = m
  const buys = [
    runs.max === null
      ? String(runs.done)
      : t('webTrading.autoBuysOf', { done: runs.done, max: runs.max }),
    ...(runs.skipped > 0 ? [t('webTrading.autoSkipped', { count: runs.skipped })] : []),
    ...(runs.failed > 0 ? [t('webTrading.autoFailed', { count: runs.failed })] : []),
  ].join(' · ')
  return (
    <>
      {m.status === 'active' && schedule.nextRunAt ? (
        <Fact label="webTrading.autoNextBuy">{formatWhen(schedule.nextRunAt)}</Fact>
      ) : null}
      <Fact label="webTrading.autoEachBuy">
        <Money value={m.budget.usdPerRun} />
      </Fact>
      <Fact label="webTrading.autoBuys">{buys}</Fact>
      {runs.done > 0 ? (
        <>
          <Fact label="webTrading.autoBought">
            <Amount text={formatAmount(acquired.amount.human)} /> {clampSym(m.token.symbol)}
          </Fact>
          <Fact label="webTrading.autoAvgPrice">
            <Price value={acquired.avgPriceUsd} />
          </Fact>
          <Fact label="webTrading.autoUnrealized">
            <Money value={acquired.unrealizedUsd} signed toned />
          </Fact>
        </>
      ) : null}
      <Fact label="webTrading.autoPriceNow">
        <Price value={acquired.currentPriceUsd ?? m.token.priceUsd} />
      </Fact>
      {m.guards.maxPriceUsd !== null ? (
        <Fact label="webTrading.autoOnlyBelow">
          <Price value={m.guards.maxPriceUsd} />
        </Fact>
      ) : null}
    </>
  )
}

/** What a trigger or bracket moved, once an order finished it; what it would move, until then. */
function Moves({ item }: { item: Trigger | Bracket }) {
  const { result } = item
  if (result) {
    // A buy spends the quote for the token; a sell (and a bracket) the reverse.
    const buys = item.kind === 'buy'
    const from = buys ? item.quote : item.token
    const to = buys ? item.token : item.quote
    return (
      <Fact label="webTrading.autoMoved">
        <Amount text={formatAmount(result.amountIn.human)} /> {clampSym(from.symbol)}
        {result.amountOut ? (
          <>
            {' → '}
            <Amount text={formatAmount(result.amountOut.human)} /> {clampSym(to.symbol)}
          </>
        ) : null}
      </Fact>
    )
  }
  if (item.kind === 'alert' || !isLiveTrigger(item.status)) return null
  return (
    <Fact label="webTrading.autoMoves">
      <Money value={item.action.estimatedUsd} />
    </Fact>
  )
}

function TriggerFacts({ tr }: { tr: Trigger }) {
  const live = isLiveTrigger(tr.status)
  const { direction, stopPriceUsd, priceUsd } = tr.condition
  return (
    <>
      {live ? (
        <Fact label="webTrading.autoPriceNow">
          <Price value={tr.market.priceUsd} />
        </Fact>
      ) : null}
      <Fact label="webTrading.autoFiresAt">
        <Line
          price={direction === 'trail' ? stopPriceUsd : priceUsd}
          away={live ? tr.market.distancePct : null}
        />
      </Fact>
      <Moves item={tr} />
    </>
  )
}

function BracketFacts({ b }: { b: Bracket }) {
  const live = isLiveTrigger(b.status)
  return (
    <>
      {live ? (
        <Fact label="webTrading.autoPriceNow">
          <Price value={b.market.priceUsd} />
        </Fact>
      ) : null}
      <Fact label="webTrading.autoTakeProfit">
        <Line price={b.lines.takeProfitUsd} away={live ? b.market.upsidePct : null} />
      </Fact>
      <Fact label="webTrading.autoStopLoss">
        <Line price={b.lines.stopLossUsd} away={live ? b.market.downsidePct : null} />
      </Fact>
      <Moves item={b} />
    </>
  )
}

/** The figures of one standing order, by its type. */
export function AutomationFacts({ a }: { a: Automation }) {
  if (a.type === 'dca') return <DcaFacts m={a.item} />
  if (a.type === 'trigger') return <TriggerFacts tr={a.item} />
  return <BracketFacts b={a.item} />
}

/** Its terms in one line. */
export function automationPlan(a: Automation, mask: (text: string) => string): string {
  if (a.type === 'dca')
    return `${t('webTrading.dcaRuns', { schedule: clampText(a.item.schedule.label, 24) })} · ${t(
      'webTrading.dcaSpent',
      {
        spent: mask(formatUsd(a.item.budget.spentUsd)),
        cap: mask(formatUsd(a.item.budget.capUsd)),
      },
    )}`
  if (a.type === 'trigger') {
    // An action that names what it moves ("buy $50 of ETH") is a figure like
    // any other; one that moves nothing ("notify") stays readable.
    const action = clampText(a.item.action.label, 48)
    return `${clampText(a.item.condition.label, 40)} · ${namesFigure(a.item.action.label) ? mask(action) : action}`
  }
  return t('webTrading.bracketLines', {
    tp: clampText(a.item.lines.takeProfitLabel, 24),
    sl: clampText(a.item.lines.stopLossLabel, 24),
  })
}
