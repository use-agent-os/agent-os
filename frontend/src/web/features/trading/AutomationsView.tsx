import { useState, type ReactNode } from 'react'
import { Repeat } from 'lucide-react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import {
  errorText,
  formatAmount,
  sameAddress,
  shortAddress,
  shortHash,
  walletLabel,
} from '@/views/trading/logic'
import {
  isLiveMandate,
  isLiveTrigger,
  type MandateRun,
  type TriggerFire,
  type Wallet,
} from '@/views/trading/types'
import { Card, CardHeader } from '@/web/components/ui/card'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { DetailsBody } from '@/web/motion/Details'
import { Steady } from '@/web/motion/Steady'
import { AutomationControls, DcaEdit } from './AutomationControls'
import {
  AutomationFacts,
  Fact,
  Price,
  TYPE_KEY,
  automationPlan,
  type Automation,
} from './automation-facts'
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
import { clampSym, clampText, txUrl, useMask } from './safety'
import { useCanWrite } from './writes'

// Automations: the standing orders the engine runs by itself (DCA plans,
// price triggers, brackets), grouped by what the owner has to do about them,
// each with its figures and the runs the engine kept. Every figure is the
// engine's; nothing is counted here. With amounts hidden, what is spent,
// bought or moved is masked and prices stay. A paired browser can also
// decide on, pause, resume, stop, fire and edit them.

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
  const plan = automationPlan(a, useMask())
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
        <AutomationFacts a={a} />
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
          <DetailsBody>
            <ul>
              {runs.map((entry) => (
                <RunRow key={entry.key} entry={entry} a={a} />
              ))}
            </ul>
          </DetailsBody>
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
                <CardHeader title={t(g.key)} className="px-box pt-5 pb-2" />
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
    <Steady still={groups.some((g) => g.value === 'needs' && g.items.length > 0)}>
      <div className="flex flex-col gap-4" data-testid="trd-automations">
        {body}
      </div>
    </Steady>
  )
}
