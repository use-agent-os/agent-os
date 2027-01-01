import './setup-proposal.css'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock,
  Lock,
  Undo2,
} from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { useRpc } from '@/app/providers'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
import {
  autoApplied,
  canUndo,
  decidedByChannel,
  diffEntries,
  keptWorkspaces,
  formatCountdown,
  hasSensitiveLines,
  isEmojiAvatar,
  operationLines,
  proposalView,
  rawDiff,
  revertConflicts,
  riskNotes,
  URGENT_MS,
  type DiffEntry,
  type ProposalState,
  type TeamRole,
} from '@/lib/setup-proposals'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import {
  approveProposal,
  denyProposal,
  ensureProposal,
  undoProposal,
  loadCodeChannels,
  mintApprovalCode,
  restartGatewaySafely,
  rpcErrorCode,
  type ApprovalCode,
  type CodeChannel,
} from '@/lib/setup-sync'
import { useNow } from '@/lib/useNow'
import { answerRow } from '@/lib/answer-press'
import { useGatewayStatus } from '~/lib/use-gateway-status'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { SubagentAvatar } from '~/views/session/SubagentAvatar'

function fill(template: string, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce((s, [k, v]) => s.replace(`{${k}}`, String(v)), template)
}

const OPS = new Set([
  'revert',
  'agent.create',
  'team.create',
  'binding.add',
  'binding.remove',
  'agent.set',
  'session_access.set',
  'agent.persona.set',
])
const SECTIONS = new Set(['agents', 'bindings', 'session_access'])

const opLabel = (op: string) =>
  t((OPS.has(op) ? `proposal.op.${op}` : 'proposal.op.unknown') as MessageKey)
const sectionLabel = (s: string) =>
  t((SECTIONS.has(s) ? `proposal.section.${s}` : 'proposal.section.other') as MessageKey)
const statusLabel = (s: ProposalState) => t(`proposal.status.${s}` as MessageKey)

/** Agent-written seed-file text: folded, shown in full as plain text when opened. */
function SeedText({ label, text }: { label: string; text: string }) {
  return (
    <details className="sp__seed">
      <summary>{label}</summary>
      <p className="sp__seed-text">{text}</p>
    </details>
  )
}

/** A custom team's roles, coordinator first. Avatars are text: a URL is never loaded. */
function RoleList({ roles }: { roles: TeamRole[] }) {
  return (
    <ul className="sp__roles" aria-label={t('proposal.roles')}>
      {roles.map((role, index) => {
        const emoji = role.avatar && isEmojiAvatar(role.avatar) ? role.avatar : null
        const link = role.avatar && !emoji ? role.avatar : null
        return (
          <li key={`${role.id}-${index}`} className="sp__role" data-lead={role.lead || undefined}>
            {emoji ? (
              <span className="sp__role-emoji" aria-hidden>
                {emoji}
              </span>
            ) : (
              <SubagentAvatar seed={role.id} size={22} />
            )}
            <div className="sp__role-body">
              <p className="sp__role-head">
                <span className="sp__strong">{role.name}</span>{' '}
                <code className="sp__muted">{role.id}</code>
                {role.lead ? (
                  <span className="sp__tag" title={t('proposal.role.leadHint')}>
                    {t('proposal.role.lead')}
                  </span>
                ) : null}
              </p>
              {role.description ? <p className="sp__muted">{role.description}</p> : null}
              {role.model || role.skills || link ? (
                <span className="sp__chips">
                  {role.model ? (
                    <span className="sp__chip">
                      <span className="sp__muted">model</span> {role.model}
                    </span>
                  ) : null}
                  {role.skills ? (
                    <span className="sp__chip">
                      <span className="sp__muted">skills</span> {role.skills.join(', ')}
                    </span>
                  ) : null}
                  {link ? (
                    <span className="sp__chip">
                      <span className="sp__muted">avatar</span> {link}
                    </span>
                  ) : null}
                </span>
              ) : null}
              {role.persona ? (
                <SeedText label={t('proposal.role.persona')} text={role.persona} />
              ) : null}
              {role.instructions ? (
                <SeedText label={t('proposal.role.instructions')} text={role.instructions} />
              ) : null}
            </div>
          </li>
        )
      })}
    </ul>
  )
}

