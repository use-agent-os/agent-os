/**
 * Fills the store of waiting GitHub tickets (`waiting-tickets.ts`): read on
 * every hello and again when the gateway sends `work.changed` about tickets,
 * changes or what holds them. No timer. Both apps load it on a hello, so none of
 * it sits in the initial bundle.
 */
import { noteRead, onAttentionRefresh } from '@/lib/attention-reads'
import { readHeld } from '@/lib/github/hold'
import type { WorkStatusResult, WorkTicket, WorkTicketsResult } from '@/lib/protocol/work.generated'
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

type Load = (rpc: CallRpc, listed?: boolean) => Promise<void>

/**
 * Read *source*; a call while one runs is folded into one more read after it.
 * *listed*: the gateway said that it has the list, so whatever it answers instead
 * of it is a failed read, a refusal too.
 */
function reader(
  source: 'github' | 'held',
  read: (rpc: CallRpc) => Promise<void>,
  clear: () => void,
): Load {
  let loading: Promise<void> | null = null
  let again = false
  return (rpc, listed = false) => {
    if (loading) {
      again = true
      return loading
    }
    loading = (async () => {
      do {
        again = false
        const at = Date.now()
        try {
          await read(rpc)
          noteRead(source, at)
        } catch (error) {
          const none = !listed && notOffered(error)
          // Any other failure keeps what is listed: Home says that a read failed.
          if (none) clear()
          noteRead(source, at, !none)
        }
      } while (again)
      // In the same step as the check: a call after it starts a read of its own.
      loading = null
    })()
    return loading
  }
}

const loadTickets = reader(
  'github',
  async (rpc) => {
    const answer = await rpc.call<WorkTicketsResult>('work.tickets', {
      stage: 'needs_you',
      limit: LIMIT,
    })
    const byId = new Map<string, WorkTicket>()
    for (const ticket of answer.tickets) byId.set(ticket.ticketId, ticket)
    useWaitingTickets.setState({ tickets: [...byId.values()], more: !!answer.nextCursor })
  },
  () => useWaitingTickets.setState({ tickets: [], more: false }),
)

/** Apart from the tickets, which are told also while the gateway does not say its state. */
const loadHeld = reader(
  'held',
  async (rpc) => {
    const status = await rpc.call<WorkStatusResult>('work.status')
    useWaitingTickets.setState({ held: await readHeld(rpc, status) })
  },
  () => useWaitingTickets.setState({ held: null }),
)

/** Read all of the store again. */
export async function loadWaitingTickets(rpc: CallRpc, listed = false): Promise<void> {
  await Promise.all([loadTickets(rpc, listed), loadHeld(rpc, listed)])
}

/** `work.changed` names its reasons; a frame without them may be about anything. */
function mentions(payload: unknown, ...about: string[]): boolean {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  return !Array.isArray(reasons) || about.some((reason) => reasons.includes(reason))
}

/**
 * Keep the store in step with one client's connection. Returns the disposer.
 * *offered*: whether the gateway that is connected lists the method. Without it the
 * list is asked for either way, and the answer tells.
 */
export function bindWaitingTickets(rpc: EventRpc, offered?: () => boolean): () => void {
  const load = async (read: Load) => {
    if (!offered || offered()) await read(rpc, !!offered)
  }
  let url = rpc.currentUrl
  const offs = [
    rpc.on('_hello', () => {
      // Another gateway does not know the tickets of the one before.
      if (rpc.currentUrl !== url) useWaitingTickets.setState(NO_TICKETS)
      url = rpc.currentUrl
      void load(loadWaitingTickets)
    }),
    rpc.on('work.changed', (payload) => {
      if (mentions(payload, 'tickets', 'changes')) void load(loadTickets)
      // The gateway tells with `source` that changes are held, or not any more.
      if (mentions(payload, 'tickets', 'changes', 'source')) void load(loadHeld)
    }),
    onAttentionRefresh('github', () => load(loadTickets)),
    onAttentionRefresh('held', () => load(loadHeld)),
  ]
  return () => {
    for (const off of offs) off()
  }
}
