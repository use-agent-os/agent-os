import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock,
  Hourglass,
  Lock,
  Pencil,
  RefreshCw,
  RotateCw,
  ShieldAlert,
  XCircle,
} from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { useRpc } from '@/app/providers'
import { getLocale, t, tPlural } from '@/i18n'
import '@/i18n/en/webSetup'
import {
  decidedByChannel,
  diffEntries,
  editTarget,
  hasSensitiveLines,
  formatCountdown,
  isEmojiAvatar,
  operationLines,
  proposalView,
  rawDiff,
  riskNotes,
  URGENT_MS,
  type DiffEntry,
  type ProposalState,
  type TeamRole,
} from '@/lib/setup-proposals'
import type { SetupProposal } from '@/lib/setup-proposals-store'
import {
  approveProposal,
  denyProposal,
  loadCodeChannels,
  mintApprovalCode,
  restartGatewaySafely,
  rpcErrorCode,
  type ApprovalCode,
  type CodeChannel,
} from '@/lib/setup-sync'
import { copyWithFallback } from '@/lib/clipboard'
import { useNow } from '@/lib/useNow'
import { cn } from '@/lib/utils'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { sendOnce } from '@/web/features/chat/send'
import { SubagentAvatar } from '@/web/features/chat/panels/session/SubagentAvatar'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { useSteady } from '@/web/motion/Steady'
import { answerRow } from '@/web/shell/answer-press'
import '@/web/styles/setup-proposal.css'
import { UnlockApprovalsButton, useUnlock } from './unlock'

const STATUS_TONE: Record<ProposalState, 'warn' | 'ok' | 'danger' | 'neutral' | 'info'> = {
  pending: 'warn',
  approved: 'info',
  applied: 'ok',
  denied: 'neutral',
  expired: 'neutral',
  failed: 'danger',
  stale: 'warn',
}

function statusLabel(state: ProposalState): string {
  switch (state) {
    case 'pending':
      return t('webSetup.statusPending')
    case 'approved':
      return t('webSetup.statusApproved')
    case 'applied':
      return t('webSetup.statusApplied')
    case 'denied':
      return t('webSetup.statusDenied')
    case 'expired':
      return t('webSetup.statusExpired')
    case 'failed':
      return t('webSetup.statusFailed')
    case 'stale':
      return t('webSetup.statusStale')
  }
}

function opLabel(op: string): string {
  switch (op) {
    case 'agent.create':
      return t('webSetup.opAgentCreate')
    case 'team.create':
      return t('webSetup.opTeamCreate')
    case 'binding.add':
      return t('webSetup.opBindingAdd')
    case 'binding.remove':
      return t('webSetup.opBindingRemove')
    case 'agent.set':
      return t('webSetup.opAgentSet')
    case 'session_access.set':
      return t('webSetup.opSessionAccessSet')
    case 'agent.persona.set':
      return t('webSetup.opPersonaSet')
    case 'revert':
      return t('webSetup.opRevert')
    default:
      return t('webSetup.opUnknown')
  }
}

function sectionLabel(section: string): string {
  switch (section) {
    case 'agents':
      return t('webSetup.sectionAgents')
    case 'bindings':
      return t('webSetup.sectionBindings')
    case 'session_access':
      return t('webSetup.sectionSessionAccess')
    default:
      return t('webSetup.sectionOther')
  }
}

function clock(ms: number): string {
  return new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
    new Date(ms),
  )
}