function refusalText(error: unknown): string {
  switch (rpcErrorCode(error)) {
    case 'setup.hash_mismatch':
      return t('proposal.error.hash')
    case 'setup.expired':
      return t('proposal.error.expired')
    case 'setup.already_decided':
      return t('proposal.error.decided')
    case 'setup.operator_required':
      return t('proposal.error.operator')
    case 'setup.console_required':
      return t('proposal.error.console')
    case 'setup.no_approvers':
      return t('proposal.error.noApprovers')
    case 'setup.approver_required':
      return t('proposal.error.approver')
    case 'setup.code_limit':
      return t('proposal.error.codeLimit')
    case 'setup.stale_revision':
      return t('proposal.error.stale')
    case 'setup.doctor_error':
      return t('proposal.error.doctor')
    default:
      return fill(t('proposal.error.other'), {
        message: error instanceof Error ? error.message : String(error),
      })
  }
}

/** A new entry with many fields starts folded (its header says what it is); a change or removal is open. */
const FOLD_ABOVE = 6

function DiffView({ entry, pinOpen }: { entry: DiffEntry; pinOpen: boolean }) {
  const kind = t(`proposal.diff.${entry.kind === 'added' ? 'new' : entry.kind}` as MessageKey)
  return (
    <details
      className="sp__diff"
      data-kind={entry.kind}
      // Approve is enabled: a block that sets tools, skills, a workspace, a model or an
      // allow-list is never folded away.
      open={
        (pinOpen && hasSensitiveLines(entry)) ||
        entry.kind !== 'added' ||
        entry.lines.length <= FOLD_ABOVE
      }
    >
      <summary className="sp__diff-head">
        <ChevronRight className="sp__chevron size-3" strokeWidth={1.75} aria-hidden />
        <span className="sp__muted">{sectionLabel(entry.section)}</span>
        {entry.subject ? <code>{entry.subject}</code> : null}
        <span className="sp__tag" data-kind={entry.kind}>
          {kind}
        </span>
        <span className="sp__muted sp__fields">
          {fill(t('proposal.diff.fields'), { count: entry.lines.length })}
        </span>
      </summary>
      <ul className="sp__lines">
        {entry.lines.map((line) => (
          <li key={line.key}>
            {line.mark === 'change' ? (
              <>
                <Row
                  side="before"
                  sign="−"
                  label={t('proposal.diff.before')}
                  k={line.key}
                  v={line.before}
                />
                <Row
                  side="after"
                  sign="+"
                  label={t('proposal.diff.after')}
                  k={line.key}
                  v={line.after}
                />
              </>
            ) : (
              <Row
                side={line.mark === 'remove' ? 'before' : 'after'}
                sign={line.mark === 'remove' ? '−' : '+'}
                label={
                  line.mark === 'remove' ? t('proposal.diff.removedLine') : t('proposal.diff.added')
                }
                k={line.key}
                v={line.before ?? line.after}
              />
            )}
          </li>
        ))}
      </ul>
    </details>
  )
}

function Row({
  side,
  sign,
  label,
  k,
  v,
}: {
  side: 'before' | 'after'
  sign: string
  label: string
  k: string
  v: string | null
}) {
  return (
    <span className="sp__row" data-side={side}>
      <span className="sp__sign" aria-label={label}>
        {sign}
      </span>
      <span className="sp__key">{k}</span>
      <span className="sp__val">{v}</span>
    </span>
  )
}

