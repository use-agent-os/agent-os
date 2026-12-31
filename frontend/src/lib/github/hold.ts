/**
 * A hold of changes that only the owner can end, and what waits for it.
 *
 * Without words: the reader of the attention inbox loads on every page, and the
 * texts of the GitHub page are not part of that.
 */
import type { WorkStatusResult, WorkTicket, WorkTicketsResult } from '@/lib/protocol/work.generated'
import type { HeldChanges } from '@/lib/waiting-tickets'

/** Whether an approved change of the ticket is on its way to GitHub: it owes no reply yet. */
export function publishes(ticket: { stage: string; change?: WorkTicket['change'] }): boolean {
  return ticket.stage === 'replying' && ticket.change?.state === 'approved'
}

/**
 * Whether changes are held, alone or with all of GitHub work, and one of this ticket waits
 * for that: to be written, or to be published.
 */
export function isHeld(ticket: WorkTicket, status: WorkStatusResult | undefined): boolean {
  const here = ticket.repo.toLowerCase() === status?.repo?.toLowerCase()
  const waits = ticket.stageReason === 'change_held' || publishes(ticket)
  return here && waits && status?.change.state !== 'ready'
}

/**
 * Holds that ask nothing of the owner. Every other one does, also one this version does not
 * know: saying that nothing needs the owner would cost more there than asking for nothing.
 */
const NOT_THE_OWNERS = new Set([
  // Switched off on purpose.
  'disabled',
  // A gateway that takes no request for a change, so none waits for it.
  'not_available',
  // Of one ticket, whose own row says so.
  'repository_changed',
])

/**
 * Why changes are held, where it is for the owner to end that. Null also while all of GitHub
 * work is held: the page says that, and safe mode ends by itself.
 */
export function ownerHold(status: WorkStatusResult | undefined): string | null {
  if (!status || status.reason || status.change.state !== 'blocked') return null
  const reason = status.change.reason
  return reason && !NOT_THE_OWNERS.has(reason) ? reason : null
}

/** The stages a ticket waits in: for its run, and with an approved change. */
const STAGES = ['queued', 'replying'] as const
/** The most the gateway answers with at a time. */
const LIMIT = 100

interface CallRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

/**
 * The hold that {@link ownerHold} finds, with every ticket that waits for it; null if none does.
 * *signal*: nobody wants the answer any more, so nothing more is asked for.
 */
export async function readHeld(
  rpc: CallRpc,
  status: WorkStatusResult,
  signal?: AbortSignal,
): Promise<HeldChanges | null> {
  const reason = ownerHold(status)
  if (!reason) return null
  const tickets: HeldChanges['tickets'][number][] = []
  const known = new Set<string>()
  for (const stage of STAGES) {
    let cursor: string | null = null
    let before: string | null
    do {
      signal?.throwIfAborted()
      before = cursor
      const answer: WorkTicketsResult = await rpc.call<WorkTicketsResult>('work.tickets', {
        stage,
        limit: LIMIT,
        ...(cursor ? { cursor } : {}),
      })
      for (const ticket of answer.tickets) {
        const { ticketId, attempt } = ticket
        // It may move from one stage to the other between two answers.
        if (known.has(ticketId) || !isHeld(ticket, status)) continue
        known.add(ticketId)
        tickets.push({ ticketId, attempt })
      }
      cursor = answer.nextCursor ?? null
      // The same place again would never end.
    } while (cursor && cursor !== before)
  }
  return tickets.length ? { reason, tickets } : null
}
