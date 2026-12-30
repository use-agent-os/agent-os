// The gateway's side of `work.*` for tests: the same order, cursors and stage filter
// as the real store, over plain arrays. It answers on the `rpc` it is given and loads
// nothing of the web console, so tests of the shared code and of the desktop can use it.
import type { FakeRpc } from './fake-rpc'
import type { WorkEvent, WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { RpcError } from '@/lib/ws-rpc'

export const T0 = Date.now() - 3_600_000

export function ticket(number: number, extra: Partial<WorkTicket> = {}): WorkTicket {
  const at = T0 + number * 1000
  return {
    ticketId: `t${number}`,
    repo: 'acme/site',
    number,
    isPull: false,
    title: `Question ${number}`,
    url: `https://github.com/acme/site/issues/${number}`,
    stage: 'answered',
    stageReason: null,
    openedBy: 'alice',
    agentId: 'helper',
    sessionKey: `agent:helper:github:channel:acme-site-${number}`,
    attempt: 1,
    replyUrl: `https://github.com/acme/site/issues/${number}#issuecomment-1`,
    createdAt: at,
    updatedAt: at,
    endedAt: null,
    ...extra,
  }
}

export function event(number: number, extra: Partial<WorkEvent> = {}): WorkEvent {
  const at = T0 + number * 1000
  return {
    eventId: `e${number}`,
    repoThread: 'acme/site#7',
    actorLogin: 'alice',
    actorId: 1,
    mentioned: true,
    decision: 'accepted',
    reason: 'direct_mention',
    excerpt: `Comment ${number}`,
    url: `https://github.com/acme/site/issues/7#issuecomment-${number}`,
    ticketId: 't7',
    createdAt: at,
    receivedAt: at,
    ...extra,
  }
}

export function status(extra: Partial<WorkStatusResult> = {}): WorkStatusResult {
  return {
    state: 'ready',
    reason: null,
    repo: 'acme/site',
    agentId: 'helper',
    acceptMode: 'observe',
    accountLogin: 'helper-bot',
    lastOkAt: Date.now() - 20_000,
    lastError: null,
    failures: 0,
    nextPollAt: Date.now() + 40_000,
    change: { state: 'off', reason: 'disabled' },
    ...extra,
  }
}

/** The ticket enters *stage*, at a later time than it had, as every write does. */
export function move(row: WorkTicket, stage: WorkTicket['stage'], extra: Partial<WorkTicket> = {}) {
  Object.assign(row, { stage, stageReason: null, updatedAt: row.updatedAt + 1000, ...extra })
}

export class FakeWork {
  status = status()
  tickets: WorkTicket[] = []
  events: WorkEvent[] = []

  constructor(readonly rpc: FakeRpc) {
    rpc
      .handle('work.status', () => structuredClone(this.status))
      .handle('work.tickets', (params: Record<string, unknown>) => {
        const rows = this.tickets.filter((row) => row.stage === params.stage)
        const page = this.page(rows, params, (row) => row.createdAt)
        return { tickets: page.rows, nextCursor: page.next }
      })
      .handle('work.events', (params: Record<string, unknown>) => {
        const rows = this.events.filter(
          (row) => params.ticketId === undefined || row.ticketId === params.ticketId,
        )
        const page = this.page(rows, params, (row) => row.receivedAt)
        return { events: page.rows, nextCursor: page.next }
      })
      .handle('work.stop', (params: Record<string, unknown>) => {
        const row = this.tickets.find((one) => one.ticketId === params.ticketId)
        if (!row) throw coded('work.not_found', 'No ticket has this id')
        const stopped = row.endedAt == null
        if (stopped) move(row, 'stopped', { endedAt: Date.now() })
        return { ticket: structuredClone(row), stopped }
      })
  }

  /** Newest first, below the cursor, as `work_store.py` pages. */
  private page<T>(rows: T[], params: Record<string, unknown>, timeOf: (row: T) => number) {
    const limit = (params.limit as number | undefined) ?? 50
    const before = typeof params.cursor === 'string' ? Number(params.cursor) : Infinity
    const found = [...rows]
      .sort((a, b) => timeOf(b) - timeOf(a))
      .filter((row) => timeOf(row) < before)
    const next = found.length > limit ? String(timeOf(found[limit - 1]!)) : null
    return { rows: structuredClone(found.slice(0, limit)), next }
  }

  change(...reasons: string[]): void {
    this.rpc.emit('work.changed', { reasons })
  }

  reads(method: 'work.status' | 'work.tickets' | 'work.events'): number {
    return this.rpc.callsTo(method).length
  }
}

export function coded(code: string, message: string): RpcError {
  return Object.assign(new RpcError(message), { code })
}
