import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'
import { useRpc } from '@/app/providers'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { sessionName, sessionRunStatus, type RawSession } from '@/views/sessions/logic'
import { useConnection } from '@/stores/connection'
import { t } from '~/i18n'
import { shownSessionName } from '~/lib/session-name'

export interface SessionsList {
  sessions?: RawSession[]
  count?: number
}

/** One sidebar row, derived from a gateway session record. */
export interface SessionRow {
  key: string
  title: string
  /** Last activity, epoch ms (0 when unknown). */
  updatedAt: number
  /** A turn is queued or running in this session right now. */
  live: boolean
  raw: RawSession
}

/** The session list's query: the sidebar's, and whoever else reads the same rows. */
export const SESSIONS_QUERY_KEY = ['sessions'] as const
/** How many sessions the list holds: the newest, plus every pinned one. */
export const SESSIONS_LIST_WINDOW = 200
const SESSIONS_POLL_MS = 30_000

/** The options every reader of the list shares, so they share one cache entry. */
export function sessionsQuery(rpc: Pick<WsRpcClient, 'call' | 'waitForConnection'>) {
  return {
    queryKey: SESSIONS_QUERY_KEY,
    queryFn: async (): Promise<SessionsList> => {
      await rpc.waitForConnection()
      // includePinned: a pinned session stays listed however old it is.
      return rpc.call<SessionsList>('sessions.list', {
        limit: SESSIONS_LIST_WINDOW,
        includePinned: true,
      })
    },
    refetchInterval: SESSIONS_POLL_MS,
    refetchOnWindowFocus: true,
  } as const
}

/** Events after which the list is stale: rows appear, rename, or change run state. */
const INVALIDATING_EVENTS = [
  'sessions.changed',
  'task.queued',
  'task.running',
  'task.succeeded',
  'task.failed',
  'task.timeout',
  'task.abandoned',
  'task.blocked',
  'task.cancelled',
  '_hello',
]

function toEpochMs(value: unknown): number {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value < 1e12 ? value * 1000 : value
  }
  if (typeof value === 'string' && value.trim()) {
    const numeric = Number(value)
    if (Number.isFinite(numeric)) return numeric < 1e12 ? numeric * 1000 : numeric
    const parsed = Date.parse(value)
    return Number.isFinite(parsed) ? parsed : 0
  }
  return 0
}

/** The gateway has this session pinned (the Pinned section, on every client). */
export function isPinned(row: SessionRow): boolean {
  return row.raw.pinned === true
}

export function toSessionRow(raw: RawSession): SessionRow {
  const key = String(raw.key || '')
  const status = sessionRunStatus(raw)
  return {
    key,
    title:
      shownSessionName(sessionName(raw)) ||
      String(raw.derived_title || raw.derivedTitle || raw.subject || '') ||
      t('chat.untitled'),
    updatedAt: toEpochMs(raw.updated_at ?? raw.updatedAt),
    live: status === 'running' || status === 'queued',
    raw,
  }
}

/**
 * The gateway's session list as sidebar rows. Refetched on every session or
 * task event and on reconnect, plus a slow poll as a backstop for events the
 * gateway does not broadcast (e.g. a session renamed by another client).
 */
export function useSessions(): {
  rows: SessionRow[]
  loading: boolean
  error: string | null
} {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connected = useConnection((s) => s.state === 'connected')

  const query = useQuery<SessionsList>({ ...sessionsQuery(rpc), enabled: connected })

  // `sessions.changed` for sessions other than the one on screen only reaches
  // connections that asked for the list topic. Ask on every (re)connect, and
  // never unsubscribe: notifications and this list need the events for as long
  // as the app runs. The workspace panel's Session tab listens to this same
  // subscription (views/session/host.ts) and must not manage one of its own.
  useEffect(() => {
    if (!connected) return
    let cancelled = false
    rpc
      .waitForConnection()
      .then(() => (cancelled ? undefined : rpc.call('sessions.subscribe', {})))
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [rpc, connected])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null
    const invalidate = () => {
      // Task events arrive in bursts; one refetch per burst is plenty.
      if (timer) return
      timer = setTimeout(() => {
        timer = null
        void queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
      }, 150)
    }
    const offs = INVALIDATING_EVENTS.map((event) => rpc.on(event, invalidate))
    return () => {
      offs.forEach((off) => off())
      if (timer) clearTimeout(timer)
    }
  }, [rpc, queryClient])

  const rows = useMemo(
    () =>
      (query.data?.sessions ?? [])
        .map(toSessionRow)
        .filter((row) => row.key)
        .sort((a, b) => b.updatedAt - a.updatedAt),
    [query.data],
  )

  return {
    rows,
    loading: connected && query.isPending,
    error: query.error
      ? query.error instanceof Error
        ? query.error.message
        : String(query.error)
      : null,
  }
}
