import { useQuery, type QueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useRpc } from '@/app/providers'
import type {
  WorkChange,
  WorkChangeDiffResult,
  WorkChangeFile,
  WorkChangeGetResult,
} from '@/lib/protocol/work_change.generated'
import { follows, show, type ShownChange } from './review-logic'
import { retry, useTickets, WORK_KEYS } from './use-work'

// What the review page reads. The change is read again with every `changes` of
// `work.changed`; its lines belong to two commits, so they are read once.

const changeKey = (ticketId: string) => [...WORK_KEYS.changes, ticketId]

/**
 * The ticket's newest change, and the version that is on the page. They are two
 * things: while somebody reads, another version never slips under their eyes.
 */
export function useReview(ticketId: string) {
  const rpc = useRpc()
  const query = useQuery({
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
let reading = 0
const waiting: (() => void)[] = []

async function inTurn<T>(signal: AbortSignal, read: () => Promise<T>): Promise<T> {
  while (reading >= AT_ONCE) await new Promise<void>((next) => waiting.push(next))
  reading++
  try {
    signal.throwIfAborted()
    return await read()
  } finally {
    reading--
    waiting.shift()?.()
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

const WAITING_SIZE = 100

/**
 * Whether the ticket waits, so that another version of its change can be asked
 * for. Looked up only where the change does not say it itself.
 */
export function useTicketWaits(ticketId: string, wanted: boolean): boolean {
  const lists = [
    useTickets('needs_you', WAITING_SIZE, wanted),
    useTickets('answered', WAITING_SIZE, wanted),
  ]
  return wanted && lists.some((list) => list.data?.rows.some((row) => row.ticketId === ticketId))
}
