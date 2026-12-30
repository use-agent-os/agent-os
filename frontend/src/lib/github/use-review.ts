import { useQuery, type QueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useRpc } from '@/app/providers'
import type { WorkTicketsResult } from '@/lib/protocol/work.generated'
import type {
  WorkChange,
  WorkChangeDiffResult,
  WorkChangeFile,
  WorkChangeGetResult,
} from '@/lib/protocol/work_change.generated'
import { follows, show, type ShownChange } from './review-logic'
import { GATEWAY_QUERY, retry, WORK_KEYS } from './use-work'
import { MAX_PAGE } from './window'

// What the review page reads. The change is read again with every `changes` of
// `work.changed`. Its lines belong to two commits and do not change, so they are read
// again only on a new connection, as everything is (see `use-work.ts`).

export const changeKey = (ticketId: string) => [...WORK_KEYS.changes, ticketId]

/**
 * The ticket's newest change, and the version that is on the page. They are two
 * things: while somebody reads, another version never slips under their eyes.
 */
export function useReview(ticketId: string) {
  const rpc = useRpc()
  const query = useQuery({
    ...GATEWAY_QUERY,
    queryKey: changeKey(ticketId),
    queryFn: async () => {
      await rpc.waitForConnection()
      const answer = await rpc.call<WorkChangeGetResult>('work.change.get', { ticketId })
      return answer.change ?? null
    },
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry,
  })
  const newest = query.data
  const [shown, setShown] = useState<ShownChange | null>(null)
  if (newest && newest !== shown?.change && follows(shown, newest)) setShown(show(newest, shown))
  // Another gateway, or one that knows nothing of it any more.
  if (!newest && shown) setShown(null)
  return {
    query,
    shown: shown?.change ?? null,
    /** Another version than the one on the page, once there is one. */
    newer: shown && newest && !follows(shown, newest) ? newest : null,
    showNewest: () => setShown(newest ? show(newest) : null),
  }
}

/** Put what a decision answered in the place of what was read before it. */
export function noteDecided(queryClient: QueryClient, change: WorkChange): void {
  queryClient.setQueryData(changeKey(change.ticketId), change)
}

/** The gateway reads a diff with a few runs of git, so only a few are asked for at once. */
const AT_ONCE = 4
/** A read that takes longer goes on, but holds back no other one. */
const PLACE_MS = 30_000
let reading = 0
const waiting: (() => void)[] = []

async function inTurn<T>(signal: AbortSignal, read: () => Promise<T>): Promise<T> {
  while (reading >= AT_ONCE) await new Promise<void>((next) => waiting.push(next))
  reading++
  let left = false
  const leave = () => {
    if (left) return
    left = true
    reading--
    waiting.shift()?.()
  }
  const late = setTimeout(leave, PLACE_MS)
  try {
    signal.throwIfAborted()
    return await read()
  } finally {
    clearTimeout(late)
    leave()
  }
}

/** The lines of one file of one version: they do not change. */
export const patchKey = ({ ticketId, attempt, commit }: WorkChange, file: WorkChangeFile) => [
  'github-work-patch',
  ticketId,
  attempt,
  commit,
  file.path,
]

export function usePatch(change: WorkChange, file: WorkChangeFile, open: boolean) {
  const rpc = useRpc()
  const { ticketId, attempt } = change
  return useQuery({
    ...GATEWAY_QUERY,
    queryKey: patchKey(change, file),
    queryFn: async ({ signal }) => {
      await rpc.waitForConnection()
      const answer = await inTurn(signal, () =>
        rpc.call<WorkChangeDiffResult>('work.change.diff', { ticketId, attempt, path: file.path }),
      )
      return answer.text
    },
    enabled: open,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry,
  })
}

/**
 * Whether the ticket waits, so that another version of its change can be asked for.
 * Looked up only where the change does not say it itself, in the two stages it can wait
 * in and through all of their pages: there is no read of one ticket.
 */
export function useTicketWaits(ticketId: string, wanted: boolean): boolean {
  const rpc = useRpc()
  const query = useQuery({
    ...GATEWAY_QUERY,
    queryKey: [...WORK_KEYS.tickets, 'waits', ticketId],
    queryFn: async ({ signal }) => {
      await rpc.waitForConnection()
      for (const stage of ['needs_you', 'answered'] as const) {
        let cursor: string | null = null
        do {
          signal.throwIfAborted()
          const page: WorkTicketsResult = await rpc.call('work.tickets', {
            stage,
            limit: MAX_PAGE,
            ...(cursor ? { cursor } : {}),
          })
          if (page.tickets.some((ticket) => ticket.ticketId === ticketId)) return true
          cursor = page.nextCursor ?? null
        } while (cursor)
      }
      return false
    },
    enabled: wanted,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry,
  })
  return wanted && query.data === true
}
