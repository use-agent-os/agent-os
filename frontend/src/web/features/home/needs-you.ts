import { t, tPlural } from '@/i18n'
import '@/i18n/en/webActivity'
import '@/i18n/en/webGithub'
import '@/i18n/en/webPagesOverview'
import '@/i18n/en/webSetup'
import type { ActivityItem } from '@/lib/activity-inbox'
import type { AttentionItem } from '@/lib/attention-inbox'
import {
  ATTENTION_SOURCES,
  readState,
  type AttentionReads,
  type ReadState,
} from '@/lib/attention-reads'
import { heldLabel, heldLine, ticketLabel, ticketLine, ticketPath } from '@/lib/github/waiting'
import { waitingGlyph } from '@/lib/github/words'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import type { IssueKind, RuntimeIssue } from '@/lib/runtime-issues'
import type { RpcState } from '@/lib/ws-rpc'
import type { ActivityState } from '@/views/activity/StatusGlyph'
import { findingGroupKind, type Finding } from '@/views/health/logic'
import { sessionKeyToPath } from '@/web/shell/session-url'

// What Home's "Needs you" says, from the attention inbox and the doctor
// report. Pure: NeedsYou.tsx draws it.

/** Rows shown before the rest is left to the Inbox. */
export const NEEDS_ROWS = 5
export const NEEDS_ROWS_PHONE = 3

/** The connection's own trouble: the region says it as its state, not as a row. */
const CONNECTION_ISSUES: ReadonlySet<IssueKind> = new Set<IssueKind>([
  'gateway_unreachable',
  'auth_failed',
  'protocol_mismatch',
])

const isConnectionIssue = (item: AttentionItem) =>
  item.issue !== undefined && CONNECTION_ISSUES.has(item.issue.kind)

/**
 * Whether an item is stopped until a person acts: a decision, an answer, or a
 * runtime error. What already ended (finished children, scheduled runs) and
 * warnings are only there to be looked at.
 */
export function waitsOnYou(item: AttentionItem): boolean {
  if (item.kind === 'child' || item.kind === 'cron') return false
  return item.kind !== 'issue' || item.severity === 'error'
}

const members = (items: readonly AttentionItem[]) =>
  items.reduce((n, item) => n + item.members.length, 0)

export interface NeedsList {
  waiting: AttentionItem[]
  review: AttentionItem[]
  /** Every occurrence counts, as in the Inbox and its badge. */
  waitingCount: number
  reviewCount: number
  /** Occurrences the shown rows leave out. */
  moreWaiting: number
  moreReview: number
}

/** The rows to show, what waits on the operator first, and the counts behind them. */
export function needsList(items: readonly AttentionItem[], limit: number): NeedsList {
  const rows = items.filter((item) => !isConnectionIssue(item))
  const waiting = rows.filter(waitsOnYou)
  const review = rows.filter((item) => !waitsOnYou(item))
  const shownWaiting = waiting.slice(0, limit)
  const shownReview = review.slice(0, limit - shownWaiting.length)
  const waitingCount = members(waiting)
  const reviewCount = members(review)
  return {
    waiting: shownWaiting,
    review: shownReview,
    waitingCount,
    reviewCount,
    moreWaiting: waitingCount - members(shownWaiting),
    moreReview: reviewCount - members(shownReview),
  }
}

/** Every source together: one failed read is enough to be unsure, one missing to wait. */
export function inboxRead(reads: AttentionReads, connectedAt: number | null): ReadState {
  const states = ATTENTION_SOURCES.map((source) => readState(reads[source], connectedAt))
  return states.find((s) => s === 'failed') ?? states.find((s) => s === 'pending') ?? 'answered'
}

/**
 * Approvals and questions the gateway's own list (`activity.inbox`) names
 * while their own read failed, less those that arrived as events since. Only
 * then: with both lists read, the source's own is the current one (the
 * gateway does not announce an answered question).
 */
export function unloadedCount(
  activity: readonly ActivityItem[],
  items: readonly AttentionItem[],
  reads: AttentionReads,
  connectedAt: number | null,
): number {
  const failed = {
    approval: readState(reads.approvals, connectedAt) === 'failed',
    question: readState(reads.questions, connectedAt) === 'failed',
  }
  const shown = new Set(items.flatMap((item) => item.members.map((member) => member.id)))
  return activity.filter(
    (item) =>
      item.needsInput &&
      ((item.kind === 'approval' && failed.approval && !shown.has(item.id)) ||
        (item.kind === 'question' &&
          failed.question &&
          !shown.has(`question:${item.sessionKey ?? ''}`))),
  ).length
}

export interface DoctorView {
  data?: { status?: string; ready?: boolean; findings?: readonly Finding[] }
  isPending: boolean
  isError: boolean
}

/** Findings that keep the runtime from ready, or degrade it. */
export function openFindings(findings: readonly Finding[] | undefined): Finding[] {
  return (findings ?? []).filter((f) => {
    const kind = findingGroupKind(f)
    return kind === 'action' || kind === 'degraded'
  })
}

export type NeedsState =
  | 'items'
  | 'offline'
  | 'checking'
  /** Part of the inbox could not be read. */
  | 'unread'
  /** The doctor report could not be read. */
  | 'failed'
  | 'findings'
  | 'clear'

/**
 * What the region may claim. "Clear" is the one claim that can be wrong in a
 * way that costs something, so it needs all of it: a live connection right
 * now, every inbox source and the doctor report read on that connection, no
 * finding to fix, and nothing in the inbox.
 */
