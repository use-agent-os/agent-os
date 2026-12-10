import { useState, type ReactNode } from 'react'
import { Repeat } from 'lucide-react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import {
  errorText,
  formatAmount,
  formatPct,
  formatPrice,
  formatUsd,
  sameAddress,
  shortAddress,
  shortHash,
  walletLabel,
} from '@/views/trading/logic'
import {
  isLiveMandate,
  isLiveTrigger,
  type Bracket,
  type Mandate,
  type MandateRun,
  type Trigger,
  type TriggerFire,
  type Wallet,
} from '@/views/trading/types'
import { Card, CardHeader } from '@/web/components/ui/card'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { AutomationControls, DcaEdit } from './AutomationControls'
import { useAutomations } from './data'
import { Decision } from './Decision'
import {
  Amount,
  ChainChip,
  EngineNote,
  ExplorerLink,
  formatWhen,
  Money,
  StatusBadge,
} from './parts'
import { clampSym, clampText, namesFigure, txUrl, useMask } from './safety'
import { useCanWrite } from './writes'

// Automations: the standing orders the engine runs by itself (DCA plans,
// price triggers, brackets), grouped by what the owner has to do about them,
// each with its figures and the runs the engine kept. Every figure is the
// engine's; nothing is counted here. With amounts hidden, what is spent,
// bought or moved is masked and prices stay. A paired browser can also
// decide on, pause, resume, stop, fire and edit them.

type Automation =
  | { type: 'dca'; item: Mandate }
  | { type: 'trigger'; item: Trigger }
  | { type: 'bracket'; item: Bracket }

type Group = 'needs' | 'running' | 'paused' | 'finished'

const GROUPS: readonly { value: Group; key: MessageKey }[] = [
  { value: 'needs', key: 'webTrading.autoNeeds' },
  { value: 'running', key: 'webTrading.autoRunning' },
  { value: 'paused', key: 'webTrading.autoPausedGroup' },
  { value: 'finished', key: 'webTrading.autoFinished' },
]

function groupOf(a: Automation): Group {
  if (a.item.status === 'awaiting_approval') return 'needs'
  if (a.item.status === 'paused') return 'paused'
  const live = a.type === 'dca' ? isLiveMandate(a.item.status) : isLiveTrigger(a.item.status)
  return live ? 'running' : 'finished'
}

const TYPE_KEY: Record<Automation['type'], MessageKey> = {
  dca: 'webTrading.dca',
  trigger: 'webTrading.trigger',
  bracket: 'webTrading.bracket',
}

function Fact({ label, children }: { label: MessageKey; children: ReactNode }) {
  return (
    <div>
      <dt>{t(label)}</dt>
      <dd>{children}</dd>
    </div>
  )
}

