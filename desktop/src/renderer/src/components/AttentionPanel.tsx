import './attention-panel.css'
import { AlertTriangle, CheckCheck, Inbox } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { composeAskAnswer } from '@/lib/ask-questions'
import type { AttentionItem, AttentionMember } from '@/lib/attention-inbox'
import { refreshAttention, useAttentionReads, type AttentionRead } from '@/lib/attention-reads'
import { gate, requireConnection, type Gate } from '@/lib/disabled-reason'
import { dismissIssue } from '@/lib/integrity-alerts'
import { usePendingQuestions } from '@/lib/pending-questions'
import {
  useDismissedIssues,
  type IssueAction,
  type RuntimeIssue,
  type SettingsTarget,
} from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { harnessAskOf } from '@/services/harness-question'
import { useAttentionInbox } from '@/lib/useAttentionInbox'
import { markActivityRead } from '@/lib/activity-sync'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webActivity'
import { StatusGlyph, activityStateLabel, type ActivityState } from '@/views/activity/StatusGlyph'
import { SetupProposalCard } from '~/components/setup/SetupProposalCard'
import {
  approvalMonitor,
  permissionSourceHint,
  type ApprovalAction,
} from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { answerRow } from '@/lib/answer-press'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useGitHubNeeds } from '~/lib/github-needs'
import { useRuntimeHost } from '~/lib/use-runtime-host'
import { useTicketsRead } from '~/lib/use-tickets-read'
import { cn } from '~/lib/utils'
import { useAttentionPanel } from '~/stores/attention'
import { useDeviceAccess } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useSessions } from '~/stores/sessions'
import { useUi } from '~/stores/ui'
import { useGitHubOffered } from '~/views/github/use-github-sync'
import { useNoteKeyboard } from '~/views/github/use-hand-over'
import type { SettingsSection } from '~/views/settings/sections'

/** Where an issue's "Open settings" lands in the desktop's Settings sheet. */
const SETTINGS_FOR: Record<SettingsTarget, SettingsSection> = {
  connection: 'gateway',
  providers: 'providers',
  channels: 'channels',
  updates: 'about',
}

/**
 * The toolbar's "needs you" panel: the desktop's attention inbox. Same list
 * as the web console's Inbox (`useAttentionInbox`: approvals of every
 * namespace, `ask_user` questions, GitHub tickets, typed runtime issues), its
 * own compact popover. All but a ticket is answerable in place, and that is one
 * click away; the desktop can also restart its own gateway, after a confirmation.
 */
