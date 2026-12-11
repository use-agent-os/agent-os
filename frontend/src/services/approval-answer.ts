/**
 * Sending an answer to a pending approval, for `ApprovalMonitor.resolve`.
 * Loaded on the first answer: the initial bundle only listens for approvals.
 *
 * Maps the prompt's button action to the (approved, allowAlways,
 * rememberIntent, elevatedMode) tuple, sends it, persists elevated mode on
 * success, drops the item from the store so the prompt closes at once and
 * toasts the outcome. Throws when the answer was not taken; the monitor toasts
 * that and backfills on success.
 */
import { toast } from 'sonner'
import {
  isTermsChanged,
  readUnlockStatus,
  readUnlockTerms,
  type UnlockStatus,
} from '@/lib/chat-unlock'
import { authenticatedHeaders } from '@/lib/http-auth'
import {
  ANSWER_CONFLICT,
  approvalsResolveUrl,
  denyReason,
  isOnceOnly,
  resolveMethod,
  setBrowserElevated,
  type Approval,
  type ApprovalAction,
  type ApprovalEventSource,
  type ElevatedMode,
  type RpcCall,
} from './approval-monitor'
import { HARNESS_QUESTION_NAMESPACE } from './harness-question'

export interface AnswerHost {
  /** The RPC call to use instead of HTTP, or null when HTTP reaches the gateway. */
  route(): RpcCall | null
  /** The client the started monitor listens on. */
  rpc(): ApprovalEventSource | null
  /** Remove an id from the queue for good. */
  drop(id: string): void
}

export interface Answer {
  /** The chat's new status when the answer unlocked it, else null. */
  unlocked: UnlockStatus | null
  /** Another surface answered first, the other way: that answer stands. */
  elsewhere: boolean
}

export async function sendAnswer(
  item: Approval,
  action: ApprovalAction,
  reason: string | undefined,
  host: AnswerHost,
  payload?: Record<string, unknown>,
): Promise<Answer> {
  const approved =
    action === 'once' || action === 'always' || action === 'bypass' || action === 'unlock'
  // A once-only approval (an agent's spend) never carries "always" or an
  // elevation, whichever surface sent it.
  const onceOnly = isOnceOnly(item)
  const allowAlways = action === 'always' && !onceOnly
  const rememberIntent = allowAlways
  const elevatedMode: ElevatedMode = action === 'bypass' && !onceOnly ? 'bypass' : ''
  const body: Record<string, unknown> = {
    id: item.id,
    namespace: item.namespace || 'exec',
    approved,
    allowAlways,
    rememberIntent,
  }
  if (elevatedMode) body.elevatedMode = elevatedMode
  // Answer data rides on a yes only: a coding agent's answered questions.
  if (approved && payload) body.payload = payload
  const why = !approved ? denyReason(reason) : ''
  if (why && (item.namespace || 'exec') !== 'plugin') body.reason = why
  let unlocked: UnlockStatus | null = null
  const viaSocket = host.route()
  if (action === 'unlock') {
    // Inside the signed params or not at all: a bare `unlock` is never
    // sent, to be refused and sent again. The terms of the unlock are
    // signed beside it, as the gateway says it grants them now; when they
    // changed before the answer landed, the gateway answers nothing and
    // they are read again for the sheet to show (once).
    const rpc = host.rpc()
    if (onceOnly || !rpc?.callSigned || !rpc.call)
      throw new Error('This answer can only be sent signed')
    const { namespace, ...params } = body
    const send = async () => {
      const terms = await readUnlockTerms(
        (method, args) => rpc.call!(method, args),
        item.sessionKey ?? '',
      )
      if (!terms) throw new Error('This chat cannot be unlocked now')
      return rpc.callSigned!(resolveMethod(String(namespace)), {
        ...params,
        unlock: true,
        unlockMode: terms.mode,
        unlockIdleMinutes: terms.idleMinutes,
        unlockMaxHours: terms.maxHours,
      })
    }
    let result: unknown
    try {
      result = await send()
    } catch (err) {
      if (!isTermsChanged(err)) throw err
      result = await send()
    }
    // The gateway names `unlock` only when it unlocked the chat.
    const status = readUnlockStatus((result as { unlock?: unknown } | null)?.unlock)
    unlocked = status?.unlocked ? status : null
  } else if (viaSocket) {
    const { namespace, ...params } = body
    try {
      await viaSocket(resolveMethod(String(namespace)), params)
    } catch (err) {
      const code = (err as { code?: unknown } | null)?.code
      if (code !== ANSWER_CONFLICT) throw err
      return answeredElsewhere(host, item.id, (err as { details?: unknown }).details)
    }
  } else {
    const url = approvalsResolveUrl()
    const resp = await fetch(url, {
      method: 'POST',
      headers: authenticatedHeaders(url, { 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    })
    if (!resp.ok) {
      const failed = (await resp.json().catch(() => null)) as {
        code?: unknown
        details?: unknown
      } | null
      if (failed?.code !== ANSWER_CONFLICT) throw new Error('HTTP ' + resp.status)
      return answeredElsewhere(host, item.id, failed.details)
    }
  }
  if (elevatedMode) setBrowserElevated(elevatedMode)
  host.drop(item.id)
  const question = (item.namespace || 'exec') === HARNESS_QUESTION_NAMESPACE
  // outcome toast. Legacy tone is
  // `approved ? 'info' : 'warn'`; a bypass sets approved=true → 'info', and
  // the port maps info→toast.success. So bypass toasts success, not warning.
  if (elevatedMode) {
    toast.success('Permission mode: Auto', { id: 'approval-outcome', duration: 2500 })
  } else if (unlocked) {
    toast.success('Approval granted, chat unlocked', {
      id: 'approval-outcome',
      duration: 2500,
    })
  } else if (action === 'unlock') {
    toast.success('Approval granted; the chat was not unlocked', {
      id: 'approval-outcome',
      duration: 2500,
    })
  } else if (question && approved) {
    toast.success('Answer sent', { id: 'approval-outcome', duration: 2500 })
  } else if (question) {
    toast.info('Question declined', { id: 'approval-outcome', duration: 2500 })
  } else if (approved) {
    toast.success('Approval granted', { id: 'approval-outcome', duration: 2500 })
  } else {
    toast.warning('Approval denied', { id: 'approval-outcome', duration: 2500 })
  }
  return { unlocked, elsewhere: false }
}

/** Another surface answered first, the other way: that answer stands. */
function answeredElsewhere(host: AnswerHost, id: string, details: unknown): Answer {
  host.drop(id)
  const decision = (details as { decision?: unknown } | null)?.decision
  toast.info(
    decision === 'approved'
      ? 'Already approved elsewhere'
      : decision === 'denied'
        ? 'Already denied elsewhere'
        : 'Already answered elsewhere',
    { id: 'approval-outcome', duration: 3000 },
  )
  return { unlocked: null, elsewhere: true }
}