/** A price: never masked. */
function Price({ value }: { value: number | null }) {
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

const RUN_KEY: Record<MandateRun['status'] | TriggerFire['status'], MessageKey> = {
  pending: 'webTrading.runPending',
  parked: 'webTrading.runParked',
  filled: 'webTrading.runFilled',
  alerted: 'webTrading.runAlerted',
  skipped: 'webTrading.runSkipped',
  expired: 'webTrading.runExpired',
  rejected: 'webTrading.runRejected',
  failed: 'webTrading.runFailed',
}

interface Run {
  key: string
  run: MandateRun | TriggerFire
  /** A bracket's fire: which leg. */
  leg?: MessageKey
}

/** The runs the engine kept, newest first; a bracket's are its two legs' together. */
function runsOf(a: Automation): Run[] {
  if (a.type === 'dca') return a.item.history.map((run) => ({ key: `${run.n}`, run }))
  if (a.type === 'trigger') return a.item.fires.map((run) => ({ key: `${run.n}`, run }))
  const leg = (id: string, fires: readonly TriggerFire[], key: MessageKey): Run[] =>
    fires.map((run) => ({ key: `${id}:${run.n}`, run, leg: key }))
  return [
    ...leg('tp', a.item.takeProfit.fires, 'webTrading.autoTakeProfit'),
    ...leg('sl', a.item.stopLoss.fires, 'webTrading.autoStopLoss'),
  ].sort((x, y) => Date.parse(y.run.at) - Date.parse(x.run.at))
}

function RunRow({ entry: { run, leg }, a }: { entry: Run; a: Automation }) {
  const href = txUrl(a.item.chain.id, run.txHash)
  const word = RUN_KEY[run.status] as MessageKey | undefined
  return (
    <li className="trd-auto__run" data-testid="trd-automation-run">
      <span className="font-medium">
        {leg ? `${t(leg)} · ` : ''}
        {word ? t(word) : clampText(run.status, 20)}
      </span>
      <span className="text-text-muted">
        {formatWhen(run.at)}
        {run.manual ? ` · ${t('webTrading.autoByHand')}` : ''}
      </span>
      {'usd' in run && run.usd !== null ? <Money value={run.usd} /> : null}
      {'amount' in run && run.amount ? (
        <span>
          <Amount text={formatAmount(run.amount.human)} /> {clampSym(a.item.token.symbol)}
        </span>
      ) : null}
      {run.priceUsd !== null ? (
        <span>
          @ <Price value={run.priceUsd} />
        </span>
      ) : null}
      {href ? (
        <ExplorerLink href={href} label={t('webTrading.openTx')}>
          <span className="trd-mono">{shortHash(run.txHash)}</span>
        </ExplorerLink>
      ) : null}
      <EngineNote text={run.reason} />
    </li>
  )
}

/**
 * Why it is paused or over. The engine writes "user" for the owner's own act
 * and "user: <note>" when they gave a note; anything else is its own words.
 */
function Reason({ status, reason }: { status: string; reason: string | null }) {
  const text = reason?.trim()
  if (!text) return null
  const note = text.replace(/^user:\s*/, '')
  if (note && note !== 'user') return <EngineNote text={note} />
  const key =
    status === 'paused'
      ? 'webTrading.autoPausedByYou'
      : status === 'rejected'
        ? 'webTrading.autoRejectedByYou'
        : 'webTrading.autoStoppedByYou'
  return <p className="trd-order__note">{t(key)}</p>
}

function usePlan(a: Automation): string {
  const mask = useMask()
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

/** What can be done about it here: decide, control, edit, or (off a paired browser) nothing. */
function Actions({ a }: { a: Automation }) {
  const canWrite = useCanWrite()
  const [editing, setEditing] = useState(false)
  const { id, status, approval } = a.item
  if (status === 'awaiting_approval')
    return canWrite ? (
      <Decision kind={a.type} id={id} digest={approval?.digest} />
    ) : (
      <p className="trd-note">{t('webTrading.autoAwaitingDesktop')}</p>
    )
  if (!canWrite) return null
  if (editing && a.type === 'dca')
    return <DcaEdit mandate={a.item} onDone={() => setEditing(false)} />
  return (
    <AutomationControls
      kind={a.type}
      id={id}
      status={status}
      onEdit={a.type === 'dca' ? () => setEditing(true) : undefined}
    />
  )
}

function AutomationRow({ a, wallets }: { a: Automation; wallets: readonly Wallet[] }) {
  const plan = usePlan(a)
  const { item } = a
  const runs = runsOf(a)
  const owner = wallets.find((w) => sameAddress(w.address, item.wallet.address))
  const validUntil = a.type === 'dca' ? null : a.item.validUntil
  return (
    <li className="trd-row trd-auto" data-testid={`trd-automation-${a.type}`}>
      <div className="trd-auto__head">
        <div className="trd-order__main">
          <div className="trd-order__title">
            <span className="trd-note">{t(TYPE_KEY[a.type])}</span>
            <span className="truncate font-medium">{clampText(item.name, 40)}</span>
            <ChainChip chainId={item.chain.id} />
            <StatusBadge status={item.status} />
          </div>
          <p className="trd-order__note">
            <span className="font-medium text-text">{clampSym(item.token.symbol)}</span> · {plan}
          </p>
          <Reason status={item.status} reason={item.statusReason} />
        </div>
        <Actions a={a} />
      </div>
      <dl className="trd-auto__facts">
        {a.type === 'dca' ? (
          <DcaFacts m={a.item} />
        ) : a.type === 'trigger' ? (
          <TriggerFacts tr={a.item} />
        ) : (
          <BracketFacts b={a.item} />
        )}
        {validUntil ? (
          <Fact label="webTrading.autoValidUntil">{formatWhen(validUntil)}</Fact>
        ) : null}
        <Fact label="webTrading.autoWallet">
          {owner ? clampText(walletLabel(owner), 32) : shortAddress(item.wallet.address)}
        </Fact>
        <Fact label="webTrading.autoCreatedAt">{formatWhen(item.createdAt)}</Fact>
      </dl>
      {runs.length > 0 ? (
        <details className="trd-auto__history">
          <summary>{t('webTrading.autoHistory', { count: runs.length })}</summary>
          <ul>
            {runs.map((entry) => (
              <RunRow key={entry.key} entry={entry} a={a} />
            ))}
          </ul>
        </details>
      ) : null}
    </li>
  )
}

export function AutomationsView({
  wallets,
  wallet,
}: {
  wallets: readonly Wallet[]
  /** The page's wallet filter; empty when it shows every wallet. */
  wallet: string | undefined
}) {
  const { dca, triggers, brackets } = useAutomations(true)
  const [filter, setFilter] = useState<'all' | Group>('all')
  const queries = [dca, triggers, brackets]
  const failed = queries.filter((q) => q.isError)
  const all: Automation[] = [
    ...(dca.data?.mandates ?? []).map((item) => ({ type: 'dca' as const, item })),
    ...(triggers.data?.triggers ?? [])
      // A bracket's leg is shown by its bracket.
      .filter((item) => !item.bracket)
      .map((item) => ({ type: 'trigger' as const, item })),
    ...(brackets.data?.brackets ?? []).map((item) => ({ type: 'bracket' as const, item })),
  ]
  // The lists are read whole, so the page's wallet filter applies here.
  const items = wallet ? all.filter((a) => sameAddress(a.item.wallet.address, wallet)) : all
  const groups = GROUPS.map((g) => ({ ...g, items: items.filter((a) => groupOf(a) === g.value) }))
  // A group that emptied (its last one was resumed, say) falls back to all.
  const shown = groups.some((g) => g.value === filter && g.items.length > 0) ? filter : 'all'

  let body: ReactNode
  if (items.length === 0 && failed.length > 0)
    body = (
      <ErrorState
        title={t('webTrading.automationsFailed')}
        message={errorText(failed[0]?.error)}
        onRetry={() => failed.forEach((q) => void q.refetch())}
      />
    )
  else if (items.length === 0 && queries.some((q) => q.isPending))
    body = <Skeleton className="h-40 rounded-card" />
  else if (items.length === 0)
    body = (
      <EmptyState
        size="sm"
        icon={<Repeat />}
        title={t('webTrading.automationsEmpty')}
        description={t('webTrading.automationsEmptyBody')}
      />
    )
  else
    body = (
      <>
        {failed.length > 0 ? (
          <p className="trd-callout" role="note">
            {t('webTrading.automationsPartial', {
              reason: clampText(errorText(failed[0]?.error), 160),
            })}
          </p>
        ) : null}
        <SegmentedControl
          aria-label={t('webTrading.autoFilter')}
          size="sm"
          value={shown}
          onChange={setFilter}
          options={[
            { value: 'all' as const, label: `${t('webTrading.autoAll')} ${items.length}` },
            ...groups.map((g) => ({
              value: g.value,
              label: `${t(g.key)} ${g.items.length}`,
              disabled: g.items.length === 0,
            })),
          ]}
        />
        {groups
          .filter((g) => g.items.length > 0 && (shown === 'all' || shown === g.value))
          .map((g) => (
            <Card asChild padding="none" key={g.value}>
              <section aria-label={t(g.key)}>
                <CardHeader title={t(g.key)} className="px-4 pt-4 pb-2" />
                <ul className="trd-rows">
                  {g.items.map((a) => (
                    <AutomationRow key={`${a.type}:${a.item.id}`} a={a} wallets={wallets} />
                  ))}
                </ul>
              </section>
            </Card>
          ))}
      </>
    )

  return (
    <div className="flex flex-col gap-4" data-testid="trd-automations">
      {body}
    </div>
  )
}
