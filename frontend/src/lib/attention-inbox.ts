/**
 * The attention inbox: everything that is waiting on the operator, in one
 * list. Approvals of every namespace (from the approval monitor's store),
 * trades and automations the engine holds for the owner (trade-approvals.ts),
 * people asking to message a channel (pairing-requests.ts),
 * pending `ask_user` questions (pending-questions.ts), GitHub tickets that need
 * the owner and what holds changes for them (waiting-tickets.ts), the gateway's unread activity
 * (activity-inbox.ts: ended subagent / coding-agent runs, failed or held-back
 * scheduled runs) and typed runtime issues (runtime-issues.ts).
 *
 * Pure. Items carry stable ids so a refresh never reshuffles what the
 * operator is reading, and duplicates are grouped: the same command waiting
 * for approval in three sessions is one item "seen in 3 sessions", with each
 * occurrence still answerable on its own.
 */
import { approvalCommand, type Approval } from '@/services/approval-monitor'
import type { ActivityItem } from '@/lib/activity-inbox'
import type { AskQuestion } from '@/lib/ask-questions'
import type { PairingRequest } from '@/lib/pairing-requests'
import type { PendingQuestion } from '@/lib/pending-questions'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import type { IssueSeverity, RuntimeIssue } from '@/lib/runtime-issues'
import type { SetupProposal } from '@/lib/setup-proposals-store'
import { tradeApprovalKey, type TradeApproval } from '@/lib/trade-approvals'
import type { HeldChanges } from '@/lib/waiting-tickets'

export type AttentionKind =
  'approval' | 'trade' | 'setup' | 'pairing' | 'question' | 'github' | 'child' | 'cron' | 'issue'

export interface AttentionMember {
  /** The member's own stable id (`approval:<ns>:<id>`, `question:<session>`, issue id). */
  id: string
  sessionKey: string | null
  createdAt: number | null
  approval?: Approval
  question?: PendingQuestion
  setup?: SetupProposal
  trade?: TradeApproval
  activity?: ActivityItem
  pairing?: PairingRequest
}

export interface AttentionItem {
  /** Stable group id: kind plus a fingerprint of what is being asked. */
  id: string
  kind: AttentionKind
  severity: IssueSeverity
  title: string
  detail: string
  members: AttentionMember[]
  /** Distinct sessions the members come from. */
  sessions: string[]
  createdAt: number | null
  /** Approval items: the first member's approval (title / command source). */
  approval?: Approval
  /** Question items: the questions, identical across members. */
  questions?: AskQuestion[]
  issue?: RuntimeIssue
  /** Setup items: the proposal an agent filed (one item per proposal). */
  setup?: SetupProposal
  /** Trade items: one decision the trading engine waits for. */
  trade?: TradeApproval
  /** Child and cron items: the gateway's item, marked read rather than answered. */
  activity?: ActivityItem
  /** Pairing items: one sender asking to message a channel (never grouped). */
  pairing?: PairingRequest
  /** GitHub items: one ticket that waits for the owner (never grouped). */
  ticket?: WorkTicket
  /** GitHub items: changes that wait for the owner's setup, one item for all of them. */
  held?: HeldChanges
}

export interface AttentionInput {
  approvals: readonly Approval[]
  questions: readonly PendingQuestion[]
  issues: readonly RuntimeIssue[]
  /** Setup proposals still waiting for a decision (never grouped: each is its own decision). */
  setups?: readonly SetupProposal[]
  /** What the trading engine holds for the owner, one per decision (never grouped). */
  trades?: readonly TradeApproval[]
  /** Dismissed issue ids (session-scoped). Approvals and questions cannot be dismissed. */
  dismissed?: readonly string[]
  /** Unread ended children and failed / held-back runs (`activity.inbox`), each its own item. */
  activity?: readonly ActivityItem[]
  /** Pending channel pairing requests (`channels.pairing.list`), one item per sender. */
  pairings?: readonly PairingRequest[]
  /** GitHub tickets that need the owner (`work.tickets`), one item per ticket. */
  tickets?: readonly WorkTicket[]
  /** What holds changes until the owner ends it, while a ticket waits for that. */
  held?: HeldChanges | null
}