/** The decision's refusal as a sentence the operator can act on. */
function refusalText(error: unknown): string {
  switch (rpcErrorCode(error)) {
    case 'setup.hash_mismatch':
      return t('webSetup.errHash')
    case 'setup.expired':
      return t('webSetup.errExpired')
    case 'setup.already_decided':
      return t('webSetup.errAlreadyDecided')
    case 'setup.operator_required':
      return t('webSetup.errOperator')
    case 'setup.console_required':
      return t('webSetup.errConsole')
    case 'setup.no_approvers':
      return t('webSetup.errNoApprovers')
    case 'setup.approver_required':
      return t('webSetup.errApprover')
    case 'setup.code_limit':
      return t('webSetup.errCodeLimit')
    case 'setup.stale_revision':
      return t('webSetup.errStale')
    case 'setup.doctor_error':
      return t('webSetup.errDoctor')
    default:
      return t('webSetup.decisionFailed', {
        message: error instanceof Error ? error.message : String(error),
      })
  }
}

/** A new entry with many fields starts folded (its header says what it is); a change or removal is open. */
const FOLD_ABOVE = 6

export function DiffView({ entry, pinOpen }: { entry: DiffEntry; pinOpen: boolean }) {
  const kind =
    entry.kind === 'added'
      ? t('webSetup.diffNew')
      : entry.kind === 'removed'
        ? t('webSetup.diffRemoved')
        : t('webSetup.diffChanged')
  return (
    <details
      className="sp-diff"
      data-kind={entry.kind}
      // Approve is enabled: a block that sets tools, skills, a workspace, a model or an
      // allow-list is never folded away, whatever its size.
      open={
        (pinOpen && hasSensitiveLines(entry)) ||
        entry.kind !== 'added' ||
        entry.lines.length <= FOLD_ABOVE
      }
    >
      <summary className="sp-diff-head">
        <ChevronRight aria-hidden className="sp-diff-chevron size-3.5" />
        <span className="sp-diff-section">{sectionLabel(entry.section)}</span>
        {entry.subject ? <code className="sp-diff-subject">{entry.subject}</code> : null}
        <Badge tone={entry.kind === 'removed' ? 'danger' : entry.kind === 'added' ? 'ok' : 'info'}>
          {kind}
        </Badge>
        <span className="sp-diff-count">{tPlural('webSetup.diffFields', entry.lines.length)}</span>
      </summary>
      <ul role="list" className="sp-diff-lines">
        {entry.lines.map((line) => (
          <li key={line.key} data-mark={line.mark}>
            {line.mark === 'change' ? (
              <>
                <span className="sp-diff-row" data-side="before">
                  <span className="sp-sign" aria-label={t('webSetup.diffBefore')}>
                    −
                  </span>
                  <span className="sp-key">{line.key}</span>
                  <span className="sp-val">{line.before}</span>
                </span>
                <span className="sp-diff-row" data-side="after">
                  <span className="sp-sign" aria-label={t('webSetup.diffAfter')}>
                    +
                  </span>
                  <span className="sp-key">{line.key}</span>
                  <span className="sp-val">{line.after}</span>
                </span>
              </>
            ) : (
              <span className="sp-diff-row" data-side={line.mark === 'remove' ? 'before' : 'after'}>
                <span
                  className="sp-sign"
                  aria-label={
                    line.mark === 'remove'
                      ? t('webSetup.diffRemovedMark')
                      : t('webSetup.diffAddedMark')
                  }
                >
                  {line.mark === 'remove' ? '−' : line.mark === 'add' ? '+' : ' '}
                </span>
                <span className="sp-key">{line.key}</span>
                <span className="sp-val">{line.before ?? line.after}</span>
              </span>
            )}
          </li>
        ))}
      </ul>
    </details>
  )
}

/** Agent-written seed-file text: folded, shown in full as plain text when opened. */
function SeedText({ label, text }: { label: string; text: string }) {
  return (
    <details className="sp-seed">
      <summary>{label}</summary>
      <p className="sp-seed-text">{text}</p>
    </details>
  )
}

