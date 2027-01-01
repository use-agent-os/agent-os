import './approval-dialog.css'
import { HelpCircle, ShieldAlert } from 'lucide-react'
import { useCallback, useId, useRef, useState, type ReactNode } from 'react'
import { ModalShell } from '@/components/ModalShell'
import {
  gateWarningOf,
  approvalCommand,
  approvalMonitor,
  canAlwaysAllow,
  canBypass,
  DENY_REASON_MAX,
  useApprovals,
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
import { answerRow } from '@/lib/answer-press'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { HarnessQuestionFields } from './HarnessQuestionFields'

/**
 * The desktop's approval prompt. Same queue, same resolve() as the console's
 * ApprovalPrompt (services/approval-monitor is shared logic), but its own
 * markup and CSS: the console's prompt is a `.panel` whose background only
 * exists under the console's `.control-surface` stylesheet, so mounted in the
 * desktop it rendered as bare text and unstyled buttons over the chat.
 *
 * Shaped like an NSAlert: icon, a one-line title naming the tool, the files
 * or command being asked about, and a row of push buttons with the safe
 * choice (Deny) as the default.
 */
export function ApprovalDialog() {
  const pending = useApprovals((s) => s.pending)
  const [busy, setBusy] = useState(false)
  // Why it is denied, sent with Deny only (the agent reads it in the denied
  // call's result). Hidden until asked for, so Deny stays the default button.
  const [reasonOpen, setReasonOpen] = useState(false)
  const [reason, setReason] = useState('')
  // Pin the shown item so a queue reshuffle never swaps the dialog under the
  // user's cursor (same rule as the console's prompt); advance only when the
  // pinned item leaves the queue. Adjusted during render, per React's
  // "state derived from props with memory" pattern.
  const [item, setItem] = useState<Approval | null>(null)
  const [resolvedId, setResolvedId] = useState<string | null>(null)
  // A coding agent's question (ACP elicitation): its answers, reset with the item.
  const [answers, setAnswers] = useState<HarnessAnswers>({})
  const formId = useId()

  if (resolvedId != null && !pending.some((p) => p.id === resolvedId)) {
    setResolvedId(null)
  }
  const stillPending =
    item != null && item.id !== resolvedId && pending.some((p) => p.id === item.id)
  const nextItem = stillPending ? item : (pending.find((p) => p.id !== resolvedId) ?? null)
  if ((nextItem?.id ?? null) !== (item?.id ?? null)) {
    setItem(nextItem)
    setReasonOpen(false)
    setReason('')
    const nextAsk = nextItem ? harnessAskOf(nextItem) : null
    setAnswers(nextAsk?.kind === 'form' ? initialHarnessAnswers(nextAsk.questions) : {})
  }

  if (!item) return null

  const ask = harnessAskOf(item)
  if (ask) {
    const problems = ask.kind === 'form' ? harnessAnswerProblems(ask.questions, answers) : {}
    const ready = Object.keys(problems).length === 0
    const pinned = item
    const answer = async (approve: boolean): Promise<void> => {
      if (busy || (approve && !ready)) return
      setBusy(true)
      try {
        await (approve && ask.kind === 'form'
          ? approvalMonitor.resolve(
              pinned,
              'once',
              undefined,
              harnessAnswerPayload(ask.questions, answers),
            )
          : approvalMonitor.resolve(pinned, approve ? 'once' : 'deny'))
        setResolvedId(pinned.id)
      } catch {
        // resolve() already toasted; keep the item so the user can retry.
      } finally {
        setBusy(false)
      }
    }
    return (
      <ModalShell
        role="alertdialog"
        labelledBy="approval-dialog-title"
        describedBy="approval-dialog-body"
        onClose={() => undefined}
        dismissible={false}
        overlayClassName="approval-dialog__overlay"
        className="approval-dialog"
      >
        <div className="approval-dialog__icon approval-dialog__icon--question" aria-hidden="true">
          <HelpCircle size={28} strokeWidth={1.75} />
        </div>
        <h2 id="approval-dialog-title" className="approval-dialog__title">
          {t('approval.question.title').replace(
            '{agent}',
            ask.agent || t('approval.question.agent'),
          )}
        </h2>
        <div id="approval-dialog-body" className="approval-dialog__body">
          {/* New fields for each question, also when the next has one of the same name. */}
          <HarnessQuestionFields
            key={item.id}
            formId={formId}
            ask={ask}
            answers={answers}
            problems={problems}
            disabled={busy}
            onChange={setAnswers}
            onSubmit={() => void answer(true)}
          />
          {item.sessionKey ? (
            <p className="approval-dialog__meta">
              {t('approval.session')} {item.sessionKey}
            </p>
          ) : null}
        </div>
        {/* Laid out reversed like the approval's row: the answer on the right. */}
        <div className="approval-dialog__buttons">
          <Answers request={item.id}>
            <div ref={answerRow} className="contents">
              <Button variant="primary" disabled={busy || !ready} onClick={() => void answer(true)}>
                {ask.kind === 'url' ? t('approval.question.continue') : t('approval.question.send')}
              </Button>
            </div>
            <Button
              data-deny
              disabled={busy}
              title={t('approval.question.decline.title')}
              onClick={() => void answer(false)}
            >
              {t('approval.question.decline')}
            </Button>
          </Answers>
        </div>
      </ModalShell>
    )
  }

  const toolLabel = item.toolName || item.actionKind || t('approval.fallbackTool')
  const paths = targetPaths(item)
  const command = approvalCommand(item)
  // A patch approval's "command" is a content fingerprint: useless to read,
  // so it is left out once the file list carries the meaning.
  const showCommand = command && !(item.mode === 'patch' && paths.length > 0)

  async function resolve(action: ApprovalAction): Promise<void> {
    if (busy || !item) return
    const resolvingId = item.id
    setBusy(true)
    try {
      const why = action === 'deny' ? reason.trim() : ''
      await (why
        ? approvalMonitor.resolve(item, action, why)
        : approvalMonitor.resolve(item, action))
      setResolvedId(resolvingId)
    } catch {
      // resolve() already toasted; keep the item so the user can retry.
    } finally {
      setBusy(false)
    }
  }

  const callerText =
    item.warningSource === 'caller' && typeof item.warning === 'string' ? item.warning.trim() : ''

  return (
    <ModalShell
      role="alertdialog"
      labelledBy="approval-dialog-title"
      describedBy="approval-dialog-body"
      onClose={() => undefined}
      dismissible={false}
      overlayClassName="approval-dialog__overlay"
      className="approval-dialog"
    >
      <div className="approval-dialog__icon" aria-hidden="true">
        <ShieldAlert size={28} strokeWidth={1.75} />
      </div>
      <h2 id="approval-dialog-title" className="approval-dialog__title">
        {t('approval.title')} <code>{toolLabel}</code>
      </h2>
      <div id="approval-dialog-body" className="approval-dialog__body">
        {paths.length > 0 ? (
          <>
            <p className="approval-dialog__lead">{t('approval.writes')}</p>
            <ul className="approval-dialog__paths">
              {paths.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </>
        ) : null}
        {showCommand ? <pre className="approval-dialog__command">{command}</pre> : null}
        {/* The gate's own warning only (a repository's command, a signing one), never a caller's text. */}
        {gateWarningOf(item) ? (
          <p className="approval-dialog__warning">{gateWarningOf(item)}</p>
        ) : callerText ? (
          // An ACP harness's own words, as data under a fixed label.
          <>
            <p className="approval-dialog__lead">{t('approval.callerSays')}</p>
            <pre className="approval-dialog__command">{callerText}</pre>
          </>
        ) : null}
        {item.sessionKey ? (
          <p className="approval-dialog__meta">
            {t('approval.session')} {item.sessionKey}
          </p>
        ) : null}
      </div>
      {/* Deny is first in the DOM so the shell's focus-first lands on it (the
          default button); the row is laid out reversed so it still sits on
          the right, where a macOS alert keeps its default. */}
      <div className="approval-dialog__buttons">
        <Answers request={item.id}>
          <Button
            data-deny
            variant="primary"
            disabled={busy}
            title={t('approval.deny.title')}
            onClick={() => void resolve('deny')}
          >
            {t('approval.deny')}
          </Button>
          {/* The next request comes to the same place (lib/answer-press.ts). Deny has the
              focus by itself, for a Return at once, so it stands outside. */}
          <div ref={answerRow} className="contents">
            <Button
              disabled={busy}
              title={t('approval.once.title')}
              onClick={() => void resolve('once')}
            >
              {t('approval.once')}
            </Button>
            {canAlwaysAllow(item) ? (
              <Button
                disabled={busy}
                title={t('approval.always.title')}
                onClick={() => void resolve('always')}
              >
                {t('approval.always')}
              </Button>
            ) : null}
            {/* An agent's spend (an Image Flow run) is approved once or denied:
              no "Always Allow", no "Switch to Auto". */}
            {canBypass(item) ? (
              <Button
                variant="ghost"
                disabled={busy}
                title={t('approval.bypass.title')}
                onClick={() => void resolve('bypass')}
              >
                {t('approval.bypass')}
              </Button>
            ) : null}
          </div>
        </Answers>
        {item.namespace !== 'plugin' && !reasonOpen ? (
          <Button
            variant="ghost"
            disabled={busy}
            title={t('approval.reason.title')}
            onClick={() => setReasonOpen(true)}
          >
            {t('approval.reason.add')}
          </Button>
        ) : null}
      </div>
      {reasonOpen ? (
        <input
          className="approval-dialog__reason"
          type="text"
          value={reason}
          maxLength={DENY_REASON_MAX}
          autoFocus
          disabled={busy}
          aria-label={t('approval.reason.label')}
          placeholder={t('approval.reason.placeholder')}
          onChange={(e) => setReason(e.target.value)}
          onKeyDown={(e) => {
            // Enter that accepts an input method's word is not the answer yet.
            if (e.nativeEvent.isComposing || e.keyCode === 229) return
            if (e.key === 'Enter') void resolve('deny')
          }}
        />
      ) : null}
    </ModalShell>
  )
}

/** The files an out-of-workspace write wants to touch, when the gate named them. */
function targetPaths(item: Approval): string[] {
  const args = item.args as { outside_paths?: unknown } | null | undefined
  const raw = args?.outside_paths
  if (!Array.isArray(raw)) return []
  return raw.filter((p): p is string => typeof p === 'string' && p.length > 0)
}

/**
 * The answers, new for each request. The dialog stays when the next one comes; kept as
 * they are, they would have stood in their place all the time, and the rule
 * (lib/answer-press.ts) would take a press on a request that has just appeared. When one
 * had the focus as its request went, the button that denies the next has it, as when the
 * dialog opens.
 */
function Answers({ request, children }: { request: string; children: ReactNode }) {
  const hadFocusRef = useRef(false)
  const ref = useCallback((row: HTMLDivElement) => {
    // Right after an answer given here it is still disabled and takes no focus.
    if (hadFocusRef.current) row.querySelector<HTMLElement>('[data-deny]')?.focus()
    // Runs before they leave the document.
    return () => {
      hadFocusRef.current = row.contains(document.activeElement)
    }
  }, [])
  return (
    <div key={request} ref={ref} className="contents">
      {children}
    </div>
  )
}
