import {
  AlertTriangle,
  ArrowLeftRight,
  Bot,
  CalendarClock,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  Clock,
  CloudOff,
  Copy,
  GitPullRequest,
  Info,
  KeyRound,
  Loader2,
  MessageCircleQuestion,
  RefreshCw,
  ShieldAlert,
  UserPlus,
  X,
} from 'lucide-react'
import { useId, useState, type ComponentProps, type ReactNode } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { formatNumber, getLocale, t, tPlural } from '@/i18n'
import '@/i18n/en/webActivity'
import '@/i18n/en/webGithub'
import '@/i18n/en/webPagesOverview'
import '@/i18n/en/webSetup'
import { markActivityRead } from '@/lib/activity-sync'
import { composeAskAnswer, type AskQuestion } from '@/lib/ask-questions'
import type { AttentionItem, AttentionKind } from '@/lib/attention-inbox'
import { copyWithFallback } from '@/lib/clipboard'
import { controlPath } from '@/lib/control-base'
import { gate, requireConnection, type Gate } from '@/lib/disabled-reason'
import { heldLabel, heldLine, ticketLabel, ticketLine, ticketPath } from '@/lib/github/waiting'
import { waitingGlyph } from '@/lib/github/words'
import { dismissIssue } from '@/lib/integrity-alerts'
import { loadMcpSignIn, startMcpSignIn } from '@/lib/mcp-sign-in'
import type { PairingRequest } from '@/lib/pairing-requests'
import { loadPairingRequests, resolvePairingRequest } from '@/lib/pairing-sync'
import { usePendingQuestions } from '@/lib/pending-questions'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import {
  useDismissedIssues,
  type IssueAction,
  type RuntimeIssue,
  type SettingsTarget,
} from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useAttentionInbox } from '@/lib/useAttentionInbox'
import { cn } from '@/lib/utils'
import type { HeldChanges } from '@/lib/waiting-tickets'
import { loadWaitingTickets } from '@/lib/waiting-tickets-sync'
import { approvalCommand, approvalMonitor, permissionSourceHint } from '@/services/approval-monitor'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { PageHeader } from '@/web/components/ui/page-header'
import { StaleBadge } from '@/web/components/ui/states'
import { useCountUp } from '@/web/components/ui/use-count-up'
import { sendOnce } from '@/web/features/chat/send'
import { TicketName, TO_TICKET } from '@/web/features/github/waiting'
import {
  IconTile,
  PAGE_CLASS,
  usePresence,
  type OverviewTone,
  type Presence,
} from '@/web/features/home/overview-ui'
import { useMask } from '@/web/features/trading/safety'
import { approvalLine, approvalTitle } from '@/web/features/trading/approval-words'
import { TradeApprovalCard } from '@/web/features/trading/TradeApprovalCard'
import { ApprovalCard } from '@/web/shell/ApprovalTray'
import { answerRow } from '@/web/shell/answer-press'
import { SetupProposalCard } from '@/web/features/setup/SetupProposalCard'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { StatusGlyph, activityStateLabel, type ActivityState } from '@/views/activity/StatusGlyph'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import '@/web/styles/page-inbox.css'

// Inbox: everything waiting on the operator (useAttentionInbox), triaged by
// kind. Each group (Approvals, Questions, Issues) is one card of compact rows
// that expand in place; the first row of a group starts open, so the newest
// decision is one click away. Approvals with the same command are grouped and
// every occurrence keeps its own decisions; `ask_user` questions are answered
// by sending the composed answer as the session's next message; channel
// pairing requests are approved or denied (after a confirmation) in place;
// runtime issues carry their own actions (an MCP server waiting for a
// sign-in offers Sign in). GitHub tickets are dealt with on the GitHub page, so
// their rows are links. A resolved row fades out.

/** Platform names for the pairing channel types (product names: not translated). */
const PAIRING_PLATFORMS: Record<string, string> = {
  telegram: 'Telegram',
  discord: 'Discord',
  slack: 'Slack',
  msteams: 'MS Teams',
}

/** Where a scheduled run's job is shown: the Automations page, with that job open. */
export function automationJobPath(jobId: string | undefined): string {
  return jobId ? `/automations?job=${encodeURIComponent(jobId)}` : '/automations'
}

/** Where a runtime issue's "Open settings" lands; null when there is no such page. */
function settingsPath(target: SettingsTarget | undefined): string | null {
  switch (target) {
    case 'connection':
      return '/settings/gateway'
    case 'providers':
      return '/settings/models'
    case 'channels':
      return '/settings/channels'
    default:
      // The web console cannot drive the engine updater.
      return null
  }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

/** When the item started waiting, as a wall-clock time: no timer needed. */
function Since({ at }: { at: number | null }) {
  if (at === null) return null
  const time = new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
    new Date(at),
  )
  return (
    <span className="hidden items-center gap-1 text-small whitespace-nowrap text-text-muted tabular-nums sm:inline-flex">
      <Clock className="size-3.5" aria-hidden />
      {t('webPagesOverview.inboxSince', { time })}
    </span>
  )
}

