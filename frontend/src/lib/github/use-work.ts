import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useRpc } from '@/app/providers'
import { createEventInvalidator } from '@/lib/event-invalidation'
import type {
  WorkEvent,
  WorkEventsResult,
  WorkStatusResult,
  WorkTicket,
  WorkTicketsResult,
} from '@/lib/protocol/work.generated'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { ownerHold, readHeld } from './hold'
import { changedParts, errorCode, statusDelay, type Part, type Stage } from './logic'
import { readAgain, readOlder, type Page, type Reading } from './window'

// What the page reads and when it reads it again.
//
// Live: `work.changed` names the parts that changed, and only those are read
// again, one read per part at a time. While the page is hidden it listens to no
// change and asks nothing of its own accord; shown again, it reads every part once.
//
// A new connection has to read everything again, and that is up to the app around
// this: nothing here listens for one. The web console does it in
// `web/shell/use-gateway-cache-sync.ts`, also while the page is hidden.

export const WORK_KEYS: Record<Part, readonly string[]> = {
  source: ['github-work', 'status'],
  events: ['github-work', 'events'],
  tickets: ['github-work', 'tickets'],
  changes: ['github-work', 'changes'],
}

/**
 * The gateway is not the internet: often it runs on this machine, and the connection to it
 * is up while the browser says that it is offline. By default a query would wait then for
 * a network it does not need, and with it whatever waits for its answer, a stop included.
 */
export const GATEWAY_QUERY = { networkMode: 'always' } as const

/** A coded answer (refused, not available) does not change by asking again. */
export const retry = (count: number, error: unknown) => !errorCode(error) && count < 1

export function useWorkStatus() {
  const rpc = useRpc()
  return useQuery({
    ...GATEWAY_QUERY,
    queryKey: WORK_KEYS.source,
    queryFn: async ({ signal }) => {
      await rpc.waitForConnection()
      // Asked for while there was no connection, and not wanted any more: a page that
      // comes and goes meanwhile would send one for each time.
      signal.throwIfAborted()
      return rpc.call<WorkStatusResult>('work.status')
    },
    refetchInterval: (query) => statusDelay(query.state.data, query.state.dataUpdatedAt),
    refetchIntervalInBackground: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry,
  })
}

function useWindow<T>(
  queryKey: readonly string[],
  makeReading: (rpc: WsRpcClient) => Reading<T>,
  enabled = true,
) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  // Asked for by "Show older", and read by the same query that reads again: the
  // two can then never overwrite each other's rows.
  const wanted = useRef(false)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const query = useQuery({
    ...GATEWAY_QUERY,
    queryKey,
    queryFn: async ({ signal }): Promise<Page<T>> => {
      await rpc.waitForConnection()
      const plain = makeReading(rpc)
      const reading: Reading<T> = {
        ...plain,
        read: (cursor, limit) => {
          signal.throwIfAborted()
          return plain.read(cursor, limit)
        },
      }
      const loaded = queryClient.getQueryData<Page<T>>(queryKey)
      const older = wanted.current
      let page = await (loaded ? readAgain(loaded, reading) : reading.read(null, reading.size))
      if (older) page = await readOlder(page, reading)
      return page
    },
    enabled,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry,
  })
  const { refetch } = query
  const showOlder = useCallback(async () => {
    wanted.current = true
    setLoadingOlder(true)
    try {
      await refetch()
    } finally {
      wanted.current = false
      setLoadingOlder(false)
    }
  }, [refetch])
  return { ...query, showOlder, loadingOlder }
}

/** Tickets of one stage, the newest first. */
export function useTickets(stage: Stage, size: number, enabled = true) {
  return useWindow<WorkTicket>(
    [...WORK_KEYS.tickets, stage],
    (rpc) => ({
      read: async (cursor, limit) => {
        const answer = await rpc.call<WorkTicketsResult>('work.tickets', {
          stage,
          limit,
          ...(cursor ? { cursor } : {}),
        })
        return { rows: answer.tickets, next: answer.nextCursor ?? null }
      },
      idOf: (ticket) => ticket.ticketId,
      timeOf: (ticket) => ticket.createdAt,
      size,
    }),
    enabled,
  )
}

/**
 * What waits for a hold of changes that only the owner can end. Null while there is none.
 * Read apart from the lists on the page, which the filter leaves out and which have an end.
 */
export function useHeldChanges(status: WorkStatusResult | undefined) {
  const rpc = useRpc()
  const reason = ownerHold(status)
  const query = useQuery({
    ...GATEWAY_QUERY,
    queryKey: [...WORK_KEYS.tickets, 'held', status?.repo ?? '', reason],
    queryFn: async ({ signal }) => {
      await rpc.waitForConnection()
      signal.throwIfAborted()
      return readHeld(rpc, status!)
    },
    enabled: !!reason,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry,
  })
  return reason ? query : null
}

/** Decided comments, the newest first; one ticket's when it is named. */
export function useEvents(ticketId: string | null, size: number) {
  return useWindow<WorkEvent>([...WORK_KEYS.events, ticketId ?? ''], (rpc) => ({
    read: async (cursor, limit) => {
      const answer = await rpc.call<WorkEventsResult>('work.events', {
        limit,
        ...(ticketId ? { ticketId } : {}),
        ...(cursor ? { cursor } : {}),
      })
      return { rows: answer.events, next: answer.nextCursor ?? null }
    },
    idOf: (event) => event.eventId,
    timeOf: (event) => event.receivedAt,
    size,
  }))
}

/** Read every part of the page again. */
export function readAllAgain(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({ queryKey: ['github-work'] })
}

/** Follow `work.changed` while the page is on screen. */
export function useWorkLive(visible: boolean): void {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const wasHidden = useRef(false)
  useEffect(() => {
    if (!visible) {
      wasHidden.current = true
      return
    }
    if (wasHidden.current) {
      wasHidden.current = false
      readAllAgain(queryClient)
    }
    const parts = {
      source: createEventInvalidator(queryClient, WORK_KEYS.source),
      events: createEventInvalidator(queryClient, WORK_KEYS.events),
      tickets: createEventInvalidator(queryClient, WORK_KEYS.tickets),
      changes: createEventInvalidator(queryClient, WORK_KEYS.changes),
    }
    const off = rpc.on('work.changed', (payload: unknown) => {
      for (const part of changedParts(payload)) parts[part].notify()
    })
    return () => {
      off()
      for (const part of Object.values(parts)) part.dispose()
    }
  }, [rpc, queryClient, visible])
}