function Actions({ proposal }: { proposal: SetupProposal }) {
  const rpc = useRpc()
  const standing = useOperatorStanding()
  const proved = unlockState(standing) === 'proved'
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null)
  const [denying, setDenying] = useState(false)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const reasonId = useId()

  const run = async (kind: 'approve' | 'deny') => {
    setBusy(kind)
    setError(null)
    try {
      if (kind === 'approve') await approveProposal(rpc, proposal)
      else await denyProposal(rpc, proposal, reason)
    } catch (e) {
      setError(refusalText(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="sp__actions">
      {proposal.requiresConsole ? (
        <div className="sp__locked" role="note">
          <AlertTriangle className="size-3.5" strokeWidth={1.75} aria-hidden />
          <div>
            <p className="sp__strong">{t('proposal.consoleOnly.title')}</p>
            <p className="sp__muted">{t('proposal.consoleOnly.body')}</p>
          </div>
        </div>
      ) : null}
      {!proved ? (
        <div className="sp__locked" role="note">
          <Lock className="size-3.5" strokeWidth={1.75} aria-hidden />
          <div>
            <p className="sp__strong">{t('proposal.locked.title')}</p>
            <p className="sp__muted">{t('proposal.locked.body')}</p>
          </div>
        </div>
      ) : null}
      {denying ? (
        <div className="sp__deny">
          <label htmlFor={reasonId} className="sp__muted">
            {t('proposal.deny.reason')}
          </label>
          <input
            id={reasonId}
            className="sp__input"
            value={reason}
            maxLength={300}
            onChange={(e) => setReason(e.target.value)}
            autoFocus
          />
          <div ref={answerRow} className="sp__buttons">
            <Button variant="danger" disabled={busy !== null} onClick={() => void run('deny')}>
              {t('proposal.deny.confirm')}
            </Button>
            <Button variant="ghost" disabled={busy !== null} onClick={() => setDenying(false)}>
              {t('proposal.cancel')}
            </Button>
          </div>
        </div>
      ) : (
        <div ref={answerRow} className="sp__buttons">
          <Button
            variant="primary"
            disabled={!proved || busy !== null}
            onClick={() => void run('approve')}
          >
            {busy === 'approve' ? t('proposal.approving') : t('proposal.approve')}
          </Button>
          <Button disabled={!proved || busy !== null} onClick={() => setDenying(true)}>
            {t('proposal.deny')}
          </Button>
        </div>
      )}
      {error ? (
        <p role="alert" className="sp__error">
          {error}
        </p>
      ) : null}
      {proved && !proposal.requiresConsole ? <CodeCard proposal={proposal} /> : null}
    </div>
  )
}

/** Email approvers decide with a one-time code the operator mints here; shown once, never kept. */
function CodeCard({ proposal }: { proposal: SetupProposal }) {
  const rpc = useRpc()
  const [channels, setChannels] = useState<CodeChannel[] | null>(null)
  const [channel, setChannel] = useState('')
  const [approver, setApprover] = useState('')
  const [code, setCode] = useState<ApprovalCode | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const now = useNow(1000, code !== null, code?.expiresAt)

  useEffect(() => {
    let live = true
    void loadCodeChannels(rpc).then((list) => {
      if (!live) return
      setChannels(list)
      setChannel((c) => c || list[0]?.channel || '')
    })
    return () => {
      live = false
    }
  }, [rpc])

  const approvers = channels?.find((c) => c.channel === channel)?.approvers ?? []
  const chosen = approver && approvers.includes(approver) ? approver : (approvers[0] ?? '')
  if (!channels || channels.length === 0) return null

  const get = async () => {
    setBusy(true)
    setError(null)
    try {
      setCode(await mintApprovalCode(rpc, proposal.id, channel, chosen))
    } catch (e) {
      setError(
        rpcErrorCode(e)
          ? refusalText(e)
          : fill(t('proposal.code.failed'), {
              message: e instanceof Error ? e.message : String(e),
            }),
      )
    } finally {
      setBusy(false)
    }
  }

  const left = code ? Math.max(0, code.expiresAt - now) : 0
  return (
    <section className="sp__block" aria-label={t('proposal.code.title')}>
      <h4 className="sp__label">{t('proposal.code.title')}</h4>
      <p className="sp__muted">{fill(t('proposal.code.body'), { id: proposal.id })}</p>
      {code && left > 0 ? (
        <div className="sp__buttons">
          <code className="sp__chip" data-testid="approval-code">
            {code.code}
          </code>
          <Button onClick={() => void navigator.clipboard?.writeText(code.command)}>
            {t('proposal.code.copy')}
          </Button>
          <Button variant="ghost" onClick={() => setCode(null)}>
            {t('proposal.code.done')}
          </Button>
          <p className="sp__muted">
            {t('proposal.code.once')}{' '}
            {fill(t('proposal.code.expires'), {
              time: formatCountdown(left),
              approver: code.approver,
              channel: code.channel,
              attempts: code.attempts,
            })}
          </p>
        </div>
      ) : (
        <div className="sp__buttons">
          {channels.length > 1 ? (
            <select
              aria-label={t('proposal.code.channel')}
              value={channel}
              onChange={(e) => setChannel(e.target.value)}
            >
              {channels.map((c) => (
                <option key={c.channel}>{c.channel}</option>
              ))}
            </select>
          ) : null}
          {approvers.length > 1 ? (
            <select
              aria-label={t('proposal.code.approver')}
              value={chosen}
              onChange={(e) => setApprover(e.target.value)}
            >
              {approvers.map((a) => (
                <option key={a}>{a}</option>
              ))}
            </select>
          ) : null}
          <Button disabled={busy || !chosen} onClick={() => void get()}>
            {busy ? t('proposal.code.getting') : t('proposal.code.get')}
          </Button>
        </div>
      )}
      {error ? (
        <p role="alert" className="sp__error">
          {error}
        </p>
      ) : null}
    </section>
  )
}

function Result({
  proposal,
  view,
}: {
  proposal: SetupProposal
  view: ReturnType<typeof proposalView>
}) {
  const rpc = useRpc()
  const [ask, setAsk] = useState<'idle' | 'busy' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)
  const sessionKey = proposal.requester.sessionKey

  const reask = async () => {
    if (!sessionKey) return
    setAsk('busy')
    setError(null)
    try {
      await rpc.call('chat.send', {
        sessionKey,
        message: fill(t('proposal.repropose.message'), { id: proposal.id }),
      })
      setAsk('done')
    } catch (e) {
      setAsk('idle')
      setError(
        fill(t('proposal.repropose.failed'), {
          message: e instanceof Error ? e.message : String(e),
        }),
      )
    }
  }

  const retryable = view.state === 'stale' || view.state === 'expired'
  const channelDecision = decidedByChannel(proposal)
  return (
    <div className="sp__result" data-state={view.state}>
      {channelDecision ? (
        <p className="sp__strong" data-testid="decided-by">
          {fill(
            t(
              channelDecision.viaCode
                ? 'proposal.decidedBy.channelCode'
                : view.state === 'denied'
                  ? 'proposal.decidedBy.denied'
                  : 'proposal.decidedBy.channel',
            ),
            { sender: channelDecision.sender ?? '?', channel: channelDecision.channel ?? '?' },
          )}
        </p>
      ) : null}
      {view.state === 'applied' ? <p>{t('proposal.result.applied')}</p> : null}
      {view.restartRequired ? (
        <RestartRow sessionKey={sessionKey} appliedAt={proposal.decidedAt} />
      ) : null}
      {view.state === 'denied' ? (
        <p>
          {t('proposal.result.denied')}{' '}
          {view.reason ? fill(t('proposal.result.denied.reason'), { reason: view.reason }) : ''}
        </p>
      ) : null}
      {view.state === 'failed' ? (
        <p>
          {t('proposal.result.failed')} {view.reason ?? ''}
        </p>
      ) : null}
      {view.state === 'expired' ? <p>{t('proposal.result.expired')}</p> : null}
      {view.state === 'stale' ? <p>{t('proposal.result.stale')}</p> : null}
      {retryable && sessionKey ? (
        <div className="sp__buttons">
          <Button disabled={ask !== 'idle'} onClick={() => void reask()}>
            {ask === 'busy'
              ? t('proposal.repropose.busy')
              : ask === 'done'
                ? t('proposal.repropose.done')
                : t('proposal.repropose')}
          </Button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="sp__error">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/**
 * When the gateway last booted, in ms, from its `status` uptime (taken when the
 * answer arrived), or null while that is not known yet.
 */
function useGatewayBootedAt(): number | null {
  const status = useGatewayStatus()
  const uptime = status.data?.uptime_ms
  return typeof uptime === 'number' && uptime > 0 ? status.dataUpdatedAt - uptime : null
}

/**
 * The gateway has to restart before an applied change takes effect: say so and
 * offer it. Once the gateway has booted since the change was applied (from this
 * button, Settings, or the agent), the restart is done: say that instead, so the
 * button is not offered again when the card mounts anew after the reconnect.
 */
function RestartRow({
  sessionKey,
  appliedAt,
}: {
  sessionKey: string | null
  appliedAt: number | null
}) {
  const rpc = useRpc()
  const bootedAt = useGatewayBootedAt()
  const [restart, setRestart] = useState<'idle' | 'busy' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)
  if (appliedAt !== null && bootedAt !== null && bootedAt > appliedAt) {
    return (
      <div className="sp__restart" role="status" data-state="restarted">
        <div>
          <p className="sp__strong">{t('proposal.result.restarted')}</p>
          <p className="sp__muted">{t('proposal.result.restarted.body')}</p>
        </div>
      </div>
    )
  }
  const go = async () => {
    setRestart('busy')
    setError(null)
    try {
      await restartGatewaySafely(rpc, sessionKey)
      setRestart('done')
    } catch (e) {
      setRestart('idle')
      setError(
        fill(t('proposal.result.restart.failed'), {
          message: e instanceof Error ? e.message : String(e),
        }),
      )
    }
  }
  return (
    <>
      <div className="sp__restart" role="status">
        <div>
          <p className="sp__strong">{t('proposal.result.restart')}</p>
          <p className="sp__muted">{t('proposal.result.restart.body')}</p>
        </div>
        <Button variant="primary" disabled={restart !== 'idle'} onClick={() => void go()}>
          {restart === 'busy'
            ? t('proposal.result.restart.busy')
            : restart === 'done'
              ? t('proposal.result.restart.done')
              : t('proposal.result.restart.go')}
        </Button>
      </div>
      {error ? (
        <p role="alert" className="sp__error">
          {error}
        </p>
      ) : null}
    </>
  )
}

function whereLabel(origin: string | null): string {
  switch (origin) {
    case 'console':
      return t('proposal.applied.whereConsole')
    case 'cli':
      return t('proposal.applied.whereCli')
    case 'channel_dm':
      return t('proposal.applied.whereChannel')
    default:
      return t('proposal.applied.whereDesktop')
  }
}

/** The undo's refusal as a sentence, and the paths a conflict names. */
function undoRefusal(error: unknown): { text: string; conflicts: string[] } {
  switch (rpcErrorCode(error)) {
    case 'setup.revert_conflict':
      return { text: t('proposal.undo.conflict'), conflicts: revertConflicts(error) }
    case 'setup.not_revertable':
    case 'setup.already_reverted':
      return { text: t('proposal.undo.notRevertable'), conflicts: [] }
    case 'setup.operator_required':
      return { text: t('proposal.error.operator'), conflicts: [] }
    default:
      return {
        text: fill(t('proposal.undo.failed'), {
          message: error instanceof Error ? error.message : String(error),
        }),
        conflicts: [],
      }
  }
}

/**
 * A setup request the gateway applied at once because the operator asked for it
 * themself: what changed, a restart if one is needed, and Undo. Once undone it
 * says so; the undo of one (an agent undid it for the operator) reads as undone.
 */
function AppliedCard({ proposal }: { proposal: SetupProposal }) {
  const rpc = useRpc()
  const titleId = useId()
  const standing = useOperatorStanding()
  const proved = unlockState(standing) === 'proved'
  const isUndo = (proposal.kind ?? 'proposal') === 'revert'
  const revert = useSetupProposals((s) =>
    proposal.revertedBy ? s.items[proposal.revertedBy] : undefined,
  )
  const undone = isUndo || !!proposal.revertedBy
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusal] = useState<{ text: string; conflicts: string[] } | null>(null)
  const entries = diffEntries(proposal.changes)
  const origin = autoApplied(proposal)?.origin ?? null
  const kept = keptWorkspaces(isUndo ? proposal : (revert ?? proposal))
  // Once undone, the restart that matters is the undo's, not the original change's.
  const restartFor = undone && !isUndo ? revert : proposal
  const restartNeeded = restartFor?.result?.restartRequired === true

  useEffect(() => {
    if (proposal.revertedBy) void ensureProposal(rpc, proposal.revertedBy)
  }, [rpc, proposal.revertedBy])

  const undo = async () => {
    setBusy(true)
    setRefusal(null)
    try {
      await undoProposal(rpc, proposal)
    } catch (e) {
      setRefusal(undoRefusal(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="sp" data-state={undone ? 'undone' : 'applied'} aria-labelledby={titleId}>
      <header className="sp__head">
        <span className="sp__icon" aria-hidden>
          {undone ? (
            <Undo2 className="size-4" strokeWidth={1.75} />
          ) : (
            <CheckCircle2 className="size-4" strokeWidth={1.75} />
          )}
        </span>
        <div className="sp__who">
          <h3 id={titleId} className="sp__title">
            {undone ? t('proposal.undone.title') : t('proposal.applied.title')}
          </h3>
          <p className="sp__muted sp__requester">
            <SubagentAvatar seed={proposal.requester.agentId} size={16} />
            {isUndo
              ? fill(t('proposal.undone.of'), { id: proposal.revertOf ?? '' })
              : fill(t('proposal.applied.from'), {
                  agent: proposal.requester.agentId,
                  where: whereLabel(origin),
                })}
          </p>
        </div>
        <div className="sp__meta">
          <span className="sp__status" data-state={undone ? 'denied' : 'applied'} aria-hidden>
            {undone ? t('proposal.undone.title') : t('proposal.status.applied')}
          </span>
        </div>
      </header>

      <div className="sp__untrusted" role="group" aria-label={t('proposal.untrusted')}>
        <p className="sp__label">{t('proposal.untrusted')}</p>
        <p className="sp__summary">{proposal.summary}</p>
      </div>

      <section className="sp__block" aria-label={t('proposal.applied.changes')}>
        <h4 className="sp__label">{t('proposal.applied.changes')}</h4>
        {entries.length === 0 ? (
          <p className="sp__muted">{t('proposal.changes.none')}</p>
        ) : (
          entries.map((entry) => <DiffView key={entry.path} entry={entry} pinOpen={false} />)
        )}
      </section>

      {restartNeeded ? (
        <RestartRow
          sessionKey={proposal.requester.sessionKey}
          appliedAt={restartFor?.decidedAt ?? null}
        />
      ) : null}

      {undone ? (
        <div className="sp__result" data-state="undone">
          <p>{t('proposal.undone.body')}</p>
          {kept.length > 0 ? (
            <p className="sp__muted" data-testid="kept-workspaces">
              {fill(t('proposal.undone.kept'), { paths: kept.map((k) => k.path).join(', ') })}
            </p>
          ) : null}
        </div>
      ) : canUndo(proposal) ? (
        <div className="sp__actions">
          {!proved ? (
            <div className="sp__locked" role="note">
              <Lock className="size-3.5" strokeWidth={1.75} aria-hidden />
              <p>{t('proposal.undo.locked')}</p>
            </div>
          ) : null}
          <div ref={answerRow} className="sp__buttons">
            <Button disabled={!proved || busy} onClick={() => void undo()}>
              {busy ? t('proposal.undo.busy') : t('proposal.undo')}
            </Button>
            <span className="sp__muted">{t('proposal.undo.hint')}</span>
          </div>
          {refusal ? (
            <div role="alert" className="sp__error">
              <p>{refusal.text}</p>
              {refusal.conflicts.length > 0 ? (
                <ul>
                  {refusal.conflicts.map((c) => (
                    <li key={c}>
                      <code>{c}</code>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </article>
  )
}

/**
 * A setup request an agent filed, as the desktop shows it: the approval card
 * while it waits, the "Applied" card (with Undo) when the gateway applied it at
 * once for the operator. The agent's summary
 * is untrusted text in a set-apart box; the diff and the risks come from the
 * gateway. Logic is shared with the web console (`@/lib/setup-*`).
 */
function RequestCard({ proposal }: { proposal: SetupProposal }) {
  const titleId = useId()
  const now = useNow(1000, proposal.status === 'pending', proposal.expiresAt)
  const view = proposalView(proposal, now)
  const entries = diffEntries(proposal.changes)
  const risks = riskNotes(proposal)
  const urgent = view.state === 'pending' && view.remainingMs < URGENT_MS

  return (
    <article className="sp" data-state={view.state} aria-labelledby={titleId}>
      <header className="sp__head">
        <span className="sp__icon" aria-hidden>
          <ClipboardCheck className="size-4" strokeWidth={1.75} />
        </span>
        <div className="sp__who">
          <h3 id={titleId} className="sp__title">
            {t('proposal.title')}
            <span className="sr-only">{`: ${statusLabel(view.state)}`}</span>
          </h3>
          <p className="sp__muted sp__requester">
            <SubagentAvatar seed={proposal.requester.agentId} size={16} />
            {t('proposal.requestedBy')} <strong>{proposal.requester.agentId}</strong>
          </p>
        </div>
        <div className="sp__meta">
          <span className="sp__status" data-state={view.state} aria-hidden>
            {statusLabel(view.state)}
          </span>
          {view.state === 'pending' ? (
            <span className="sp__count" data-urgent={urgent || undefined}>
              <Clock className="size-3" strokeWidth={1.75} aria-hidden />
              <span aria-hidden>{formatCountdown(view.remainingMs)}</span>
              <span className="sr-only">
                {fill(t('proposal.expiresIn'), { time: formatCountdown(view.remainingMs) })}
              </span>
            </span>
          ) : null}
        </div>
      </header>

      <div className="sp__untrusted" role="group" aria-label={t('proposal.untrusted')}>
        <p className="sp__label">{t('proposal.untrusted')}</p>
        <p className="sp__summary">{proposal.summary}</p>
        <p className="sp__muted">{t('proposal.untrusted.hint')}</p>
      </div>

      {risks.length > 0 ? (
        <section className="sp__risks" aria-label={t('proposal.risks')}>
          <h4>
            <AlertTriangle className="size-3.5" strokeWidth={1.75} aria-hidden />
            {t('proposal.risks')}
          </h4>
          <ul>
            {risks.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="sp__block" aria-label={t('proposal.operations')}>
        <h4 className="sp__label">{t('proposal.operations')}</h4>
        <ol className="sp__ops">
          {operationLines(proposal.operations, proposal.changes).map((op, i) => (
            <li key={`${op.op}:${i}`}>
              <span className="sp__strong">{opLabel(op.op)}</span>
              <span className="sp__chips">
                {op.fields.map((f) => (
                  <span
                    key={f.key}
                    className="sp__chip"
                    data-unwritten={f.written ? undefined : true}
                    title={f.written ? undefined : t('proposal.notWritten.hint')}
                  >
                    <span className="sp__muted">{f.key}</span> {f.value}
                    {f.written ? null : (
                      <em className="sp__muted"> ({t('proposal.notWritten')})</em>
                    )}
                  </span>
                ))}
              </span>
              {op.roles.length > 0 ? <RoleList roles={op.roles} /> : null}
              {op.texts.map((item) => (
                <SeedText
                  key={item.key}
                  label={t(
                    item.key === 'persona' ? 'proposal.role.persona' : 'proposal.role.instructions',
                  )}
                  text={item.text}
                />
              ))}
            </li>
          ))}
        </ol>
      </section>

      {proposal.affected.agents.length + proposal.affected.channels.length > 0 ? (
        <section className="sp__block" aria-label={t('proposal.affected')}>
          <h4 className="sp__label">{t('proposal.affected')}</h4>
          <ul className="sp__affected">
            {proposal.affected.agents.map((id) => (
              <li key={`a:${id}`}>
                <SubagentAvatar seed={id} size={20} />
                <span>{id}</span>
              </li>
            ))}
            {proposal.affected.channels.map((name) => (
              <li key={`c:${name}`}>
                <span className="sp__muted" aria-hidden>
                  #
                </span>
                <span>{name}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="sp__block" aria-label={t('proposal.changes')}>
        <h4 className="sp__label">{t('proposal.changes')}</h4>
        {entries.length === 0 ? (
          <p className="sp__muted">{t('proposal.changes.none')}</p>
        ) : (
          entries.map((entry) => (
            <DiffView key={entry.path} entry={entry} pinOpen={view.state === 'pending'} />
          ))
        )}
        <details className="sp__raw">
          <summary>{t('proposal.raw')}</summary>
          <pre tabIndex={0}>{rawDiff(proposal.changes)}</pre>
        </details>
      </section>

      {view.state === 'pending' ? (
        <Actions proposal={proposal} />
      ) : (
        <Result proposal={proposal} view={view} />
      )}
    </article>
  )
}

export function SetupProposalCard({ proposal }: { proposal: SetupProposal }) {
  const applied =
    proposal.status === 'applied' &&
    (autoApplied(proposal) !== null || (proposal.kind ?? 'proposal') === 'revert')
  return applied ? <AppliedCard proposal={proposal} /> : <RequestCard proposal={proposal} />
}
