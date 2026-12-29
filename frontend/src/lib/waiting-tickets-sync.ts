/**
 * Fills the store of waiting GitHub tickets (`waiting-tickets.ts`): read on
 * every hello and again when the gateway sends `work.changed` about tickets or
 * changes. No timer. Loaded on the first hello, so none of it sits in the
 * initial bundle.
 */
import { noteRead, onAttentionRefresh } from '@/lib/attention-reads'
import type { WorkTicket, WorkTicketsResult } from '@/lib/protocol/work.generated'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'

/** The most the gateway answers with at a time; past it, a count is "at least". */
const LIMIT = 100

interface CallRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

interface EventRpc extends CallRpc {
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

/**
 * The gateway has no such list for this connection: an older one, one whose
 * GitHub work did not start, or one that takes this connection for an agent's.
 * A gateway too busy to start the request also says `UNAVAILABLE`, but names
 * why in `details.code`: that one knows of tickets and did not tell.
 */
function notOffered(error: unknown): boolean {
  const { code, details } = (error ?? {}) as { code?: unknown; details?: { code?: unknown } | null }
  if (code === 'UNAVAILABLE') return !details?.code
  return code === 'METHOD_NOT_FOUND' || code === 'work.operator_required'
}

let loading: Promise<void> | null = null
let again = false

/** Read the list; a call while one runs is folded into one more read after it. */
export function loadWaitingTickets(rpc: CallRpc): Promise<void> {
  if (loading) {
    again = true
    return loading
  }
  loading = (async () => {
    do {
      again = false
      const at = Date.now()
      try {
        const answer = await rpc.call<WorkTicketsResult>('work.tickets', {
          stage: 'needs_you',
          limit: LIMIT,
        })
        const byId = new Map<string, WorkTicket>()
        for (const ticket of answer.tickets) byId.set(ticket.ticketId, ticket)
        useWaitingTickets.setState({ tickets: [...byId.values()], more: !!answer.nextCursor })
        noteRead('github', at)
      } catch (error) {
        const none = notOffered(error)
        // Any other failure keeps what is listed: Home says that a read failed.
        if (none) useWaitingTickets.setState(NO_TICKETS)
        noteRead('github', at, !none)
      }
    } while (again)
  })().finally(() => {
    loading = null
  })
  return loading
}

/** `work.changed` names its reasons; a frame without them may be about anything. */
function mentionsTickets(payload: unknown): boolean {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  return !Array.isArray(reasons) || reasons.includes('tickets') || reasons.includes('changes')
}

/** Keep the store in step with one client's connection. Returns the disposer. */
export function bindWaitingTickets(rpc: EventRpc): () => void {
  const offs = [
    rpc.on('_hello', () => void loadWaitingTickets(rpc)),
    rpc.on('work.changed', (payload) => {
      if (mentionsTickets(payload)) void loadWaitingTickets(rpc)
    }),
    onAttentionRefresh('github', () => loadWaitingTickets(rpc)),
  ]
  return () => {
    for (const off of offs) off()
  }
}
