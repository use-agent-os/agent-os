import { ChevronDown, Copy, HelpCircle, ShieldAlert } from 'lucide-react'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webShell'
import {
  approvalCommand,
  approvalDetail,
  approvalMonitor,
  canAlwaysAllow,
  canBypass,
  DENY_REASON_MAX,
  useApprovals,
  gateWarningOf,
  isOnceOnly,
  type Approval,
  type ApprovalAction,
} from '@/services/approval-monitor'
import {
  harnessAnswerPayload,
  harnessAnswerProblems,
  harnessAskOf,
  initialHarnessAnswers,
  type HarnessAnswers,
} from '@/services/harness-question'
import { copyWithFallback } from '@/lib/clipboard'
import { gate, requireConnection } from '@/lib/disabled-reason'
import { cn } from '@/lib/utils'
import { Button } from '@/web/components/ui/button'
import {
  putStatus,
  refreshUnlock,
  useSameChat,
  useUnlockView,
} from '@/web/features/chat/chat-unlock'
import { HarnessQuestionFields } from './HarnessQuestionFields'
import { useDisplayedConnection } from './use-displayed-connection'
import { answerField, enterAnswers } from './answer-press'
import {
  Decisions,
  RequestCard,
  RequestCommand,
  RequestContext,
  RequestSession,
  inPieces,
  RequestTitle,
  RequestWarning,
  trackScrollEdges,
} from './RequestCard'
import { RequestOrigin } from './RequestOrigin'
import {
  askedBy,
  askedFor,
  callerClaims,
  commandContext,
  requestSentence,
  viaRpc,
} from './request-words'
import { pathToSessionKey } from './session-url'
import { usePhone } from './use-media-query'

/** Whether an approval belongs to (or is visible from) the open session. */
export function approvalTargetsSession(item: Approval, sessionKey: string | null): boolean {
  if (!sessionKey) return false
  if (item.sessionKey === sessionKey) return true
  return (item.audienceSessionKeys ?? []).includes(sessionKey)
}