const GROUPS: readonly {
  kind: AttentionKind
  title: () => string
  hint: () => string
  icon: ReactNode
  tone: OverviewTone
}[] = [
  {
    kind: 'approval',
    title: () => t('webPagesOverview.inboxApprovals'),
    hint: () => t('webPagesOverview.inboxGroupApprovalsHint'),
    icon: <ShieldAlert />,
    tone: 'warn',
  },
  {
    kind: 'trade',
    title: () => t('webPagesOverview.inboxTrades'),
    hint: () => t('webPagesOverview.inboxGroupTradesHint'),
    icon: <ArrowLeftRight />,
    tone: 'warn',
  },
  {
    kind: 'setup',
    title: () => t('webSetup.inboxTitle'),
    hint: () => t('webSetup.inboxHint'),
    icon: <ClipboardCheck />,
    tone: 'warn',
  },
  {
    kind: 'pairing',
    title: () => t('webActivity.pairingGroup'),
    hint: () => t('webActivity.pairingGroupHint'),
    icon: <UserPlus />,
    tone: 'warn',
  },
  {
    kind: 'question',
    title: () => t('webPagesOverview.inboxQuestions'),
    hint: () => t('webPagesOverview.inboxGroupQuestionsHint'),
    icon: <MessageCircleQuestion />,
    tone: 'info',
  },
  {
    kind: 'github',
    title: () => t('webGithub.title'),
    hint: () => t('webGithub.waitingGroupHint'),
    icon: <GitPullRequest />,
    tone: 'warn',
  },
  {
    kind: 'child',
    title: () => t('webActivity.childGroup'),
    hint: () => t('webActivity.childGroupHint'),
    icon: <Bot />,
    tone: 'ok',
  },
  {
    kind: 'cron',
    title: () => t('webActivity.cronGroup'),
    hint: () => t('webActivity.cronGroupHint'),
    icon: <CalendarClock />,
    tone: 'danger',
  },
  {
    kind: 'issue',
    title: () => t('webPagesOverview.inboxIssues'),
    hint: () => t('webPagesOverview.inboxGroupIssuesHint'),
    icon: <AlertTriangle />,
    tone: 'danger',
  },
]

/** What a row shows of its item: icon, title, a one-line preview and since when it waits. */
function RowHead({
  item,
  title,
  icon,
  kind,
  tone,
  preview,
  previewMono = false,
  titleMono = false,
  state,
}: {
  item: AttentionItem
  /** In place of the item's own title. */
  title?: ReactNode
  icon: ReactNode
  kind: string
  tone: OverviewTone
  preview?: string
  previewMono?: boolean
  titleMono?: boolean
  /** The shared state glyph beside the title (views/activity/StatusGlyph.tsx). */
  state?: ActivityState
}) {
  return (
    <>
      <IconTile tone={tone}>{icon}</IconTile>
      <span className="min-w-0 flex-1">
        <span className="flex min-w-0 items-center gap-2">
          {state ? (
            <StatusGlyph
              state={state}
              label={activityStateLabel(state)}
              title={activityStateLabel(state)}
            />
          ) : null}
          <span
            className={cn(
              'truncate font-medium',
              titleMono && 'font-mono text-[0.8125rem] tracking-tight',
            )}
          >
            {title ?? item.title}
          </span>
          <Badge tone={tone} className="hidden shrink-0 sm:inline-flex">
            {kind}
          </Badge>
          {item.sessions.length > 1 ? (
            <Badge className="shrink-0">
              {tPlural('webPagesOverview.inboxSeenIn', item.sessions.length)}
            </Badge>
          ) : null}
        </span>
        {preview ? (
          <span
            className={cn(
              'ib-preview mt-0.5 block truncate text-small text-text-muted',
              previewMono && 'font-mono',
            )}
          >
            {preview}
          </span>
        ) : null}
      </span>
      <Since at={item.createdAt} />
    </>
  )
}

const ROW_HEAD =
  'ib-row-head target flex w-full min-w-0 items-center gap-3 px-4 py-3 text-left sm:px-5'

/**
 * One waiting item as a compact row. The row's head toggles its body, which
 * holds the decision. The body stays mounted while folded, so a half-written
 * answer survives folding.
 */
function ItemRow({
  open,
  onToggle,
  children,
  ...head
}: ComponentProps<typeof RowHead> & {
  open: boolean
  onToggle: () => void
  children: ReactNode
}) {
  const { item, kind, tone } = head
  const bodyId = useId()
  return (
    <article
      aria-label={t('webPagesOverview.inboxItemLabel', { kind, title: item.title })}
      data-kind={item.kind}
      data-ov-tone={tone}
      data-open={open || undefined}
      className="ib-row"
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={onToggle}
        className={ROW_HEAD}
      >
        <RowHead {...head} />
        <ChevronDown aria-hidden className="ib-chevron size-4 shrink-0 text-text-muted" />
      </button>
      <div id={bodyId} className="collapsible" data-open={open}>
        <div>
          <div className="flex min-w-0 flex-col gap-3 px-4 pb-4 sm:pr-5 sm:pl-[4.25rem]">
            {children}
          </div>
        </div>
      </div>
    </article>
  )
}