/** A custom team's roles, coordinator first. Avatars are text: a URL is never loaded. */
function RoleList({ roles }: { roles: TeamRole[] }) {
  return (
    <ul role="list" className="sp-roles" aria-label={t('webSetup.rolesLabel')}>
      {roles.map((role, index) => (
        <li key={`${role.id}-${index}`} className="sp-role" data-lead={role.lead || undefined}>
          {role.avatar && isEmojiAvatar(role.avatar) ? (
            <span className="sp-role-emoji" aria-hidden>
              {role.avatar}
            </span>
          ) : (
            <SubagentAvatar seed={role.id} size={24} />
          )}
          <div className="sp-role-body">
            <p className="sp-role-head">
              <strong>{role.name}</strong> <code>{role.id}</code>
              {role.lead ? (
                <Badge tone="info" title={t('webSetup.roleLeadHint')}>
                  {t('webSetup.roleLead')}
                </Badge>
              ) : null}
            </p>
            {role.description ? (
              <p className="text-small text-text-muted">{role.description}</p>
            ) : null}
            {role.model || role.skills || (role.avatar && !isEmojiAvatar(role.avatar)) ? (
              <span className="sp-op-fields">
                {role.model ? (
                  <span className="sp-chip">
                    <span className="sp-chip-key">{t('webSetup.roleModel')}</span> {role.model}
                  </span>
                ) : null}
                {role.skills ? (
                  <span className="sp-chip">
                    <span className="sp-chip-key">{t('webSetup.roleSkills')}</span>{' '}
                    {role.skills.join(', ')}
                  </span>
                ) : null}
                {role.avatar && !isEmojiAvatar(role.avatar) ? (
                  <span className="sp-chip">
                    <span className="sp-chip-key">{t('webSetup.roleAvatar')}</span> {role.avatar}
                  </span>
                ) : null}
              </span>
            ) : null}
            {role.persona ? (
              <SeedText label={t('webSetup.rolePersona')} text={role.persona} />
            ) : null}
            {role.instructions ? (
              <SeedText label={t('webSetup.roleInstructions')} text={role.instructions} />
            ) : null}
          </div>
        </li>
      ))}
    </ul>
  )
}

function Actions({ proposal, editable }: { proposal: SetupProposal; editable: boolean }) {
  const rpc = useRpc()
  const navigate = useNavigate()
  const { state: unlock } = useUnlock()
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null)
  const [denying, setDenying] = useState(false)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const reasonId = useId()
  const proved = unlock === 'proved'
  const target = editTarget(proposal)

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
    <div className="sp-actions">
      {proposal.requiresConsole ? (
        <div className="sp-console-only" role="note">
          <ShieldAlert aria-hidden className="size-4 shrink-0" />
          <div className="min-w-0">
            <p className="font-medium">{t('webSetup.consoleOnlyTitle')}</p>
            <p className="text-small text-text-muted">{t('webSetup.consoleOnlyBody')}</p>
          </div>
        </div>
      ) : null}
      {!proved ? (
        <div className="sp-locked" role="note">
          <Lock aria-hidden className="size-4 shrink-0" />
          <div className="min-w-0 flex-1">
            <p className="font-medium">{t('webSetup.lockedTitle')}</p>
            <p className="text-small text-text-muted">{t('webSetup.lockedBody')}</p>
          </div>
          <UnlockApprovalsButton />
        </div>
      ) : null}

      {denying ? (
        <div className="sp-deny">
          <label htmlFor={reasonId} className="text-small text-text-muted">
            {t('webSetup.denyReasonLabel')}
          </label>
          <Input
            id={reasonId}
            value={reason}
            maxLength={300}
            onChange={(e) => setReason(e.target.value)}
            autoFocus
          />
          <div ref={answerRow} className="flex flex-wrap gap-2">
            <Button variant="danger" disabled={busy !== null} onClick={() => void run('deny')}>
              {t('webSetup.denyConfirm')}
            </Button>
            <Button variant="ghost" disabled={busy !== null} onClick={() => setDenying(false)}>
              {t('webSetup.cancel')}
            </Button>
          </div>
        </div>
      ) : (
        <div ref={answerRow} className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            disabled={!proved || busy !== null}
            onClick={() => void run('approve')}
          >
            {busy === 'approve' ? t('webSetup.approving') : t('webSetup.approve')}
          </Button>
          <Button
            variant="outline"
            disabled={!proved || busy !== null}
            onClick={() => setDenying(true)}
          >
            {t('webSetup.deny')}
          </Button>
          {target && editable ? (
            <Button
              variant="ghost"
              disabled={!proved}
              title={proved ? t('webSetup.editHint') : t('webSetup.editLocked')}
              onClick={() =>
                navigate(`/settings/agents?proposal=${encodeURIComponent(proposal.id)}`)
              }
            >
              <Pencil aria-hidden />
              {proved ? t('webSetup.edit') : t('webSetup.editLocked')}
            </Button>
          ) : null}
        </div>
      )}
      {error ? (
        <p role="alert" className="sp-error">
          {error}
        </p>
      ) : null}
      {proved && !proposal.requiresConsole ? <CodeCard proposal={proposal} /> : null}
    </div>
  )
}