export function needsState({
  rpcState,
  displayed,
  everConnected,
  inbox,
  doctorCurrent,
  doctor,
  total,
}: {
  /** The socket's own state. */
  rpcState: RpcState
  /** The state the console shows, which rides out a two-second blip. */
  displayed: RpcState
  everConnected: boolean
  inbox: ReadState
  /** The doctor report was read on this connection. */
  doctorCurrent: boolean
  doctor: DoctorView
  /** Rows to show, before any cut. */
  total: number
}): NeedsState {
  if (total > 0) return 'items'
  if (displayed === 'disconnected' || (displayed === 'connecting' && everConnected)) {
    return 'offline'
  }
  if (rpcState !== 'connected' || displayed !== 'connected') return 'checking'
  if (inbox === 'failed') return 'unread'
  if (doctor.isError) return 'failed'
  if (inbox === 'pending' || !doctorCurrent || doctor.isPending || !doctor.data) return 'checking'
  const status = String(doctor.data.status || '').toLowerCase()
  if (
    openFindings(doctor.data.findings).length > 0 ||
    ['action_required', 'degraded', 'unavailable'].includes(status)
  ) {
    return 'findings'
  }
  return status === 'ready' || doctor.data.ready === true ? 'clear' : 'failed'
}

function issuePath(issue: RuntimeIssue): string {
  // What to do about it, and its dismissal, are in the Inbox.
  if (issue.kind === 'integrity') return '/inbox'
  switch (issue.actions.find((a) => a.kind === 'open_settings')?.settings) {
    case 'connection':
      return '/settings/gateway'
    case 'providers':
      return '/settings/models'
    case 'channels':
      return '/settings/channels'
    case 'updates':
      return '/settings/updates'
    default:
      return issue.kind === 'mcp_auth' ? '/settings/mcp' : '/settings/health'
  }
}

export interface NeedsRow {
  to: string
  title: string
  /** The title is a command. */
  mono: boolean
  /** What kind of thing it is, then its detail. */
  meta: string
  state: ActivityState
  /** A GitHub ticket: its name is drawn with a mark for each character that hides. */
  ticket?: WorkTicket
}

/** "3 requests" on a row that stands for more than one, so the counts add up. */
const grouped = (item: AttentionItem) =>
  item.members.length > 1 ? tPlural('webPagesOverview.homeNeedsGrouped', item.members.length) : null

const line = (...parts: (string | null | undefined)[]) => parts.filter(Boolean).join(' · ')

/** One item as a row: where it is dealt with, and how it reads. */
export function needsRow(item: AttentionItem): NeedsRow {
  const waiting = { mono: false, state: 'needs_you' as ActivityState }
  const [sessionKey] = item.sessions
  switch (item.kind) {
    case 'approval':
      return {
        ...waiting,
        to: item.approval ? `/inbox?approval=${encodeURIComponent(item.approval.id)}` : '/inbox',
        title: item.detail || item.title,
        mono: item.detail !== '',
        meta: line(
          t('webPagesOverview.homeNeedsApproval'),
          item.detail ? item.title : null,
          grouped(item),
        ),
      }
    case 'trade':
      // No amounts here: the Inbox shows them through the balance mask.
      return {
        ...waiting,
        to: '/inbox',
        title: t('webPagesOverview.homeNeedsTrade'),
        meta: t('webPagesOverview.inboxKindTrade'),
      }
    case 'setup':
      // The agent's own summary stays inside the Inbox card.
      return {
        ...waiting,
        to: '/inbox',
        title: t('webSetup.inboxRowTitle', { agent: item.title }),
        meta: t('webSetup.inboxKind'),
      }
    case 'pairing':
      return {
        ...waiting,
        to: '/inbox',
        title: item.title,
        meta: t('webActivity.pairingPreview', { channel: item.detail }),
      }
    case 'question':
      return {
        ...waiting,
        // The same question from several sessions is answered once, in the Inbox.
        to: item.sessions.length === 1 && sessionKey ? sessionKeyToPath(sessionKey) : '/inbox',
        title: item.questions?.[0]?.question || item.title,
        meta: line(t('webPagesOverview.inboxKindQuestion'), grouped(item)),
      }
    case 'github': {
      if (item.held) {
        return {
          ...waiting,
          to: '/github',
          title: heldLabel(item.held),
          meta: line(t('webGithub.title'), heldLine(item.held)),
        }
      }
      const ticket = item.ticket!
      return {
        ...waiting,
        to: ticketPath(ticket),
        title: ticketLabel(ticket),
        meta: ticketLine(ticket),
        state: waitingGlyph(ticket),
        ticket,
      }
    }
    case 'child':
    case 'cron': {
      const failed = item.activity?.state === 'failed'
      const job = item.activity?.jobId
      const child = item.kind === 'child'
      return {
        to: child
          ? sessionKey
            ? sessionKeyToPath(sessionKey)
            : '/inbox'
          : job
            ? `/automations?job=${encodeURIComponent(job)}`
            : '/automations',
        title: item.title,
        mono: false,
        meta: line(
          child
            ? t(failed ? 'webActivity.childFailed' : 'webActivity.childDone')
            : t(failed ? 'webActivity.cronFailed' : 'webActivity.cronDeferred'),
          item.detail,
        ),
        state: failed ? 'failed' : item.activity?.state === 'done' ? 'done' : 'idle',
      }
    }
    default:
      return {
        to: item.issue ? issuePath(item.issue) : '/inbox',
        title: item.title,
        mono: false,
        meta: item.detail,
        state: item.severity === 'error' ? 'failed' : 'idle',
      }
  }
}