/** FNV-1a, 32-bit, hex. Enough to keep ids short and stable. */
export function fingerprint(text: string): string {
  let hash = 0x811c9dc5
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return (hash >>> 0).toString(16).padStart(8, '0')
}

function approvalCreatedAt(item: Approval): number | null {
  const raw = item.created_at
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return null
  // The queue stamps seconds; tolerate milliseconds too.
  return raw < 1e12 ? raw * 1000 : raw
}

function approvalTitle(item: Approval): string {
  return item.toolName || item.actionKind || item.namespace || 'approval'
}

/** One line per question, options included: two asks group only when identical. */
function questionsFingerprint(questions: readonly AskQuestion[]): string {
  return questions
    .map(
      (q) =>
        `${q.question}|${q.multiSelect ? 'm' : 's'}|${q.options.map((o) => o.label).join(',')}`,
    )
    .join('||')
}

function distinct(values: Array<string | null>): string[] {
  return [...new Set(values.filter((v): v is string => !!v))]
}

/** Whether a ticket has a change of the code that waits for the owner's decision. */
export const hasReadyChange = (ticket: WorkTicket): boolean => ticket.change?.state === 'ready'

export function buildAttentionItems(input: AttentionInput): AttentionItem[] {
  const dismissed = new Set(input.dismissed ?? [])
  const groups = new Map<string, AttentionItem>()
  const order: string[] = []

  const add = (item: AttentionItem): void => {
    const existing = groups.get(item.id)
    if (existing) {
      existing.members.push(...item.members)
      existing.sessions = distinct([...existing.sessions, ...item.sessions])
      if (
        item.createdAt !== null &&
        (existing.createdAt === null || item.createdAt < existing.createdAt)
      ) {
        existing.createdAt = item.createdAt
      }
      return
    }
    groups.set(item.id, item)
    order.push(item.id)
  }

  for (const approval of input.approvals) {
    const namespace = approval.namespace || 'exec'
    const command = approvalCommand(approval)
    // No command means nothing to compare on: never group those.
    const key = command
      ? `${namespace}|${approvalTitle(approval)}|${command}`
      : `${namespace}|${approval.id}`
    const createdAt = approvalCreatedAt(approval)
    add({
      id: `approval:${fingerprint(key)}`,
      kind: 'approval',
      severity: 'warn',
      title: approvalTitle(approval),
      detail: command,
      members: [
        {
          id: `approval:${namespace}:${approval.id}`,
          sessionKey: approval.sessionKey || null,
          createdAt,
          approval,
        },
      ],
      sessions: distinct([approval.sessionKey || null]),
      createdAt,
      approval,
    })
  }

  for (const trade of input.trades ?? []) {
    const id = `trade:${tradeApprovalKey(trade)}`
    const sessionKey = trade.sessionKey || null
    add({
      id,
      kind: 'trade',
      severity: 'warn',
      // The host words the row from the item itself (its kind, its amounts).
      title: trade.kind,
      detail: '',
      members: [{ id, sessionKey, createdAt: trade.createdAt, trade }],
      sessions: distinct([sessionKey]),
      createdAt: trade.createdAt,
      trade,
    })
  }

  for (const proposal of input.setups ?? []) {
    add({
      id: `setup:${proposal.id}`,
      kind: 'setup',
      severity: 'warn',
      // The agent's summary is untrusted: it is shown inside the card, never as the row's title.
      title: proposal.requester.agentId,
      detail: proposal.requester.agentId,
      members: [
        {
          id: `setup:${proposal.id}`,
          sessionKey: proposal.requester.sessionKey,
          createdAt: proposal.createdAt,
          setup: proposal,
        },
      ],
      sessions: distinct([proposal.requester.sessionKey]),
      createdAt: proposal.createdAt,
      setup: proposal,
    })
  }

  for (const pairing of input.pairings ?? []) {
    add({
      id: pairing.id,
      kind: 'pairing',
      severity: 'warn',
      // The sender's own name is data: the row shows it, never as markup.
      title: pairing.username ? `@${pairing.username}` : pairing.displayName || pairing.senderId,
      detail: pairing.channel,
      members: [{ id: pairing.id, sessionKey: null, createdAt: pairing.createdAt, pairing }],
      sessions: [],
      createdAt: pairing.createdAt,
      pairing,
    })
  }

  for (const question of input.questions) {
    const first = question.questions[0]
    add({
      id: `question:${fingerprint(questionsFingerprint(question.questions))}`,
      kind: 'question',
      severity: 'warn',
      title: first?.header || first?.question || '',
      detail:
        question.questions.length > 1 ? question.questions.map((q) => q.question).join(' · ') : '',
      members: [
        {
          id: question.id,
          sessionKey: question.sessionKey,
          createdAt: question.presentedAt,
          question,
        },
      ],
      sessions: [question.sessionKey],
      createdAt: question.presentedAt,
      questions: question.questions,
    })
  }

  if (input.held) {
    const id = `github:held:${input.held.reason}`
    add({
      id,
      kind: 'github',
      severity: 'warn',
      // The host words it.
      title: '',
      detail: '',
      members: [{ id, sessionKey: null, createdAt: null }],
      sessions: [],
      createdAt: null,
      held: input.held,
    })
  }

  for (const ticket of input.tickets ?? []) {
    const id = `github:${ticket.ticketId}`
    add({
      id,
      kind: 'github',
      severity: 'warn',
      // The thread's title is anybody's text: the host marks what hides in it.
      title: ticket.title,
      detail: '',
      // Not the session: the ticket is dealt with on the GitHub page.
      members: [{ id, sessionKey: null, createdAt: ticket.updatedAt }],
      sessions: [],
      createdAt: ticket.updatedAt,
      ticket,
    })
  }

  for (const item of input.activity ?? []) {
    if (item.needsInput || (item.kind !== 'child' && item.kind !== 'cron')) continue
    add({
      id: item.id,
      kind: item.kind,
      severity: item.state === 'failed' ? 'error' : 'warn',
      // The agent's text (a label, a reply) is data: the row shows it, never as markup.
      title: item.title,
      detail: item.preview,
      members: [
        { id: item.id, sessionKey: item.sessionKey, createdAt: item.createdAt, activity: item },
      ],
      sessions: distinct([item.sessionKey]),
      createdAt: item.createdAt,
      activity: item,
    })
  }

  for (const issue of input.issues) {
    if (dismissed.has(issue.id)) continue
    add({
      id: issue.id,
      kind: 'issue',
      severity: issue.severity,
      title: issue.title,
      detail: issue.detail,
      members: [{ id: issue.id, sessionKey: null, createdAt: null }],
      sessions: [],
      createdAt: null,
      issue,
    })
  }

  // Approvals block a running agent, so they lead; then trades, which expire; then setup
  // proposals; then people waiting to be let into a channel (their request expires too); then
  // questions; then what holds changes, as none can be approved meanwhile; then GitHub tickets,
  // those with a change to review first; then finished work and scheduled runs; then issues, errors before warnings. Oldest first within
  // approvals/trades/pairing/questions/tickets (the longest wait first); newest first within
  // finished work and runs.
  const RANK: Partial<Record<AttentionKind, number>> = {
    approval: 0,
    trade: 1,
    setup: 2,
    pairing: 3,
    question: 4,
    child: 8,
    cron: 9,
  }
  const rank = (item: AttentionItem): number => {
    if (item.held) return 5
    if (item.ticket) return hasReadyChange(item.ticket) ? 6 : 7
    return RANK[item.kind] ?? (item.severity === 'error' ? 10 : 11)
  }
  const newestFirst = (item: AttentionItem): boolean =>
    item.kind === 'child' || item.kind === 'cron'
  return order
    .map((id, index) => ({ item: groups.get(id)!, index }))
    .sort((a, b) => {
      const byRank = rank(a.item) - rank(b.item)
      if (byRank) return byRank
      const ta = a.item.createdAt ?? Number.POSITIVE_INFINITY
      const tb = b.item.createdAt ?? Number.POSITIVE_INFINITY
      if (ta !== tb) return newestFirst(a.item) ? tb - ta : ta - tb
      return a.index - b.index
    })
    .map(({ item }) => item)
}

/** How many answers the inbox is waiting for: every member counts. */
export function attentionCount(items: readonly AttentionItem[]): number {
  return items.reduce((sum, item) => sum + item.members.length, 0)
}