/**
 * Email approvers have no buttons: the operator mints a one-time code here and
 * the approver sends `/approve-setup <id> <code>` from their address. The code
 * is shown once, kept in this component only, and gone when it is closed.
 */
function CodeCard({ proposal }: { proposal: SetupProposal }) {
  const rpc = useRpc()
  const [channels, setChannels] = useState<CodeChannel[] | null>(null)
  const [channel, setChannel] = useState('')
  const [approver, setApprover] = useState('')
  const [code, setCode] = useState<ApprovalCode | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const now = useNow(1000, code !== null, code?.expiresAt)
  const id = useId()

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

  const current = channels?.find((c) => c.channel === channel)
  const approvers = current?.approvers ?? []
  const chosen = approver && approvers.includes(approver) ? approver : (approvers[0] ?? '')
  if (!channels || channels.length === 0) return null

  const get = async () => {
    setBusy(true)
    setError(null)
    try {
      setCode(await mintApprovalCode(rpc, proposal.id, channel, chosen))
    } catch (e) {
      setError(rpcErrorCode(e) ? refusalText(e) : t('webSetup.codeFailed', { message: String(e) }))
    } finally {
      setBusy(false)
    }
  }

  const left = code ? Math.max(0, code.expiresAt - now) : 0
  return (
    <section className="sp-code" aria-labelledby={`${id}-t`}>
      <h4 id={`${id}-t`} className="sp-h">
        {t('webSetup.codeTitle')}
      </h4>
      <p className="text-small text-text-muted">{t('webSetup.codeBody', { id: proposal.id })}</p>
      {code && left > 0 ? (
        <div className="sp-code-shown">
          <code className="sp-code-value" data-testid="approval-code">
            {code.code}
          </code>
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              void copyWithFallback(code.command).then(() => {
                setCopied(true)
              })
            }
          >
            {copied ? t('webSetup.codeCopied') : t('webSetup.codeCopy')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setCode(null)
              setCopied(false)
            }}
          >
            {t('webSetup.codeDone')}
          </Button>
          <p className="text-small text-text-muted w-full">
            {t('webSetup.codeShownOnce')}{' '}
            {t('webSetup.codeExpires', {
              time: formatCountdown(left),
              approver: code.approver,
              channel: code.channel,
              attempts: code.attempts,
            })}
          </p>
        </div>
      ) : (
        <div className="flex flex-wrap items-end gap-2">
          {channels.length > 1 ? (
            <label className="sp-code-field">
              <span className="text-small text-text-muted">{t('webSetup.codeChannel')}</span>
              <select
                className="field"
                value={channel}
                onChange={(e) => setChannel(e.target.value)}
              >
                {channels.map((c) => (
                  <option key={c.channel}>{c.channel}</option>
                ))}
              </select>
            </label>
          ) : null}
          {approvers.length > 1 ? (
            <label className="sp-code-field">
              <span className="text-small text-text-muted">{t('webSetup.codeApprover')}</span>
              <select
                className="field"
                value={chosen}
                onChange={(e) => setApprover(e.target.value)}
              >
                {approvers.map((a) => (
                  <option key={a}>{a}</option>
                ))}
              </select>
            </label>
          ) : null}
          <Button variant="outline" disabled={busy || !chosen} onClick={() => void get()}>
            {busy ? t('webSetup.codeGetting') : t('webSetup.codeGet')}
          </Button>
        </div>
      )}
      {error ? (
        <p role="alert" className="sp-error">
          {error}
        </p>
      ) : null}
    </section>
  )
}