/** Changes that wait for the owner's setup: one row for all of them, and the page says the rest. */
function HeldItem({ item, held }: { item: AttentionItem; held: HeldChanges }) {
  const kind = t('webGithub.title')
  const title = heldLabel(held)
  return (
    <article
      aria-label={t('webPagesOverview.inboxItemLabel', { kind, title })}
      data-kind={item.kind}
      data-ov-tone="warn"
      className="ib-row"
    >
      <Link to="/github" className={ROW_HEAD}>
        <RowHead
          item={item}
          title={title}
          icon={<GitPullRequest />}
          kind={kind}
          tone="warn"
          state="needs_you"
          preview={heldLine(held)}
        />
        <ChevronRight aria-hidden className="size-4 shrink-0 text-text-muted" />
      </Link>
    </article>
  )
}

/** A GitHub ticket: the row itself leads to where the owner deals with it. */
function TicketItem({ item, ticket }: { item: AttentionItem; ticket: WorkTicket }) {
  const kind = t('webGithub.title')
  const state = waitingGlyph(ticket)
  const tone = state === 'failed' ? 'danger' : 'warn'
  return (
    <article
      aria-label={t('webPagesOverview.inboxItemLabel', { kind, title: ticketLabel(ticket) })}
      data-kind={item.kind}
      data-ov-tone={tone}
      className="ib-row"
    >
      <Link to={ticketPath(ticket)} state={TO_TICKET} className={ROW_HEAD}>
        <RowHead
          item={item}
          title={<TicketName ticket={ticket} />}
          icon={<GitPullRequest />}
          kind={kind}
          tone={tone}
          state={state}
          preview={ticketLine(ticket)}
        />
        <ChevronRight aria-hidden className="size-4 shrink-0 text-text-muted" />
      </Link>
    </article>
  )
}

interface RowProps {
  item: AttentionItem
  open: boolean
  onToggle: () => void
}

/** Copies a command to the clipboard and says whether it worked. */
function CopyCommand({ command, label }: { command: string; label: string }) {
  return (
    <Button
      size="icon-sm"
      variant="ghost"
      aria-label={label}
      title={label}
      onClick={() =>
        void copyWithFallback(command)
          .then(() => toast.success(t('webPagesOverview.inboxCopied')))
          .catch(() => toast.error(t('webPagesOverview.inboxCopyFailed')))
      }
    >
      <Copy />
    </Button>
  )
}

function ApprovalItem({
  item,
  highlight,
  open,
  onToggle,
}: RowProps & { highlight: string | null }) {
  const namespace = item.approval?.namespace || 'exec'
  const command = item.approval ? approvalCommand(item.approval) : ''
  // Each occurrence names its agent and copies its command (ApprovalCard).
  return (
    <ItemRow
      item={item}
      icon={<ShieldAlert />}
      kind={t('webPagesOverview.inboxKindApproval', { namespace })}
      tone="warn"
      state="needs_you"
      titleMono
      preview={command || item.detail}
      previewMono={Boolean(command)}
      open={open}
      onToggle={onToggle}
    >
      <ul role="list" className="req-inline">
        {item.members.map((member) =>
          member.approval ? (
            <ApprovalCard
              key={member.id}
              item={member.approval}
              highlighted={member.approval.id === highlight}
            />
          ) : null,
        )}
      </ul>
      <Link
        to="/settings/approvals"
        className="target inline-flex items-center self-start text-small text-accent underline-offset-2 hover:underline"
      >
        {t('webPagesOverview.inboxApprovalSettings')}
      </Link>
    </ItemRow>
  )
}

function TradeItem({ item, open, onToggle }: RowProps) {
  const mask = useMask()
  const trade = item.trade
  if (!trade) return null
  return (
    <ItemRow
      item={{ ...item, title: approvalTitle(trade) }}
      icon={<ArrowLeftRight />}
      kind={t('webPagesOverview.inboxKindTrade')}
      tone="warn"
      state="needs_you"
      preview={approvalLine(trade, mask)}
      open={open}
      onToggle={onToggle}
    >
      <ul role="list" className="req-inline">
        <TradeApprovalCard approval={trade} showSession />
      </ul>
    </ItemRow>
  )
}

function SetupItem({ item, open, onToggle }: RowProps) {
  const proposal = item.setup
  if (!proposal) return null
  return (
    <ItemRow
      // The row's title is ours, not the agent's words: those stay inside the card.
      item={{ ...item, title: t('webSetup.inboxRowTitle', { agent: proposal.requester.agentId }) }}
      icon={<ClipboardCheck />}
      kind={t('webSetup.inboxKind')}
      tone="warn"
      state="needs_you"
      open={open}
      onToggle={onToggle}
    >
      <SetupProposalCard proposal={proposal} context="inbox" />
    </ItemRow>
  )
}

/**
 * Someone asking to message a pairing channel. Approve lets them in at once;
 * Deny asks first, since the sender has to write again to get a new request.
 * The sender's name is their own text: shown as data, never markup.
 */