export function AttentionPanel() {
  const host = useRuntimeHost()
  const { count, more } = useAttentionInbox(host)
  const said = more ? t('attention.atLeast').replace('{count}', String(count)) : count
  const open = useAttentionPanel((s) => s.open)
  const setOpen = useAttentionPanel((s) => s.setOpen)
  const popId = useId()
  const label = t('attention.button')

  return (
    <div className="attn">
      <Button
        variant={open ? 'secondary' : 'ghost'}
        size="icon"
        aria-label={count > 0 ? `${label} (${said})` : label}
        title={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        onClick={() => setOpen(!open)}
      >
        <span className="relative flex">
          <Inbox className="size-4 text-muted-foreground" strokeWidth={1.75} aria-hidden />
          {count > 0 ? (
            <span className="attn__count" aria-hidden data-testid="attention-count">
              {count > 9 ? '9+' : count}
            </span>
          ) : null}
        </span>
      </Button>
      {open ? <AttentionPopover id={popId} onClose={() => setOpen(false)} /> : null}
    </div>
  )
}

function AttentionPopover({ id, onClose }: { id: string; onClose: () => void }) {
  const host = useRuntimeHost()
  const { items, issues, more } = useAttentionInbox(host)
  const TicketRow = useGitHubNeeds((s) => s.Row)
  const rpcState = useConnection((s) => s.state)
  const dismissed = useDismissedIssues((s) => s.ids)
  const restoreAll = useDismissedIssues((s) => s.restoreAll)
  const ref = useRef<HTMLDivElement>(null)
  const onCloseRef = useRef(onClose)
  const answer = gate(requireConnection(rpcState))
  const hidden = issues.filter((i) => dismissed.includes(i.id)).length
  // What the keyboard was on can go at any time, answered elsewhere. It goes on in the list.
  const { had, handlers } = useNoteKeyboard()
  useEffect(() => {
    if (had.current && document.activeElement === document.body) ref.current?.focus()
  })

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onCloseRef.current()
      }
    }
    const onDown = (e: MouseEvent) => {
      const anchor = ref.current?.parentElement
      if (anchor && !anchor.contains(e.target as Node)) onCloseRef.current()
    }
    document.addEventListener('keydown', onKey, true)
    document.addEventListener('mousedown', onDown)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('mousedown', onDown)
    }
  }, [])

  return (
    <div
      ref={ref}
      id={id}
      className="attn__pop app-no-drag"
      role="dialog"
      aria-label={t('attention.title')}
      tabIndex={-1}
      {...handlers}
    >
      <div className="attn__head">
        <span className="attn__title">{t('attention.title')}</span>
        {items.some((item) => item.activity) ? <MarkAllRead /> : null}
      </div>
      {items.length === 0 ? (
        <EmptyPanel onNavigate={onClose} />
      ) : (
        <ul className="attn__list">
          {items.map((item) => (
            <li key={item.id}>
              {item.kind === 'approval' ? (
                <ApprovalRow item={item} answer={answer} onNavigate={onClose} />
              ) : item.kind === 'setup' && item.setup ? (
                <SetupProposalCard proposal={item.setup} />
              ) : item.kind === 'question' ? (
                <QuestionRow item={item} answer={answer} onNavigate={onClose} />
              ) : item.kind === 'github' && TicketRow ? (
                <TicketRow item={item} onNavigate={onClose} />
              ) : item.activity ? (
                <ActivityRow item={item} onNavigate={onClose} />
              ) : item.issue ? (
                <IssueRow
                  issue={item.issue}
                  canRestart={!!host.canRestartGateway}
                  onNavigate={onClose}
                />
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {items.length > 0 ? <TicketsNote more={more} onNavigate={onClose} /> : null}
      <div className="attn__foot">
        <span>{t('attention.gap')}</span>
        {hidden > 0 ? (
          <button type="button" className="attn__link" onClick={restoreAll}>
            {t('attention.dismissed').replace('{count}', String(hidden))} · {t('attention.restore')}
          </button>
        ) : null}
      </div>
    </div>
  )
}

/**
 * Marks every finished run and failed or held-back scheduled run read, on the
 * gateway (past the ones listed too, up to the list's time). Approvals and
 * questions stay: they leave when answered.
 */
function MarkAllRead() {
  const rpc = useRpc()
  const [busy, setBusy] = useState(false)
  async function markAll() {
    if (busy) return
    setBusy(true)
    try {
      await markActivityRead(rpc, 'all')
    } catch (e) {
      toast.error(
        tShared('webActivity.markReadFailed', {
          message: e instanceof Error ? e.message : String(e),
        }),
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <button
      type="button"
      className="attn__link attn__head-action"
      disabled={busy}
      onClick={() => void markAll()}
    >
      <CheckCheck className="size-3.5" strokeWidth={1.75} aria-hidden />
      {tShared('webActivity.markAllRead')}
    </button>
  )
}

/** Reads the tickets once more, and the way to the page that says what is wrong. */
function TicketsAgain({ onNavigate }: { onNavigate: () => void }) {
  const read = useAttentionReads((s) => (s.held?.failed ? s.held : s.github))
  // Until an answer of any kind takes the place of the one that failed.
  const [asked, setAsked] = useState<AttentionRead | null>(null)
  const busy = !!read && asked === read
  return (
    <span className="attn__buttons">
      <Button
        aria-disabled={busy || undefined}
        onClick={() => {
          if (busy || !read) return
          setAsked(read)
          refreshAttention()
        }}
      >
        {busy ? t('attention.tickets.checking') : t('attention.tryAgain')}
      </Button>
      <GitHubLink onNavigate={onNavigate} />
    </span>
  )
}

function GitHubLink({ onNavigate }: { onNavigate: () => void }) {
  return (
    <Link to="/github" className="attn__link" onClick={onNavigate}>
      {t('attention.tickets.page')}
    </Link>
  )
}

/** Under a list: what is missing from it, or may be. */
function TicketsNote({ more, onNavigate }: { more: boolean; onNavigate: () => void }) {
  const live = useConnection((s) => s.state === 'connected')
  const read = useTicketsRead()
  if (read === 'failed') {
    return (
      <div className="attn__note" data-tickets="failed">
        <span>{t('attention.tickets.failed')}</span>
        <TicketsAgain onNavigate={onNavigate} />
      </div>
    )
  }
  if (live && read === 'pending') {
    return (
      <div className="attn__note" data-tickets="pending">
        {t('attention.tickets.checking')}
      </div>
    )
  }
  if (!more) return null
  return (
    <div className="attn__note" data-tickets="more">
      <span>{t('attention.tickets.more')}</span>
      <GitHubLink onNavigate={onNavigate} />
    </div>
  )
}

/**
 * Empty only means "nothing waits" while the view is live: connected now (the
 * client drops a silent socket within 2.5 tick intervals), not held for pairing,
 * and answered for the GitHub tickets. No clock needed.
 */
function EmptyPanel({ onNavigate }: { onNavigate: () => void }) {
  const live = useConnection((s) => s.state === 'connected')
  const held = useDeviceAccess((s) => s.enroll)
  const read = useTicketsRead()
  const tickets = useGitHubOffered()
  const [title, help]: [MessageKey, MessageKey] = !live
    ? ['attention.empty.unknown', 'attention.empty.unknown.help']
    : held
      ? ['attention.empty.unknown', 'attention.empty.held.help']
      : read === 'failed'
        ? ['attention.empty.unknown', 'attention.empty.tickets.help']
        : read === 'pending'
          ? ['attention.empty.checking', 'attention.empty.checking.help']
          : ['attention.empty', tickets ? 'attention.empty.help.tickets' : 'attention.empty.help']
  return (
    <div className="attn__empty">
      <span className="attn__empty-title">{t(title)}</span>
      <span>{t(help)}</span>
      {!held && read === 'failed' ? <TicketsAgain onNavigate={onNavigate} /> : null}
    </div>
  )
}

/** The reason under a disabled row of buttons (the disabled-with-reason convention). */
function Reason({ gate: g }: { gate: Gate }) {
  if (!g.disabled || !g.reason) return null
  return (
    <p className="attn__reason" data-disabled-reason={g.code ?? ''}>
      {g.reason}
    </p>
  )
}

function SessionButton({
  member,
  onNavigate,
}: {
  member: AttentionMember
  onNavigate: () => void
}) {
  const navigate = useNavigate()
  const { rows } = useSessions()
  if (!member.sessionKey) return <span className="attn__session">{t('attention.noSession')}</span>
  const key = member.sessionKey
  const title = rows.find((r) => r.key === key)?.title || key
  return (
    <button
      type="button"
      className="attn__session attn__link"
      title={key}
      onClick={() => {
        onNavigate()
        void navigate(sessionPath(key))
      }}
    >
      {title}
    </button>
  )
}

function SeenIn({ item }: { item: AttentionItem }) {
  if (item.sessions.length < 2) return null
  return (
    <span className="attn__seen" data-testid="attention-seen-in">
      {t('attention.seenIn').replace('{count}', String(item.sessions.length))}
    </span>
  )
}

function ApprovalRow({
  item,
  answer,
  onNavigate,
}: {
  item: AttentionItem
  answer: Gate
  onNavigate: () => void
}) {
  const [busy, setBusy] = useState<string | null>(null)
  async function resolve(member: AttentionMember, action: ApprovalAction) {
    if (!member.approval || busy) return
    setBusy(member.id)
    try {
      await approvalMonitor.resolve(member.approval, action)
    } catch {
      // resolve() already toasted; the row stays for a retry.
    } finally {
      setBusy(null)
    }
  }
  return (
    <article className="attn__item" data-tone="warn" data-kind="approval" aria-label={item.title}>
      <div className="attn__item-head">
        <StatusGlyph state="needs_you" label={activityStateLabel('needs_you')} />
        <span className="attn__kind">{t('attention.kind.approval')}</span>
        <span className="attn__item-title">{item.title}</span>
        <SeenIn item={item} />
      </div>
      {item.detail ? <pre className="attn__command">{item.detail}</pre> : null}
      {item.members.map((member) => {
        // A coding agent's question is answered with its form, in the
        // approval dialog; approving it here would send no answer.
        const question = member.approval ? harnessAskOf(member.approval) : null
        return (
          <div key={member.id} className="attn__member" data-member-id={member.id}>
            <SessionButton member={member} onNavigate={onNavigate} />
            <div ref={answerRow} className="attn__buttons">
              <Button
                disabled={answer.disabled || busy !== null}
                onClick={() => void resolve(member, 'deny')}
              >
                {question ? t('attention.decline') : t('attention.deny')}
              </Button>
              {question ? null : (
                <Button
                  variant="primary"
                  disabled={answer.disabled || busy !== null}
                  onClick={() => void resolve(member, 'once')}
                >
                  {t('attention.approve')}
                </Button>
              )}
            </div>
          </div>
        )
      })}
      {item.members.some((m) => m.approval && harnessAskOf(m.approval)) ? (
        <p className="attn__reason">{t('attention.answerInDialog')}</p>
      ) : null}
      <Reason gate={answer} />
    </article>
  )
}

/**
 * An ended subagent / coding-agent run, or a scheduled run that failed or was
 * held back (`activity.inbox`): read, not answered. The preview is the
 * agent's own text, shown as plain text. "Mark read" clears it on every client.
 */
function ActivityRow({ item, onNavigate }: { item: AttentionItem; onNavigate: () => void }) {
  const rpc = useRpc()
  const [busy, setBusy] = useState(false)
  const activity = item.activity
  if (!activity) return null
  const child = activity.kind === 'child'
  const state: ActivityState =
    activity.state === 'failed' ? 'failed' : activity.state === 'done' ? 'done' : 'idle'
  const kind = child
    ? tShared(state === 'failed' ? 'webActivity.childFailed' : 'webActivity.childDone')
    : tShared(
        activity.status === 'deferred' ? 'webActivity.cronDeferred' : 'webActivity.cronFailed',
      )
  async function markRead() {
    if (busy || !activity) return
    setBusy(true)
    try {
      await markActivityRead(rpc, [activity.id])
    } catch (e) {
      toast.error(
        tShared('webActivity.markReadFailed', {
          message: e instanceof Error ? e.message : String(e),
        }),
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <article
      className="attn__item"
      data-tone={state === 'failed' ? 'danger' : 'info'}
      data-kind={activity.kind}
      aria-label={item.title}
    >
      <div className="attn__item-head">
        <StatusGlyph
          state={state}
          label={activityStateLabel(state)}
          title={activityStateLabel(state)}
        />
        <span className="attn__kind">{kind}</span>
        <span className="attn__item-title">{item.title}</span>
      </div>
      {activity.preview ? <p className="attn__preview">{activity.preview}</p> : null}
      <div className="attn__member">
        {item.members[0] ? (
          <SessionButton member={item.members[0]} onNavigate={onNavigate} />
        ) : null}
        <div className="attn__buttons">
          <Button disabled={busy} onClick={() => void markRead()}>
            {tShared('webActivity.markRead')}
          </Button>
        </div>
      </div>
    </article>
  )
}

function QuestionRow({
  item,
  answer,
  onNavigate,
}: {
  item: AttentionItem
  answer: Gate
  onNavigate: () => void
}) {
  const rpc = useRpc()
  const questions = item.questions ?? []
  const [selections, setSelections] = useState<string[][]>(() => questions.map(() => []))
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const composed = composeAskAnswer(questions, selections, text)
  const sessions = item.members.map((m) => m.sessionKey).filter((k): k is string => !!k)

  function pick(qIndex: number, label: string, multi: boolean) {
    setSelections((prev) =>
      prev.map((chosen, i) =>
        i !== qIndex
          ? chosen
          : chosen.includes(label)
            ? chosen.filter((l) => l !== label)
            : multi
              ? [...chosen, label]
              : [label],
      ),
    )
  }

  async function send() {
    if (!composed || sending) return
    setSending(true)
    // The session's permission mode, under its public name (`permissionMode`).
    const source = permissionSourceHint()
    try {
      for (const sessionKey of sessions) {
        const params: Record<string, unknown> = { message: composed, sessionKey }
        if (source) params._source = source
        await rpc.call('chat.send', params)
        usePendingQuestions.getState().clearSession(sessionKey)
      }
      toast.success(t('attention.sent'), { id: 'attention-answer', duration: 2000 })
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      toast.error(`${t('attention.sendFailed')}: ${message}`, { id: 'attention-answer-err' })
    } finally {
      setSending(false)
    }
  }

  return (
    <article className="attn__item" data-tone="info" data-kind="question" aria-label={item.title}>
      <div className="attn__item-head">
        <StatusGlyph state="needs_you" label={activityStateLabel('needs_you')} />
        <span className="attn__kind">{t('attention.kind.question')}</span>
        <SeenIn item={item} />
      </div>
      {questions.map((q, qIndex) => (
        <div key={`${qIndex}:${q.question}`} className="attn__question">
          <span className="attn__question-text">{q.question}</span>
          <div className="attn__chips">
            {q.options.map((opt) => {
              const on = selections[qIndex]?.includes(opt.label) ?? false
              return (
                <button
                  key={opt.label}
                  type="button"
                  className={cn('attn__chip', on && 'attn__chip--on')}
                  aria-pressed={on}
                  title={opt.description}
                  disabled={answer.disabled || sending}
                  onClick={() => pick(qIndex, opt.label, q.multiSelect)}
                >
                  {opt.label}
                </button>
              )
            })}
          </div>
        </div>
      ))}
      <div className="attn__reply">
        <input
          className="mac-input"
          value={text}
          placeholder={t('attention.reply')}
          aria-label={t('attention.reply')}
          disabled={answer.disabled || sending}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            // Enter that accepts an input method's word is not the answer yet.
            if (e.nativeEvent.isComposing || e.keyCode === 229) return
            if (e.key === 'Enter') {
              e.preventDefault()
              void send()
            }
          }}
        />
        <Button
          variant="primary"
          disabled={answer.disabled || sending || !composed}
          onClick={() => void send()}
        >
          {sessions.length > 1
            ? t('attention.sendMany').replace('{count}', String(sessions.length))
            : t('attention.send')}
        </Button>
      </div>
      <div className="attn__members">
        {item.members.map((m) => (
          <SessionButton key={m.id} member={m} onNavigate={onNavigate} />
        ))}
      </div>
      <Reason gate={answer} />
    </article>
  )
}

function IssueRow({
  issue,
  canRestart,
  onNavigate,
}: {
  issue: RuntimeIssue
  canRestart: boolean
  onNavigate: () => void
}) {
  const retry = useRuntimeSignals((s) => s.retry)
  const navigate = useNavigate()
  const restart = useGateway((s) => s.restart)
  const restarting = useGateway((s) => s.busy)
  const openSettings = useUi((s) => s.openSettings)
  const [steps, setSteps] = useState(false)
  const [confirming, setConfirming] = useState<IssueAction | null>(null)

  function run(action: IssueAction) {
    switch (action.kind) {
      case 'restart_gateway':
        setConfirming(action)
        return
      case 'retry_connection':
        retry()
        return
      case 'open_fix_steps':
        setSteps((v) => !v)
        return
      case 'open_settings':
        onNavigate()
        openSettings(SETTINGS_FOR[action.settings ?? 'connection'])
        return
      case 'open_trading':
        onNavigate()
        void navigate('/trading')
        return
      case 'dismiss':
        dismissIssue(issue)
    }
  }

  const actions = issue.actions.filter(
    (a) =>
      (a.kind !== 'restart_gateway' || canRestart) &&
      (a.kind !== 'open_fix_steps' || issue.fixSteps.length > 0),
  )

  return (
    <article
      className="attn__item"
      data-tone={issue.severity === 'error' ? 'danger' : 'warn'}
      data-kind="issue"
      data-issue-kind={issue.kind}
      aria-label={issue.title}
    >
      <div className="attn__item-head">
        <AlertTriangle className="size-3.5" strokeWidth={1.75} aria-hidden />
        <span className="attn__kind">{t('attention.kind.issue')}</span>
        <span className="attn__item-title">{issue.title}</span>
      </div>
      {issue.detail ? <p className="attn__detail">{issue.detail}</p> : null}
      {steps ? (
        <ol className="attn__steps" aria-label={t('attention.fixSteps')}>
          {issue.fixSteps.map((step, i) => (
            <li key={`${i}:${step.label ?? ''}`}>
              {step.label ? <span>{step.label}</span> : null}
              {step.command ? <code>{step.command}</code> : null}
              {step.detail ? <span className="attn__step-detail">{step.detail}</span> : null}
            </li>
          ))}
        </ol>
      ) : null}
      {confirming ? (
        <div className="attn__confirm" role="alert">
          <span>{confirming.confirm}</span>
          <div className="attn__buttons">
            <Button onClick={() => setConfirming(null)}>{t('attention.restart.cancel')}</Button>
            <Button
              variant="danger"
              disabled={restarting}
              onClick={() => {
                setConfirming(null)
                toast(t('attention.restarted'), { id: 'attention-restart', duration: 2500 })
                void restart()
              }}
            >
              {t('attention.restart.go')}
            </Button>
          </div>
        </div>
      ) : (
        <div className="attn__buttons attn__buttons--start">
          {actions.map((a) => (
            <Button
              key={a.kind}
              variant={a.kind === 'dismiss' ? 'ghost' : 'secondary'}
              data-action={a.kind}
              aria-expanded={a.kind === 'open_fix_steps' ? steps : undefined}
              onClick={() => run(a)}
            >
              {a.label}
            </Button>
          ))}
        </div>
      )}
    </article>
  )
}
