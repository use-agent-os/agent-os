import { ArrowLeftRight, ArrowRight, ArrowUpRight, Droplets, Hourglass, Repeat } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { tradeApprovalKey, type TradeApproval } from '@/lib/trade-approvals'
import { useNow } from '@/lib/useNow'
import { cn } from '@/lib/utils'
import {
  approvalSecondsLeft,
  formatAmount,
  formatClock,
  formatPct,
  formatPrice,
  formatUsd,
  fromRaw,
  impactTone,
  sameAddress,
  shortAddress,
} from '@/views/trading/logic'
import {
  isLpKind,
  NATIVE_ADDRESS,
  type LpPlan,
  type LpPlanAmount,
  type Order,
} from '@/views/trading/types'
import { sessionKeyToPath } from '@/web/shell/session-url'
import '@/web/styles/page-trading.css'
import { approvalTitle, automationOf, canDecide, lpPositionLine } from './approval-words'
import {
  AutomationFacts,
  automationPlan,
  Fact as AutoFact,
  type Automation,
} from './automation-facts'
import { Decision } from './Decision'
import { Amount, ChainChip, EngineNote, formatWhen, Money } from './parts'
import { clampSym, clampText, useMask } from './safety'
import { useCanWrite } from './writes'

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
      <dt className="text-text-muted">{label}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]">{children}</dd>
    </div>
  )
}

function Facts({ children }: { children: ReactNode }) {
  return <dl className="flex min-w-0 flex-wrap gap-x-4 gap-y-1 text-small">{children}</dl>
}

function WalletFact({ address }: { address: string }) {
  return (
    <Fact label={t('webTrading.cardWallet')}>
      <span className="trd-mono" title={address}>
        {shortAddress(address)}
      </span>
    </Fact>
  )
}