/** The gateway has to restart before an applied change takes effect: say so, and offer it. */
export function RestartBanner({ sessionKey }: { sessionKey: string | null }) {
  const rpc = useRpc()
  const [restart, setRestart] = useState<'idle' | 'busy' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)

  const doRestart = async () => {
    setRestart('busy')
    setError(null)
    try {
      await restartGatewaySafely(rpc, sessionKey)
      setRestart('done')
    } catch (e) {
      setRestart('idle')
      setError(t('webSetup.restartFailed', { message: e instanceof Error ? e.message : String(e) }))
    }
  }

  return (
    <>
      <div className="sp-restart" role="status">
        <RotateCw aria-hidden className="size-4 shrink-0 text-warn" />
        <div className="min-w-0 flex-1">
          <p className="font-medium">{t('webSetup.resultRestartTitle')}</p>
          <p className="text-small text-text-muted">{t('webSetup.resultRestartBody')}</p>
        </div>
        <Button
          size="sm"
          variant="primary"
          disabled={restart !== 'idle'}
          onClick={() => void doRestart()}
        >
          {restart === 'busy'
            ? t('webSetup.restarting')
            : restart === 'done'
              ? t('webSetup.restartRequested')
              : t('webSetup.restartNow')}
        </Button>
      </div>
      {error ? (
        <p role="alert" className="sp-error">
          {error}
        </p>
      ) : null}
    </>
  )
}