function PairingItem({
  item,
  request,
  answer,
  open,
  onToggle,
}: RowProps & { request: PairingRequest; answer: Gate }) {
  const rpc = useRpc()
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const name = item.title
  const platform = PAIRING_PLATFORMS[request.channelType] ?? t('webActivity.pairingPlatformOther')
  const expires =
    request.expiresAt !== null
      ? new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
          new Date(request.expiresAt),
        )
      : null

  const decide = async (approved: boolean) => {
    if (busy) return
    setBusy(approved ? 'approve' : 'deny')
    setError(null)
    try {
      await resolvePairingRequest(rpc, request, approved)
      toast.success(
        approved
          ? t('webActivity.pairingApproved', { name, channel: request.channel })
          : t('webActivity.pairingDenied', { name }),
      )
    } catch (e) {
      setError(t('webActivity.pairingFailed', { message: errorText(e) }))
    } finally {
      setBusy(null)
      setConfirming(false)
    }
  }

  return (
    <ItemRow
      item={item}
      icon={<UserPlus />}
      kind={t('webActivity.pairingKind', { platform })}
      tone="warn"
      state="needs_you"
      preview={t('webActivity.pairingPreview', { channel: request.channel })}
      open={open}
      onToggle={onToggle}
    >
      <p className="text-pretty break-words text-text-muted">
        {t('webActivity.pairingBody', { name, channel: request.channel })}
      </p>
      <p className="flex flex-wrap gap-x-3 gap-y-1 text-small text-text-muted">
        <span className="font-mono">
          {t('webActivity.pairingSender', { id: request.senderId })}
        </span>
        {request.displayName && request.displayName !== name ? (
          <span>{request.displayName}</span>
        ) : null}
        {expires ? <span>{t('webActivity.pairingExpires', { time: expires })}</span> : null}
      </p>
      {error ? (
        <p role="alert" className="text-small text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {/* Without a box of its own: only these two are answers (shell/answer-press.ts). */}
        <div ref={answerRow} className="contents">
          <Button
            size="sm"
            variant="primary"
            disabled={answer.disabled || busy !== null}
            onClick={() => void decide(true)}
          >
            {busy === 'approve' ? <Loader2 className="animate-spin" /> : <Check />}
            {t('webActivity.pairingApprove')}
          </Button>
          <Button
            size="sm"
            variant="danger-soft"
            disabled={answer.disabled || busy !== null}
            onClick={() => setConfirming(true)}
          >
            <X />
            {t('webActivity.pairingDeny')}
          </Button>
        </div>
        {answer.reason ? <span className="text-small text-text-muted">{answer.reason}</span> : null}
        <Link
          to="/settings/channels"
          className="target inline-flex items-center text-small text-accent underline-offset-2 hover:underline"
        >
          {t('webActivity.pairingSettings')}
        </Link>
      </div>
      <AlertDialog
        open={confirming}
        onOpenChange={(next) => !next && !busy && setConfirming(false)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('webActivity.pairingDenyTitle', { name })}</AlertDialogTitle>
            <AlertDialogDescription>
              {t('webActivity.pairingDenyBody', { channel: request.channel })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy !== null}>
              {t('webActivity.pairingCancel')}
            </AlertDialogCancel>
            <AlertDialogAction
              destructive
              disabled={busy !== null}
              onClick={(e) => {
                e.preventDefault()
                void decide(false)
              }}
            >
              {busy === 'deny' ? <Loader2 className="animate-spin" /> : null}
              {t('webActivity.pairingDenyConfirm')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </ItemRow>
  )
}

function QuestionItem({ item, answer, open, onToggle }: RowProps & { answer: Gate }) {
  const rpc = useRpc()
  const questions: AskQuestion[] = item.questions ?? []
  const [picks, setPicks] = useState<string[][]>(() => questions.map(() => []))
  const [freeText, setFreeText] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const composed = composeAskAnswer(questions, picks, freeText)
  const sessions = item.members.map((m) => m.sessionKey).filter((k): k is string => !!k)

  const toggle = (qi: number, label: string, multi: boolean) =>
    setPicks((prev) =>
      prev.map((chosen, i) => {
        if (i !== qi) return chosen
        if (chosen.includes(label)) return chosen.filter((l) => l !== label)
        return multi ? [...chosen, label] : [label]
      }),
    )

  // The answer is the session's next user message (ask_user ends the turn).
  const send = async () => {
    if (!composed || sending || answer.disabled || sessions.length === 0) return
    setSending(true)
    setError(null)
    const permission = permissionSourceHint()
    try {
      for (const sessionKey of sessions) {
        const params: Record<string, unknown> = { message: composed, sessionKey }
        if (permission) params._source = permission
        const outcome = await sendOnce(rpc, 'chat.send', params)
        if (outcome.status !== 'sent') throw outcome.error
        usePendingQuestions.getState().clearSession(sessionKey)
      }
    } catch (e) {
      setError(t('webPagesOverview.inboxSendFailed', { message: errorText(e) }))
    } finally {
      setSending(false)
    }
  }

  const sendDisabled = answer.disabled || sending || !composed
  return (
    <ItemRow
      item={item}
      icon={<MessageCircleQuestion />}
      kind={t('webPagesOverview.inboxKindQuestion')}
      tone="info"
      state="needs_you"
      preview={sessions.length === 1 ? sessions[0] : undefined}
      previewMono
      open={open}
      onToggle={onToggle}
    >
      {questions.map((q, qi) => (
        <fieldset key={`${qi}:${q.question}`} className="flex flex-col gap-1.5">
          <legend className="mb-1.5 font-medium">{q.question}</legend>
          <div className="flex flex-wrap gap-1.5">
            {q.options.map((opt) => {
              const on = picks[qi]?.includes(opt.label) ?? false
              return (
                <Button
                  key={opt.label}
                  size="sm"
                  variant="outline"
                  className={cn(
                    'rounded-full',
                    on && 'border-accent/50 bg-accent-tint text-accent hover:bg-accent-tint',
                  )}
                  aria-pressed={on}
                  title={opt.description}
                  disabled={answer.disabled || sending}
                  onClick={() => toggle(qi, opt.label, q.multiSelect)}
                >
                  {opt.label}
                </Button>
              )
            })}
          </div>
        </fieldset>
      ))}
      <label className="flex flex-col gap-1">
        <span className="text-small text-text-muted">{t('webPagesOverview.inboxFreeText')}</span>
        <Input
          type="text"
          value={freeText}
          disabled={answer.disabled || sending}
          placeholder={t('webPagesOverview.inboxFreeTextPlaceholder')}
          onChange={(e) => setFreeText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              void send()
            }
          }}
          className="sm:max-w-md"
        />
      </label>
      {error ? (
        <p role="alert" className="text-small text-danger">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" size="sm" disabled={sendDisabled} onClick={() => void send()}>
          {sending
            ? t('webPagesOverview.inboxSending')
            : sessions.length > 1
              ? tPlural('webPagesOverview.inboxSendToMany', sessions.length)
              : t('webPagesOverview.inboxSend')}
        </Button>
        {answer.reason ? <span className="text-small text-text-muted">{answer.reason}</span> : null}
        <span className="flex min-w-0 flex-wrap gap-2">
          {sessions.map((key) => (
            <Link
              key={key}
              to={sessionKeyToPath(key)}
              title={t('webPagesOverview.inboxOpenSession', { session: key })}
              className="target inline-flex max-w-full items-center font-mono text-small text-accent underline-offset-2 hover:underline"
            >
              <span className="truncate">{key}</span>
            </Link>
          ))}
        </span>
      </div>
    </ItemRow>
  )
}

function IssueItem({
  item,
  issue,
  answer,
  open,
  onToggle,
}: RowProps & { issue: RuntimeIssue; answer: Gate }) {
  const rpc = useRpc()
  const navigate = useNavigate()
  const retry = useRuntimeSignals((s) => s.retry)
  const [stepsOpen, setStepsOpen] = useState(false)
  const [signingIn, setSigningIn] = useState(false)

  const signIn = async (server: string) => {
    if (signingIn) return
    setSigningIn(true)
    try {
      const outcome = await startMcpSignIn(
        rpc,
        server,
        `${window.location.origin}${controlPath('/mcp/oauth/callback')}`,
      )
      if (outcome === 'connected') toast.success(t('webActivity.mcpSignedIn', { name: server }))
    } catch (e) {
      toast.error(t('webActivity.mcpSignInFailed', { message: errorText(e) }))
    } finally {
      setSigningIn(false)
    }
  }

  const run = (action: IssueAction) => {
    switch (action.kind) {
      case 'mcp_sign_in':
        if (action.server) void signIn(action.server)
        return
      case 'retry_connection':
        retry()
        return
      case 'open_fix_steps':
        if (issue.fixSteps.length > 0) setStepsOpen((v) => !v)
        else void navigate('/settings/health')
        return
      case 'open_settings': {
        const path = settingsPath(action.settings)
        if (path) void navigate(path)
        return
      }
      case 'open_trading':
        void navigate('/trading')
        return
      case 'dismiss':
        dismissIssue(issue)
        return
      default:
        // restart_gateway is only offered to a host that can run it.
        return
    }
  }

  // Only the actions this console can carry out are offered.
  const actions = issue.actions.filter(
    (a) =>
      a.kind !== 'restart_gateway' &&
      (a.kind !== 'open_settings' || settingsPath(a.settings) !== null),
  )
  const error = issue.severity === 'error'
  return (
    <ItemRow
      item={item}
      icon={<AlertTriangle />}
      kind={
        error ? t('webPagesOverview.inboxKindIssueError') : t('webPagesOverview.inboxKindIssueWarn')
      }
      tone={error ? 'danger' : 'warn'}
      preview={issue.detail}
      open={open}
      onToggle={onToggle}
    >
      {issue.detail ? <p className="text-text-muted break-words">{issue.detail}</p> : null}
      {issue.findingId ? (
        <code className="self-start rounded-sm bg-surface-2 px-1.5 py-0.5 font-mono text-small text-text-muted">
          {issue.findingId}
        </code>
      ) : null}
      {stepsOpen && issue.fixSteps.length > 0 ? (
        <ol
          aria-label={t('webPagesOverview.inboxFixSteps')}
          className="anim-fade-in flex flex-col gap-3 rounded-control border border-border bg-surface-inset p-3 shadow-inset"
        >
          {issue.fixSteps.map((step, i) => (
            <li key={`${i}:${step.label ?? ''}`} className="flex gap-2.5">
              <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-surface-3 text-small font-medium tabular-nums">
                {formatNumber(i + 1)}
              </span>
              <div className="min-w-0 flex-1">
                {step.label ? <p className="font-medium">{step.label}</p> : null}
                {step.command ? (
                  <div className="mt-1 flex max-w-full items-center gap-1 rounded-control border border-border bg-surface-1 pl-3">
                    <code
                      tabIndex={0}
                      className="block min-w-0 flex-1 overflow-x-auto py-1 font-mono text-small whitespace-pre"
                    >
                      {step.command}
                    </code>
                    <CopyCommand
                      command={step.command}
                      label={t('webPagesOverview.inboxCopyStep', { step: i + 1 })}
                    />
                  </div>
                ) : null}
                {step.detail ? <p className="text-small text-text-muted">{step.detail}</p> : null}
              </div>
            </li>
          ))}
        </ol>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {actions.map((a) =>
          a.kind === 'mcp_sign_in' ? (
            <Button
              key={a.kind}
              size="sm"
              variant="primary"
              disabled={answer.disabled || signingIn}
              onClick={() => run(a)}
            >
              {signingIn ? <Loader2 className="animate-spin" /> : <KeyRound />}
              {a.label}
            </Button>
          ) : (
            <Button
              key={a.kind}
              size="sm"
              variant={a.kind === 'dismiss' ? 'ghost' : 'outline'}
              aria-expanded={
                a.kind === 'open_fix_steps' && issue.fixSteps.length > 0 ? stepsOpen : undefined
              }
              onClick={() => run(a)}
            >
              {a.label}
            </Button>
          ),
        )}
        {issue.kind === 'mcp_auth' ? (
          <Link
            to="/settings/mcp"
            className="target inline-flex items-center text-small text-accent underline-offset-2 hover:underline"
          >
            {t('webActivity.mcpSettings')}
          </Link>
        ) : null}
        {issue.fixSteps.length > 0 ? (
          <Link
            to="/settings/health"
            className="target inline-flex items-center text-small text-accent underline-offset-2 hover:underline"
          >
            {t('webPagesOverview.inboxOpenHealth')}
          </Link>
        ) : null}
      </div>
    </ItemRow>
  )
}

/** A count that rises on arrival and on change. */
/**
 * An ended subagent / coding-agent run, or a scheduled run that failed or was
 * held back: read rather than answered. The preview is the agent's own text
 * (its last reply, the run's error), shown as plain text under a label that
 * says so. "Mark read" clears it for every client.
 */
function ActivityRowItem({ item, open, onToggle }: RowProps) {
  const rpc = useRpc()
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const activity = item.activity
  if (!activity) return null
  const child = activity.kind === 'child'
  const state: ActivityState =
    activity.state === 'failed' ? 'failed' : activity.state === 'done' ? 'done' : 'idle'
  const kind = child
    ? state === 'failed'
      ? t('webActivity.childFailed')
      : t('webActivity.childDone')
    : activity.status === 'deferred'
      ? t('webActivity.cronDeferred')
      : t('webActivity.cronFailed')
  const markRead = async () => {
    if (busy) return
    setBusy(true)
    try {
      await markActivityRead(rpc, [activity.id])
    } catch (e) {
      toast.error(t('webActivity.markReadFailed', { message: errorText(e) }))
    } finally {
      setBusy(false)
    }
  }
  const open_ = (key: string | null | undefined) => {
    if (key) navigate(sessionKeyToPath(key))
  }
  return (
    <ItemRow
      item={item}
      icon={child ? <Bot /> : <CalendarClock />}
      kind={kind}
      tone={state === 'failed' ? 'danger' : state === 'done' ? 'ok' : 'warn'}
      state={state}
      preview={activity.preview}
      open={open}
      onToggle={onToggle}
    >
      <figure className="flex min-w-0 flex-col gap-1">
        <figcaption className="text-small text-text-muted">
          {child ? t('webActivity.lastReply') : t('webActivity.agentText')}
        </figcaption>
        <p className="max-h-40 overflow-auto rounded-control border border-border bg-surface-1/60 px-3 py-2 text-small break-words whitespace-pre-wrap">
          {activity.preview || t('webActivity.noReply')}
        </p>
      </figure>
      <div className="flex flex-wrap items-center gap-2">
        {activity.sessionKey ? (
          <Button size="sm" onClick={() => open_(activity.sessionKey)}>
            {t('webActivity.openSession')}
          </Button>
        ) : null}
        {!child && (activity.jobId || !activity.sessionKey) ? (
          <Button
            size="sm"
            variant="outline"
            onClick={() => navigate(automationJobPath(activity.jobId))}
          >
            {activity.jobId ? t('webActivity.openJob') : t('webActivity.openJobs')}
          </Button>
        ) : null}
        {child && activity.parentKey ? (
          <Button size="sm" variant="outline" onClick={() => open_(activity.parentKey)}>
            {t('webActivity.openParent')}
          </Button>
        ) : null}
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void markRead()}>
          <CheckCheck aria-hidden />
          {t('webActivity.markRead')}
        </Button>
      </div>
    </ItemRow>
  )
}

function Counted({ value }: { value: number }) {
  return <>{formatNumber(useCountUp(value))}</>
}

/**
 * "All caught up": a check that draws itself in a ring, on the canvas (no
 * box). Offline, the page cannot know, and says so with a dashed ring.
 */
function ZeroState({
  live,
  rechecking,
  onRecheck,
}: {
  live: boolean
  rechecking: boolean
  onRecheck: () => void
}) {
  return (
    <section
      aria-label={
        live ? t('webPagesOverview.inboxCaughtUp') : t('webPagesOverview.inboxEmptyUnknown')
      }
      className="anim-fade-in flex flex-col items-center gap-5 px-4 pt-10 pb-6 text-center sm:pt-16"
    >
      {live ? (
        <span aria-hidden className="ib-done">
          <svg viewBox="0 0 120 120">
            <circle className="ib-done-halo" cx="60" cy="60" r="56" />
            <circle className="ib-done-ring" cx="60" cy="60" r="44" pathLength={100} />
            <path className="ib-done-check" d="M42 61.5 L54.5 74 L79 48" pathLength={100} />
          </svg>
        </span>
      ) : (
        <span aria-hidden className="ib-done" data-offline>
          <svg viewBox="0 0 120 120">
            <circle className="ib-done-dashed" cx="60" cy="60" r="44" />
          </svg>
          <CloudOff className="ib-done-icon" />
        </span>
      )}
      <div className="flex max-w-md flex-col items-center gap-2">
        <h2 className="text-[1.75rem] leading-tight font-semibold tracking-[-0.025em]">
          {live ? t('webPagesOverview.inboxCaughtUp') : t('webPagesOverview.inboxEmptyUnknown')}
        </h2>
        <p className="text-pretty text-text-muted">
          {live
            ? t('webPagesOverview.inboxCaughtUpHint')
            : t('webPagesOverview.inboxEmptyUnknownHint')}
        </p>
      </div>
      {live ? (
        <ul
          role="list"
          aria-label={t('webPagesOverview.inboxEmptyHint')}
          className="flex flex-wrap justify-center gap-2"
        >
          {GROUPS.map((group) => (
            <li
              key={group.kind}
              className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-1/60 py-1 pr-3 pl-2 text-small text-text-muted"
            >
              <span aria-hidden className="flex [&_svg]:size-3.5">
                {group.icon}
              </span>
              {group.title()}
              <span className="text-text tabular-nums">{formatNumber(0)}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <Button variant="outline" disabled={rechecking} onClick={onRecheck}>
        <RefreshCw className={rechecking ? 'animate-spin' : undefined} aria-hidden />
        {t('webPagesOverview.inboxRecheck')}
      </Button>
    </section>
  )
}

/**
 * A group of the Inbox: one that comes later fades in as a whole, and a row that comes to
 * it after that by itself. It fades out with its last row.
 */
function GroupPresence({
  entries,
  children,
}: {
  entries: Presence<AttentionItem>[]
  children: (isLate: (item: AttentionItem) => boolean) => ReactNode
}) {
  const [late] = useState(() => entries.every((e) => e.late))
  const [first] = useState(() => new Set(entries.map((e) => e.item.id)))
  const leaving = entries.every((e) => e.leaving)
  return (
    <div
      className={cn('ib-presence', leaving ? 'anim-leave' : late && 'anim-fade-in')}
      aria-hidden={leaving || undefined}
      inert={leaving}
    >
      {children((item) => !first.has(item.id))}
    </div>
  )
}

export function InboxPage() {
  const { items, issues, more } = useAttentionInbox()
  const rpc = useRpc()
  // A push notification opens /inbox?approval=<id>: that request is brought into view.
  const [params] = useSearchParams()
  const highlight = params.get('approval')
  const connection = useDisplayedConnection()
  const everConnected = useRuntimeSignals((s) => s.everConnected)
  const refresh = useRuntimeSignals((s) => s.refresh)
  const dismissed = useDismissedIssues((s) => s.ids)
  const restoreAll = useDismissedIssues((s) => s.restoreAll)
  const [rechecking, setRechecking] = useState(false)
  // Rows the operator opened or closed; the rest follow the default (the
  // first row of each group, and the row a notification points at, open).
  const [toggled, setToggled] = useState<Record<string, boolean>>({})
  const answer = gate(requireConnection(connection))
  const live = connection === 'connected'

  const recheck = async () => {
    if (rechecking) return
    setRechecking(true)
    try {
      refresh()
      await Promise.all([
        approvalMonitor.pollNow(),
        loadPairingRequests(rpc),
        loadMcpSignIn(rpc),
        loadWaitingTickets(rpc),
      ])
    } finally {
      setRechecking(false)
    }
  }

  const waiting = items.reduce((n, i) => n + i.members.length, 0)
  const readable = items.filter((i) => i.activity).length
  const markAllRead = async () => {
    try {
      await markActivityRead(rpc, 'all')
    } catch (e) {
      toast.error(t('webActivity.markReadFailed', { message: errorText(e) }))
    }
  }
  const hiddenIssues = issues.filter((i) => dismissed.includes(i.id)).length
  const { entries, done } = usePresence(items, (item) => item.id)
  const groups = GROUPS.map((group) => ({
    ...group,
    entries: entries.filter((e) => e.item.kind === group.kind),
  })).filter((group) => group.entries.length > 0)

  const isOpen = (entry: Presence<AttentionItem>, index: number): boolean => {
    const id = entry.item.id
    if (id in toggled) return toggled[id]!
    if (highlight && entry.item.members.some((m) => m.approval?.id === highlight)) return true
    return index === 0
  }

  const renderItem = (item: AttentionItem, open: boolean) => {
    const onToggle = () => setToggled((prev) => ({ ...prev, [item.id]: !open }))
    if (item.kind === 'approval')
      return <ApprovalItem item={item} highlight={highlight} open={open} onToggle={onToggle} />
    if (item.kind === 'trade') return <TradeItem item={item} open={open} onToggle={onToggle} />
    if (item.kind === 'setup') return <SetupItem item={item} open={open} onToggle={onToggle} />
    if (item.kind === 'pairing' && item.pairing)
      return (
        <PairingItem
          item={item}
          request={item.pairing}
          answer={answer}
          open={open}
          onToggle={onToggle}
        />
      )
    if (item.kind === 'question')
      return <QuestionItem item={item} answer={answer} open={open} onToggle={onToggle} />
    if (item.held) return <HeldItem item={item} held={item.held} />
    if (item.ticket) return <TicketItem item={item} ticket={item.ticket} />
    if (item.activity) return <ActivityRowItem item={item} open={open} onToggle={onToggle} />
    if (item.issue)
      return (
        <IssueItem item={item} issue={item.issue} answer={answer} open={open} onToggle={onToggle} />
      )
    return null
  }

  return (
    <div className={PAGE_CLASS}>
      <PageHeader
        title={t('webPagesOverview.inboxTitle')}
        badge={
          !live && everConnected ? (
            <StaleBadge />
          ) : waiting > 0 ? (
            <Badge tone="warn" dot className="anim-fade-in">
              {more
                ? t('webPagesOverview.inboxWaitingAtLeast', { count: waiting })
                : tPlural('webPagesOverview.inboxWaiting', waiting)}
            </Badge>
          ) : null
        }
        description={t('webPagesOverview.inboxSubtitle')}
        actions={
          entries.length > 0 ? (
            <div className="flex flex-wrap gap-2">
              {readable > 0 ? (
                <Button variant="outline" onClick={() => void markAllRead()}>
                  <CheckCheck aria-hidden />
                  {t('webActivity.markAllRead')}
                </Button>
              ) : null}
              <Button variant="outline" disabled={rechecking} onClick={() => void recheck()}>
                <RefreshCw className={rechecking ? 'animate-spin' : undefined} aria-hidden />
                {t('webPagesOverview.inboxRecheck')}
              </Button>
            </div>
          ) : null
        }
      />

      {entries.length === 0 ? (
        <ZeroState live={live} rechecking={rechecking} onRecheck={() => void recheck()} />
      ) : (
        <section aria-label={t('webPagesOverview.inboxList')} className="-mb-7 flex flex-col">
          {groups.map((group) => {
            const count = group.entries
              .filter((e) => !e.leaving)
              .reduce((n, e) => n + e.item.members.length, 0)
            return (
              <GroupPresence key={group.kind} entries={group.entries}>
                {(isLate) => (
                  <section
                    aria-labelledby={`inbox-group-${group.kind}`}
                    className="flex flex-col gap-2.5 pb-7"
                    data-ov-tone={group.tone}
                  >
                    <header className="flex min-w-0 items-center gap-2.5 px-1">
                      <span aria-hidden className="ib-group-dot" />
                      <h2
                        id={`inbox-group-${group.kind}`}
                        className="flex items-center gap-2 text-section"
                      >
                        {group.title()}
                        <span className="ib-count tabular-nums">
                          {more && group.kind === 'github' ? (
                            <>
                              <span className="sr-only">
                                {t('webPagesOverview.countAtLeast', { count })}
                              </span>
                              <span aria-hidden>
                                <Counted value={count} />+
                              </span>
                            </>
                          ) : (
                            <Counted value={count} />
                          )}
                        </span>
                      </h2>
                      <p className="ml-auto hidden truncate text-small text-text-muted sm:block">
                        {group.hint()}
                      </p>
                    </header>
                    <div className="ib-list">
                      {group.entries.map((entry, i) => {
                        const { item, leaving } = entry
                        return (
                          // One wrapper per row: one that comes later fades in, and a
                          // resolved one fades where it stands before it is gone.
                          <div
                            key={item.id}
                            className={cn(
                              'ib-presence',
                              leaving ? 'anim-leave' : isLate(item) && 'anim-fade-in',
                            )}
                            aria-hidden={leaving || undefined}
                            inert={leaving}
                            onAnimationEnd={(e) => {
                              if (leaving && e.target === e.currentTarget) done(item.id)
                            }}
                          >
                            {/* One that leaves keeps its place and stays as open as it was: the
                              next one opens when it is gone, so what is below moves once. */}
                            <div>{renderItem(item, isOpen(entry, i))}</div>
                          </div>
                        )
                      })}
                    </div>
                  </section>
                )}
              </GroupPresence>
            )
          })}
        </section>
      )}

      <footer className="mt-auto flex flex-col gap-1 pt-2 text-small text-text-muted">
        <p className="flex items-start gap-1.5">
          <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {t('webPagesOverview.inboxQuestionsGap')}
        </p>
        {hiddenIssues > 0 ? (
          <p>
            {tPlural('webPagesOverview.inboxDismissed', hiddenIssues)}{' '}
            <Button variant="link" size="sm" className="h-auto px-0" onClick={restoreAll}>
              {t('webPagesOverview.inboxRestore')}
            </Button>
          </p>
        ) : null}
      </footer>
    </div>
  )
}