/** A request's kind when it names no tool (an identifier, not copy). */
const EXEC = 'exec'

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * One pending approval with its decisions. `highlighted` marks the request a
 * deep link points at (a push notification's `?approval=<id>`): the card is
 * scrolled into view, focused and outlined.
 */
export function ApprovalCard({
  item,
  highlighted = false,
  className,
}: {
  item: Approval
  highlighted?: boolean
  className?: string
}) {
  const connection = useDisplayedConnection()
  const offline = gate(requireConnection(connection))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Why it is denied, sent with Deny only: the agent reads it in the denied
  // call's result. Plugin installs take no reason.
  const [reasonOpen, setReasonOpen] = useState(false)
  // The tool's own name and the session's key, which the sentence leaves out.
  const [details, setDetails] = useState(false)
  const factsId = useId()
  const reasonId = useId()
  const [reason, setReason] = useState('')
  // A coding agent's question (ACP elicitation): answered with a form, or
  // declined, never allowed "always" or with a reason.
  const ask = useMemo(() => harnessAskOf(item), [item])
  const formId = useId()
  const [answers, setAnswers] = useState<HarnessAnswers>(() =>
    ask?.kind === 'form' ? initialHarnessAnswers(ask.questions) : {},
  )
  const problems = useMemo(
    () => (ask?.kind === 'form' ? harnessAnswerProblems(ask.questions, answers) : {}),
    [ask, answers],
  )
  const answerReady = Object.keys(problems).length === 0
  const canGiveReason = (item.namespace || EXEC) !== 'plugin' && !ask
  const ref = useRef<HTMLLIElement>(null)
  // Once for each request, not at each letter of a reason: whoever asks chooses how long
  // these are.
  const { command, detail, asked, claims, forAgent, context, gateWarning } = useMemo(
    () => ({
      command: approvalCommand(item),
      detail: approvalDetail(item),
      asked: requestSentence(item),
      claims: callerClaims(item),
      forAgent: askedFor(item),
      context: commandContext(item),
      gateWarning: gateWarningOf(item),
    }),
    [item],
  )
  const tool = item.toolName || item.title || item.namespace || EXEC
  const rpc = useRpc()
  const { pathname } = useLocation()
  // On a paired browser's passkey session, a yes can also unlock the chat
  // the prompt came from: offered only while that chat is the one on screen
  // (not a subagent's prompt shown in its parent's chat, nor one in the
  // inbox), is locked and can be unlocked, and only for a command's prompt:
  // the gateway unlocks for no other (a plugin's, an ACP agent's).
  const openKey = (pathname.startsWith('/chat/') && pathToSessionKey(pathname)) || ''
  const onScreen = useSameChat(openKey, item.sessionKey ?? '')
  const chat = useUnlockView(onScreen ? openKey : '')
  const offerUnlock =
    chat !== null &&
    !chat.unlocked &&
    chat.canUnlock &&
    (item.namespace || EXEC) === EXEC &&
    !isOnceOnly(item)

  useEffect(() => {
    if (!highlighted) return
    ref.current?.scrollIntoView({ block: 'center' })
    ref.current?.focus({ preventScroll: true })
  }, [highlighted])

  const decide = async (action: ApprovalAction, payload?: Record<string, unknown>) => {
    setBusy(true)
    setError(null)
    try {
      // Only what one sees: a field that was closed again sends nothing.
      const why = action === 'deny' && reasonOpen ? reason.trim() : ''
      const unlocked = await (payload
        ? approvalMonitor.resolve(item, action, undefined, payload)
        : why
          ? approvalMonitor.resolve(item, action, why)
          : approvalMonitor.resolve(item, action))
      if (unlocked) putStatus(unlocked)
      else if (action === 'unlock' && openKey) void refreshUnlock(rpc, openKey)
    } catch (e) {
      setError(t('webShell.trayFailed', { message: errorMessage(e) }))
    } finally {
      setBusy(false)
    }
  }

  const sendAnswer = () => {
    if (!ask || busy || offline.disabled || !answerReady) return
    void (ask.kind === 'form'
      ? decide('once', harnessAnswerPayload(ask.questions, answers))
      : decide('once'))
  }

  const copy = () =>
    void copyWithFallback(command)
      .then(() => toast.success(t('webShell.trayCopied')))
      .catch(() => toast.error(t('webShell.trayCopyFailed')))

  const sentence = ask
    ? askedBy(ask.agent || t('webShell.questionAgent'), 'webShell.questionFrom')
    : asked

  return (
    <RequestCard
      ref={ref}
      tabIndex={highlighted ? -1 : undefined}
      data-approval-id={item.id}
      data-highlighted={highlighted ? '' : undefined}
      className={className}
      icon={ask ? <HelpCircle /> : undefined}
      title={<RequestTitle {...sentence} />}
      aside={
        <>
          {item.sessionKey && !onScreen ? (
            <RequestSession sessionKey={item.sessionKey} label={t('webShell.trayOpenSession')} />
          ) : null}
          <Button
            size="icon-sm"
            variant="ghost"
            aria-expanded={details}
            aria-controls={factsId}
            aria-label={t('webShell.trayDetails')}
            title={t('webShell.trayDetails')}
            onClick={() => setDetails(!details)}
            className="req-more"
          >
            <ChevronDown />
          </Button>
        </>
      }
    >
      {/* Always there to be heard, seen once asked for. */}
      <p id={factsId} className={details ? 'req-facts' : 'sr-only'}>
        {ask ? null : <span>{inPieces(tool)}</span>}
        {/* What a caller says of itself stands below, as its word. */}
        {item.agent && !ask && !viaRpc(item) ? (
          <span>{t('webShell.trayAgent', { agent: item.agent })}</span>
        ) : null}
        {item.sessionKey && !viaRpc(item) ? (
          <span>{inPieces(t('webShell.traySession', { session: item.sessionKey }))}</span>
        ) : null}
      </p>
      {item.sessionKey && !onScreen && !viaRpc(item) ? (
        <RequestOrigin sessionKey={item.sessionKey} />
      ) : null}
      {claims.map((claim) => (
        <p key={claim} className="req-note">
          {claim}
        </p>
      ))}
      {forAgent ? (
        <p className="req-note">{inPieces(t('webShell.askedFor', { agent: forAgent }))}</p>
      ) : null}
      {ask ? (
        <div className="req-body">
          <HarnessQuestionFields
            formId={formId}
            ask={ask}
            answers={answers}
            problems={problems}
            disabled={busy}
            onChange={setAnswers}
            onSubmit={sendAnswer}
          />
        </div>
      ) : command || detail ? (
        <RequestCommand
          text={command || detail}
          action={
            command ? (
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={t('webShell.trayCopyCommand')}
                title={t('webShell.trayCopyCommand')}
                onClick={copy}
                className="req-copy"
              >
                <Copy />
              </Button>
            ) : null
          }
        />
      ) : null}
      {command && context.length > 0 ? <RequestContext lines={context} /> : null}
      {gateWarning ? <RequestWarning text={gateWarning} /> : null}
      {error ? (
        <p role="alert" className="req-note anim-fade-in text-danger">
          {error}
        </p>
      ) : null}
      {offline.reason ? <p className="req-note">{offline.reason}</p> : null}
      {reasonOpen ? (
        <input
          ref={answerField}
          id={reasonId}
          type="text"
          value={reason}
          maxLength={DENY_REASON_MAX}
          autoFocus
          disabled={busy}
          aria-label={t('webShell.trayDenyReasonLabel')}
          placeholder={t('webShell.trayDenyReasonPlaceholder')}
          onChange={(e) => setReason(e.target.value)}
          onKeyDown={(e) => {
            if (enterAnswers(e) && !busy && !offline.disabled) void decide('deny')
          }}
          className="req-reason"
        />
      ) : null}
      {ask ? (
        <Decisions>
          <Button
            data-act="once"
            variant="primary"
            disabled={busy || offline.disabled || !answerReady}
            onClick={sendAnswer}
          >
            {ask.kind === 'url' ? t('webShell.questionContinue') : t('webShell.questionSend')}
          </Button>
          <Button
            data-act="deny"
            variant="danger-soft"
            disabled={busy || offline.disabled}
            onClick={() => void decide('deny')}
          >
            {t('webShell.questionDecline')}
          </Button>
        </Decisions>
      ) : (
        <Decisions>
          <Button
            data-act="once"
            variant="primary"
            disabled={busy || offline.disabled}
            onClick={() => void decide('once')}
          >
            {t('webShell.trayAllowOnce')}
          </Button>
          {offerUnlock ? (
            <Button
              data-act="unlock"
              variant="secondary"
              disabled={busy || offline.disabled}
              onClick={() => void decide('unlock')}
            >
              {t('webShell.trayAllowUnlock')}
            </Button>
          ) : null}
          {canAlwaysAllow(item) ? (
            <Button
              data-act="always"
              variant="secondary"
              disabled={busy || offline.disabled}
              onClick={() => void decide('always')}
            >
              {t('webShell.trayAlwaysAllow')}
            </Button>
          ) : null}
          {canBypass(item) ? (
            <Button
              data-act="bypass"
              variant="secondary"
              disabled={busy || offline.disabled}
              onClick={() => void decide('bypass')}
            >
              {t('webShell.trayBypass')}
            </Button>
          ) : null}
          {canGiveReason ? (
            <Button
              data-act="reason"
              variant="ghost"
              disabled={busy || offline.disabled}
              aria-expanded={reasonOpen}
              aria-controls={reasonOpen ? reasonId : undefined}
              onClick={() => setReasonOpen(!reasonOpen)}
            >
              {t('webShell.trayDenyAddReason')}
            </Button>
          ) : null}
          <Button
            data-act="deny"
            variant="danger-soft"
            disabled={busy || offline.disabled}
            onClick={() => void decide('deny')}
          >
            {t('webShell.trayDeny')}
          </Button>
        </Decisions>
      )}
    </RequestCard>
  )
}

/**
 * Publishes the tray's height as `--tray-stack` on the root while it is shown,
 * so toasts stack above it rather than on it (shell.css "Floating layers").
 * Module-level so React attaches it once, not on every render.
 */
function publishTrayStack(el: HTMLElement | null) {
  if (!el || typeof ResizeObserver === 'undefined') return
  const root = document.documentElement.style
  const observer = new ResizeObserver(() =>
    root.setProperty('--tray-stack', `${el.offsetHeight}px`),
  )
  observer.observe(el)
  return () => {
    observer.disconnect()
    root.removeProperty('--tray-stack')
  }
}

/**
 * The non-modal approval tray (shell spec "Approval tray"): every pending
 * request whose session is not the open one. It may collapse to a count but
 * never disappears while a request is pending.
 */
export function ApprovalTray() {
  const pending = useApprovals((s) => s.pending)
  const { pathname } = useLocation()
  const openKey = pathname.startsWith('/chat/') ? pathToSessionKey(pathname) : null
  const items = useMemo(
    () => pending.filter((item) => !approvalTargetsSession(item, openKey)),
    [pending, openKey],
  )
  // It starts as a compact pill on phones, and on chat pages at any width:
  // there the open session has its own approval dock, and the expanded tray
  // sat over the newest lines of the transcript. Once the user expands or
  // collapses it, that choice holds across pages. It is never dismissed
  // while a request waits.
  const phone = usePhone()
  const [choice, setChoice] = useState<boolean | null>(null)
  const collapsed = choice ?? (phone || pathname.startsWith('/chat'))
  const [announcement, setAnnouncement] = useState('')
  const seen = useRef(new Set<string>())

  useEffect(() => {
    const fresh = items.filter((item) => !seen.current.has(item.id))
    for (const item of items) seen.current.add(item.id)
    const first = fresh[0]
    if (first) {
      setAnnouncement(
        t('webShell.trayAnnounce', { tool: first.toolName || first.namespace || 'exec' }),
      )
    }
  }, [items])

  if (items.length === 0) {
    return (
      <span role="status" aria-live="polite" className="sr-only">
        {announcement}
      </span>
    )
  }

  const title = tPlural('webShell.trayTitle', items.length)
  const first = items[0]!
  // The same fallback the card uses for a request without a tool name.
  const firstTool = first.toolName || first.title || first.namespace || EXEC
  return (
    <aside
      ref={publishTrayStack}
      aria-label={t('webShell.trayLabel')}
      data-collapsed={collapsed || undefined}
      className={cn(
        'approval-tray fixed z-[calc(var(--z-drawer)-1)] flex flex-col overflow-hidden [view-transition-name:agentos-tray]',
        collapsed
          ? 'w-auto max-w-[calc(100vw-1rem)] rounded-full'
          : 'w-[min(calc(100vw-1rem),var(--tray-width))] rounded-[var(--panel-radius)] max-sm:w-auto',
      )}
    >
      <span role="status" aria-live="polite" className="sr-only">
        {announcement}
      </span>
      <div
        className={cn(
          'flex shrink-0 items-center gap-2.5',
          collapsed ? 'py-1.5 pr-1.5 pl-2' : 'pt-3 pr-2.5 pb-2 pl-3.5',
        )}
      >
        <span
          aria-hidden
          className="relative grid size-7 shrink-0 place-items-center rounded-full bg-warn/15 text-warn"
        >
          <ShieldAlert className="size-4" data-status-icon />
          <span className="absolute -top-0.5 -right-0.5 flex rounded-full bg-surface-1 p-0.5">
            <span data-live className="status-dot motion-status size-1.5" />
          </span>
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold tabular-nums">{title}</h2>
          {collapsed ? null : (
            <p className="truncate text-small text-text-muted">{t('webShell.traySubtitle')}</p>
          )}
        </div>
        {collapsed ? (
          <span className="max-w-40 truncate font-mono text-small text-text-muted max-sm:hidden">
            {firstTool}
          </span>
        ) : null}
        <Button
          size="icon-sm"
          variant="ghost"
          aria-expanded={!collapsed}
          aria-label={collapsed ? t('webShell.trayExpand') : t('webShell.trayCollapse')}
          onClick={() => setChoice(!collapsed)}
          className="text-text-muted hover:text-text"
        >
          <ChevronDown
            className={cn(
              'transition-transform duration-[var(--duration-base)] ease-[var(--ease-out)]',
              collapsed && 'rotate-180',
            )}
          />
        </Button>
      </div>
      {collapsed ? null : (
        <ul ref={trackScrollEdges} role="list" className="req-list anim-fade-in scroll-contained">
          {items.map((item) => (
            <ApprovalCard key={item.id} item={item} className="anim-enter" />
          ))}
        </ul>
      )}
    </aside>
  )
}