function Result({
  proposal,
  state,
}: {
  proposal: SetupProposal
  state: ReturnType<typeof proposalView>
}) {
  const rpc = useRpc()
  const [ask, setAsk] = useState<'idle' | 'busy' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)
  const sessionKey = proposal.requester.sessionKey

  const reask = async () => {
    if (!sessionKey) return
    setAsk('busy')
    setError(null)
    const outcome = await sendOnce(rpc, 'chat.send', {
      sessionKey,
      message: t('webSetup.reproposeMessage', { id: proposal.id }),
    })
    if (outcome.status === 'sent') setAsk('done')
    else {
      setAsk('idle')
      const cause = outcome.error
      setError(
        t('webSetup.reproposeFailed', {
          message: cause instanceof Error ? cause.message : String(cause),
        }),
      )
    }
  }

  const channelDecision = decidedByChannel(proposal)
  const retryable = state.state === 'stale' || state.state === 'expired'
  return (
    <div className="sp-result" data-state={state.state}>
      {channelDecision ? (
        <p className="sp-decided-by" data-testid="decided-by">
          {t(
            channelDecision.viaCode
              ? 'webSetup.decidedByChannelCode'
              : state.state === 'denied'
                ? 'webSetup.deniedByChannel'
                : 'webSetup.decidedByChannel',
            { sender: channelDecision.sender ?? '?', channel: channelDecision.channel ?? '?' },
          )}
        </p>
      ) : null}
      {state.state === 'applied' ? (
        <p className="sp-result-line">
          <CheckCircle2 aria-hidden className="size-4 text-ok" />
          <span>
            <strong>{t('webSetup.resultApplied')}.</strong> {t('webSetup.resultAppliedBody')}
          </span>
        </p>
      ) : null}
      {state.restartRequired ? <RestartBanner sessionKey={sessionKey} /> : null}
      {state.state === 'denied' ? (
        <p className="sp-result-line">
          <Ban aria-hidden className="size-4 text-text-muted" />
          <span>
            <strong>{t('webSetup.resultDenied')}.</strong>{' '}
            {state.reason ? t('webSetup.resultDeniedReason', { reason: state.reason }) : ''}
          </span>
        </p>
      ) : null}
      {state.state === 'failed' ? (
        <p className="sp-result-line">
          <XCircle aria-hidden className="size-4 text-danger" />
          <span>
            <strong>{t('webSetup.resultFailed')}.</strong>{' '}
            {t('webSetup.resultFailedBody', { reason: state.reason ?? '' })}
          </span>
        </p>
      ) : null}
      {state.state === 'expired' ? (
        <p className="sp-result-line">
          <Hourglass aria-hidden className="size-4 text-text-muted" />
          <span>{t('webSetup.resultExpired')}</span>
        </p>
      ) : null}
      {state.state === 'stale' ? (
        <p className="sp-result-line">
          <AlertTriangle aria-hidden className="size-4 text-warn" />
          <span>
            <strong>{t('webSetup.resultStaleTitle')}.</strong> {t('webSetup.resultStaleBody')}
          </span>
        </p>
      ) : null}
      {retryable && sessionKey ? (
        <Button
          size="sm"
          variant="outline"
          disabled={ask !== 'idle'}
          onClick={() => void reask()}
          className="self-start"
        >
          <RefreshCw aria-hidden />
          {ask === 'busy'
            ? t('webSetup.reproposing')
            : ask === 'done'
              ? t('webSetup.reproposeSent')
              : t('webSetup.repropose')}
        </Button>
      ) : null}
      {error ? (
        <p role="alert" className="sp-error">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/**
 * A setup request an agent filed: what it says, what it would change, and the
 * operator's decision. The agent's summary is untrusted text, set apart and
 * never rendered as markup; the diff and the risks come from the gateway.
 */
export function SetupProposalCard({
  proposal,
  context = 'chat',
}: {
  proposal: SetupProposal
  context?: 'chat' | 'inbox'
}) {
  const titleId = useId()
  const now = useNow(1000, proposal.status === 'pending', proposal.expiresAt)
  const view = proposalView(proposal, now)
  const entries = diffEntries(proposal.changes)
  const risks = riskNotes(proposal)
  const sessionKey = proposal.requester.sessionKey
  const urgent = view.state === 'pending' && view.remainingMs < URGENT_MS
  const status = statusLabel(view.state)
  useSteady(view.state === 'pending')

  return (
    <article
      className={cn('sp-card', context === 'inbox' && 'sp-card-flat')}
      data-state={view.state}
      aria-labelledby={titleId}
      tabIndex={-1}
      data-unlock-place={proposal.id}
    >
      <header className="sp-head">
        <span className="sp-icon" aria-hidden>
          <ClipboardCheck />
        </span>
        <div className="min-w-0 flex-1">
          <h3 id={titleId} className="sp-title">
            {t('webSetup.cardTitle')}
            <span className="sr-only">{`: ${status}`}</span>
          </h3>
          <p className="sp-requester">
            <SubagentAvatar seed={proposal.requester.agentId} size={18} />
            <span>
              {t('webSetup.requestedBy')} <strong>{proposal.requester.agentId}</strong>
              {sessionKey && context === 'inbox' ? (
                <>
                  {' '}
                  <Link className="sp-link" to={sessionKeyToPath(sessionKey)}>
                    {t('webSetup.openChat')}
                  </Link>
                </>
              ) : null}
            </span>
          </p>
        </div>
        <div className="sp-meta">
          <Badge tone={STATUS_TONE[view.state]} dot={view.state === 'pending'} aria-hidden>
            {status}
          </Badge>
          {view.state === 'pending' ? (
            <span
              className="sp-countdown"
              data-urgent={urgent || undefined}
              title={t('webSetup.expiresAt', { time: clock(proposal.expiresAt) })}
            >
              <Clock aria-hidden className="size-3.5" />
              <span aria-hidden>{formatCountdown(view.remainingMs)}</span>
              <span className="sr-only">
                {t('webSetup.expiresIn', {
                  time: tPlural(
                    'webSetup.minutes',
                    Math.max(1, Math.ceil(view.remainingMs / 60000)),
                  ),
                })}
              </span>
            </span>
          ) : null}
        </div>
      </header>

      <div className="sp-untrusted" role="group" aria-label={t('webSetup.untrustedLabel')}>
        <p className="sp-untrusted-label">{t('webSetup.untrustedLabel')}</p>
        <p className="sp-untrusted-text">{proposal.summary}</p>
        <p className="sp-untrusted-hint">{t('webSetup.untrustedHint')}</p>
      </div>

      {risks.length > 0 ? (
        <section className="sp-risks" aria-label={t('webSetup.risksTitle')}>
          <h4>
            <AlertTriangle aria-hidden className="size-4" />
            {t('webSetup.risksTitle')}
          </h4>
          <ul role="list">
            {risks.map((risk) => (
              <li key={risk}>{risk}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-label={t('webSetup.operationsTitle')} className="sp-block">
        <h4 className="sp-h">{t('webSetup.operationsTitle')}</h4>
        <ol role="list" className="sp-ops">
          {operationLines(proposal.operations, proposal.changes).map((op, i) => (
            <li key={`${op.op}:${i}`}>
              <span className="sp-op">{opLabel(op.op)}</span>
              <span className="sp-op-fields">
                {op.fields.map((f) => (
                  <span
                    key={f.key}
                    className="sp-chip"
                    data-unwritten={f.written ? undefined : true}
                    title={f.written ? undefined : t('webSetup.notWrittenHint')}
                  >
                    <span className="sp-chip-key">{f.key}</span> {f.value}
                    {f.written ? null : (
                      <em className="sp-chip-note"> ({t('webSetup.notWritten')})</em>
                    )}
                  </span>
                ))}
              </span>
              {op.roles.length > 0 ? <RoleList roles={op.roles} /> : null}
              {op.texts.map((item) => (
                <SeedText
                  key={item.key}
                  label={t(
                    item.key === 'persona' ? 'webSetup.rolePersona' : 'webSetup.roleInstructions',
                  )}
                  text={item.text}
                />
              ))}
            </li>
          ))}
        </ol>
      </section>

      {proposal.affected.agents.length > 0 || proposal.affected.channels.length > 0 ? (
        <section aria-label={t('webSetup.affectedTitle')} className="sp-block">
          <h4 className="sp-h">{t('webSetup.affectedTitle')}</h4>
          <ul role="list" className="sp-affected">
            {proposal.affected.agents.map((id) => (
              <li key={`a:${id}`}>
                <SubagentAvatar seed={id} size={22} />
                <span>{id}</span>
              </li>
            ))}
            {proposal.affected.channels.map((name) => (
              <li key={`c:${name}`} data-channel>
                <span className="sp-channel" aria-hidden>
                  #
                </span>
                <span>{name}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-label={t('webSetup.changesTitle')} className="sp-block">
        <h4 className="sp-h">{t('webSetup.changesTitle')}</h4>
        {entries.length === 0 ? (
          <p className="text-small text-text-muted">{t('webSetup.noChanges')}</p>
        ) : (
          entries.map((entry) => (
            <DiffView key={entry.path} entry={entry} pinOpen={view.state === 'pending'} />
          ))
        )}
        <details className="sp-raw">
          <summary>{t('webSetup.rawDiff')}</summary>
          <pre tabIndex={0}>{rawDiff(proposal.changes)}</pre>
        </details>
      </section>

      {view.state === 'pending' ? (
        <Actions proposal={proposal} editable />
      ) : (
        <Result proposal={proposal} state={view} />
      )}
    </article>
  )
}