function FeeFact({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return null
  return (
    <Fact label={t('webTrading.cardFee')}>
      <Money value={value} />
    </Fact>
  )
}

const IMPACT_CLASS = { ok: undefined, warn: 'text-warn', danger: 'text-danger' } as const

/** A swap, bridge, send or revoke: what leaves, what arrives, and to whom. */
function OrderTerms({ order, legs }: { order: Order; legs: number }) {
  const batch = legs > 1
  const transfer = order.kind === 'send' || order.kind === 'revoke'
  // A multisend's card stands for every leg: its figures are the batch's.
  const amountIn = batch ? (order.approval?.total ?? null) : order.amountIn
  return (
    <>
      <p className="flex min-w-0 flex-wrap items-center gap-x-1.5">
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
      <Facts>
        <WalletFact address={order.wallet} />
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
        <FeeFact value={order.gasUsd} />
      </Facts>
    </>
  )
}

const isZero = (human: string | null | undefined) => !(Number(human) > 0)

/** Both sides of a liquidity change, the empty one left out. */
function Pair({ plan, base, quote }: { plan: LpPlan; base: string; quote: string }) {
  const sides = [
    { amount: base, symbol: plan.token.symbol },
    { amount: quote, symbol: plan.quote.symbol },
  ]
  const filled = sides.filter((s) => !isZero(s.amount))
  return (
    <>
      {(filled.length > 0 ? filled : sides).map((s, i) => (
        <span key={i}>
          {i > 0 ? ' + ' : ''}
          <Amount text={formatAmount(s.amount)} /> {clampSym(s.symbol)}
        </span>
      ))}
    </>
  )
}

const human = (a: LpPlanAmount | null | undefined) => a?.human ?? '0'

/** The most an add may take, or the least a removal may return; null when it cannot be read. */
function bounds(plan: LpPlan): { base: string; quote: string } | null {
  try {
    return {
      base: fromRaw(plan.bounds.base, plan.token.decimals),
      quote: fromRaw(plan.bounds.quote, plan.quote.decimals),
    }
  } catch {
    return null
  }
}

function rangeText(plan: LpPlan): string | null {
  const { priceLower, priceUpper, mcapLower, mcapUpper } = plan.range
  if (mcapLower !== null && mcapUpper !== null)
    return t('webTrading.cardRangeMcap', {
      low: formatUsd(mcapLower, { compact: true }),
      high: formatUsd(mcapUpper, { compact: true }),
    })
  if (priceLower === null || priceUpper === null) return null
  // A ratio of two tokens: formatPrice's digits without its dollar sign.
  const ratio = (value: number) => formatPrice(value).replace('$', '')
  return t('webTrading.cardRangePrice', {
    low: ratio(priceLower),
    high: ratio(priceUpper),
    quote: clampSym(plan.quote.symbol),
    token: clampSym(plan.token.symbol),
  })
}

function lpWarnings(order: Order, plan: LpPlan): string[] {
  const out: string[] = []
  if (order.kind === 'lp_remove' && (plan.burn || plan.pct === 100))
    out.push(t('webTrading.cardBurns'))
  if (order.kind === 'lp_add' && plan.oneSided)
    out.push(
      t('webTrading.cardOneSided', {
        token: clampSym((plan.oneSided === 'base' ? plan.token : plan.quote).symbol),
      }),
    )
  const owed = plan.fees ?? plan.expected
  if (order.kind === 'lp_collect' && isZero(owed.base.human) && isZero(owed.quote.human))
    out.push(t('webTrading.cardNoFees'))
  const hook = plan.pool.hook ?? plan.pool.poolKey?.hooks
  if (hook && !sameAddress(hook, NATIVE_ADDRESS)) out.push(t('webTrading.cardHook'))
  return out
}

/** A liquidity change, in the terms the engine planned (never `amountIn`: that is raw liquidity). */
function LiquidityTerms({ order }: { order: Order }) {
  const plan = order.plan
  const adds = order.kind === 'lp_add'
  const range = plan ? rangeText(plan) : null
  const limit = plan && order.kind !== 'lp_collect' ? bounds(plan) : null
  const allows = [...new Set((plan?.approvals ?? []).filter((a) => a.needed).map((a) => a.symbol))]
  const slippage = order.slippagePct ?? plan?.slippagePct ?? null
  return (
    <>
      <p>{lpPositionLine(order)}</p>
      <Facts>
        <WalletFact address={order.wallet} />
        {plan ? (
          <>
            <Fact label={t(adds ? 'webTrading.cardDeposits' : 'webTrading.cardTakesOut')}>
              <Pair
                plan={plan}
                base={human(plan.expected.base)}
                quote={human(plan.expected.quote)}
              />
            </Fact>
            {limit === null ? null : (
              <Fact label={t(adds ? 'webTrading.cardAtMost' : 'webTrading.cardLeast')}>
                <Pair plan={plan} base={limit.base} quote={limit.quote} />
              </Fact>
            )}
            {order.kind === 'lp_remove' && plan.fees ? (
              <Fact label={t('webTrading.cardFeesPart')}>
                <Pair plan={plan} base={human(plan.fees.base)} quote={human(plan.fees.quote)} />
              </Fact>
            ) : null}
            {range ? <Fact label={t('webTrading.cardRange')}>{range}</Fact> : null}
            {allows.length > 0 ? (
              <Fact label={t('webTrading.cardAllows')}>
                {allows.map((s) => clampSym(s)).join(', ')}
              </Fact>
            ) : null}
          </>
        ) : null}
        {slippage !== null && order.kind !== 'lp_collect' ? (
          <Fact label={t('webTrading.cardSlippage')}>{formatPct(slippage)}</Fact>
        ) : null}
        <FeeFact value={order.gasUsd ?? plan?.gasUsd} />
      </Facts>
      {plan
        ? lpWarnings(order, plan).map((text) => (
            <p key={text} className="text-small text-warn">
              {text}
            </p>
          ))
        : null}
    </>
  )
}

/** A DCA plan, trigger or bracket: one yes covers every trade it makes after. */
function AutomationTerms({ a }: { a: Automation }) {
  const mask = useMask()
  const asks = a.type === 'dca' ? a.item.guards.buysNeedApproval : a.item.action.needsApproval
  const alerts = a.type !== 'dca' && a.item.kind === 'alert'
  return (
    <>
      <p className="min-w-0 [overflow-wrap:anywhere]">
        <span className="font-medium">{clampText(a.item.name, 40)}</span>
        {' · '}
        {clampSym(a.item.token.symbol)} · {automationPlan(a, mask)}
      </p>
      <dl className="trd-auto__facts">
        <AutomationFacts a={a} />
        {a.type === 'dca' ? (
          <>
            <AutoFact label="webTrading.cardCap">
              <Money value={a.item.budget.capUsd} />
            </AutoFact>
            <AutoFact label="webTrading.cardFirstBuy">
              {t(
                a.item.schedule.startNow ? 'webTrading.cardFirstNow' : 'webTrading.cardFirstLater',
              )}
            </AutoFact>
          </>
        ) : null}
        <AutoFact label="webTrading.autoWallet">
          <span className="trd-mono" title={a.item.wallet.address}>
            {shortAddress(a.item.wallet.address)}
          </span>
        </AutoFact>
        <AutoFact label="webTrading.cardThen">
          {t(
            alerts
              ? 'webTrading.cardThenNotifies'
              : asks
                ? 'webTrading.cardThenAsks'
                : 'webTrading.cardThenRuns',
          )}
        </AutoFact>
      </dl>
    </>
  )
}

/**
 * One thing the trading engine holds for the owner, outside the Trading
 * page: above the composer of the chat that asked, and in the Inbox. Every
 * kind shares this frame (what it is, the time left, the decision) and
 * brings its own terms. A paired browser approves or rejects it here,
 * exactly as on the Trading page (the approval is signed, after the sheet
 * has shown the terms read back from the gateway); any other connection is
 * told where to decide.
 */
export function TradeApprovalCard({
  approval,
  showSession = false,
  className,
}: {
  approval: TradeApproval
  /** Link to the chat that asked (the Inbox). */
  showSession?: boolean
  className?: string
}) {
  const canWrite = useCanWrite()
  const { expiresAt, sessionKey, legs } = approval
  const now = useNow(1000, expiresAt !== null, expiresAt ?? undefined)
  const left = approvalSecondsLeft({ expiresAt }, now)
  const expired = left === 0
  const order = approval.kind === 'order' ? approval.item : null
  const automation = automationOf(approval)
  const chainId = order?.chainId ?? automation?.item.chain.id
  const title = approvalTitle(approval)
  const liquidity = order !== null && isLpKind(order.kind)
  return (
    <li
      data-trade-id={tradeApprovalKey(approval)}
      data-testid="trade-approval-card"
      aria-label={title}
      className={cn(
        'flex min-w-0 flex-col gap-2.5 rounded-card border border-border bg-surface-1 p-3 shadow-card',
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-2.5">
        <span
          aria-hidden
          className="grid size-7 shrink-0 place-items-center rounded-full border border-border bg-surface-2 text-text-muted [&_svg]:size-3.5"
        >
          {liquidity ? <Droplets /> : automation ? <Repeat /> : <ArrowLeftRight />}
        </span>
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <span className="font-semibold">{title}</span>
          {chainId === undefined ? null : <ChainChip chainId={chainId} />}
          {legs > 1 ? (
            <span className="text-small text-text-muted">
              {t('webTrading.cardLegs', { count: legs })}
            </span>
          ) : null}
          {order ? (
            <Money
              value={legs > 1 ? (order.approval?.totalUsd ?? null) : order.valueUsd}
              className="ml-auto font-semibold"
            />
          ) : null}
        </div>
      </div>
      {order && liquidity ? <LiquidityTerms order={order} /> : null}
      {order && !liquidity ? <OrderTerms order={order} legs={legs} /> : null}
      {automation ? <AutomationTerms a={automation} /> : null}
      <EngineNote text={order?.reason ?? automation?.item.statusReason} />
      <EngineNote text={order?.note} />
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {left === null ? null : (
          <span className="inline-flex items-center gap-1.5 text-small text-warn tabular-nums">
            <Hourglass aria-hidden className="size-3.5" />
            {expired
              ? t('webTrading.statusExpired')
              : left > 3600
                ? t('webTrading.cardDecideBy', { time: formatWhen(expiresAt) })
                : t('webTrading.cardExpires', { time: formatClock(left) })}
          </span>
        )}
        {showSession && sessionKey ? (
          <Link
            to={sessionKeyToPath(sessionKey)}
            viewTransition
            className="target inline-flex items-center gap-0.5 text-small font-medium text-accent underline-offset-2 hover:underline"
          >
            {t('webTrading.cardOpenSession')}
            <ArrowUpRight className="size-3.5" aria-hidden />
          </Link>
        ) : null}
        {expired ? null : (
          <div className="ml-auto">
            {canWrite && canDecide(approval) ? (
              <Decision
                kind={approval.kind}
                id={approval.id}
                digest={approval.digest}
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
