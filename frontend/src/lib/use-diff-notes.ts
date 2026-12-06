/**
 * A session's line notes, kept by the gateway (`sessions.diff_notes.get` /
 * `.set`) so they survive a reload and every open console shows the same.
 *
 * A change applies at once on screen and is written with the `updatedAt` it
 * was made on; when another console wrote first, the change is made again on
 * its notes and written once more, so neither side's change is lost. Another
 * console's write arrives as `sessions.diff_notes.changed` and is read again.
 * Held in the query cache (`['sessions.diff_notes', sessionKey]`).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef } from 'react'
import { parseNotes, type DiffNote } from '@/lib/diff-notes'

export interface NotesRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

interface Stored {
  notes: DiffNote[]
  updatedAt: number
}

export interface DiffNotes {
  notes: DiffNote[]
  loaded: boolean
  /** The gateway does not keep notes (older gateway): editing is off. */
  unsupported: boolean
  /** Apply *change* to the notes and save; rejects when the gateway refused it. */
  update(change: (notes: DiffNote[]) => DiffNote[]): Promise<void>
}

const CONFLICT = 'sessions.diff_notes_conflict'
const NONE: DiffNote[] = []

function readStored(raw: unknown): Stored {
  const r = (raw ?? {}) as { notes?: unknown; updatedAt?: unknown }
  return {
    notes: parseNotes(r.notes),
    updatedAt: typeof r.updatedAt === 'number' ? r.updatedAt : 0,
  }
}

function errorCode(error: unknown): unknown {
  return (error as { code?: unknown } | null)?.code
}

export function diffNotesKey(sessionKey: string): readonly unknown[] {
  return ['sessions.diff_notes', sessionKey]
}

export function useDiffNotes(rpc: NotesRpc, sessionKey: string): DiffNotes {
  const client = useQueryClient()
  const key = diffNotesKey(sessionKey)
  // What the gateway last confirmed for which session (the base of the next
  // write), and the writes queued behind each other.
  const confirmed = useRef<{ key: string; stored: Stored } | null>(null)
  const queue = useRef<Promise<void>>(Promise.resolve())
  const query = useQuery({
    queryKey: key,
    queryFn: async () => {
      const stored = readStored(await rpc.call('sessions.diff_notes.get', { sessionKey }))
      confirmed.current = { key: sessionKey, stored }
      return stored
    },
    retry: false,
    staleTime: Infinity,
  })
  useEffect(() => {
    const off = rpc.on('sessions.diff_notes.changed', (payload) => {
      const p = (payload ?? {}) as { sessionKey?: unknown; updatedAt?: unknown }
      const mine = confirmed.current?.key === sessionKey ? confirmed.current.stored : null
      if (p.sessionKey !== sessionKey || p.updatedAt === mine?.updatedAt) return
      void client.invalidateQueries({ queryKey: diffNotesKey(sessionKey) })
    })
    return off
  }, [rpc, sessionKey, client])

  const update = useCallback(
    (change: (notes: DiffNote[]) => DiffNote[]): Promise<void> => {
      const queryKey = diffNotesKey(sessionKey)
      // Read before the change shows: the base is what the gateway holds, never the change.
      const before = client.getQueryData<Stored>(queryKey) ?? { notes: [], updatedAt: 0 }
      const held = (): Stored =>
        confirmed.current?.key === sessionKey ? confirmed.current.stored : before
      client.setQueryData<Stored>(queryKey, { ...before, notes: change(before.notes) })
      const write = async () => {
        let base = held()
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            const stored = readStored(
              await rpc.call('sessions.diff_notes.set', {
                sessionKey,
                notes: change(base.notes),
                baseUpdatedAt: base.updatedAt,
              }),
            )
            confirmed.current = { key: sessionKey, stored }
            return
          } catch (error) {
            if (errorCode(error) !== CONFLICT || attempt > 0) throw error
            base = readStored(await rpc.call('sessions.diff_notes.get', { sessionKey }))
            confirmed.current = { key: sessionKey, stored: base }
          }
        }
      }
      const run = queue.current.then(write, write)
      queue.current = run.catch(() => undefined)
      // Either way the view shows what the gateway holds; a refusal is rethrown.
      return run.finally(() => client.setQueryData<Stored>(queryKey, held()))
    },
    [rpc, sessionKey, client],
  )

  return {
    notes: query.data?.notes ?? NONE,
    loaded: !query.isPending,
    unsupported: query.isError,
    update,
  }
}
