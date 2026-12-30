/**
 * Fills the store of waiting GitHub tickets (`waiting-tickets.ts`): read on
 * every hello and again when the gateway sends `work.changed` about tickets or
 * changes. No timer. Both apps load it on a hello, so none of it sits in the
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
  /** The address of the gateway the client is connected to. */
  currentUrl?: string
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

/**
 * The gateway has no such list for this connection: an older one, or one that
 * takes this connection for an agent's. `UNAVAILABLE` is not among them, a
 * gateway without GitHub work answers with an empty list: it comes from one that
 * is stopping, is too busy, or could not set GitHub work up, and tickets may wait.
 */
function notOffered(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code
  return code === 'METHOD_NOT_FOUND' || code === 'work.operator_required'
}

let loading: Promise<void> | null = null
let again = false

/**
 * Read the list; a call while one runs is folded into one more read after it.
 * *listed*: the gateway said that it has the list, so whatever it answers instead
 * of it is a failed read, a refusal too.
 */
export function loadWaitingTickets(rpc: CallRpc, listed = false): Promise<void> {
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
        const none = !listed && notOffered(error)
        // Any other failure keeps what is listed: Home says that a read failed.
        if (none) useWaitingTickets.setState(NO_TICKETS)
        noteRead('github', at, !none)
      }
    } while (again)
    // In the same step as the check: a call after it starts a read of its own.
    loading = null
  })()
  return loading
}

/** `work.changed` names its reasons; a frame without them may be about anything. */
function mentionsTickets(payload: unknown): boolean {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  return !Array.isArray(reasons) || reasons.includes('tickets') || reasons.includes('changes')
}

/**
 * Keep the store in step with one client's connection. Returns the disposer.
 * *offered*: whether the gateway that is connected lists the method. Without it the
 * list is asked for either way, and the answer tells.
 */
export function bindWaitingTickets(rpc: EventRpc, offered?: () => boolean): () => void {
  const load = async () => {
    if (!offered || offered()) await loadWaitingTickets(rpc, !!offered)
  }
  let url = rpc.currentUrl
  const offs = [
    rpc.on('_hello', () => {
      // Another gateway does not know the tickets of the one before.
      if (rpc.currentUrl !== url) useWaitingTickets.setState(NO_TICKETS)
      url = rpc.currentUrl
      void load()
    }),
    rpc.on('work.changed', (payload) => {
      if (mentionsTickets(payload)) void load()
    }),
    onAttentionRefresh('github', load),
  ]
  return () => {
    for (const off of offs) off()
  }
}
