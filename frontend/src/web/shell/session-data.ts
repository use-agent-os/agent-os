import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useSyncExternalStore } from 'react'
import { create } from 'zustand'
import { useRpc } from '@/app/providers'
import { usePendingQuestions } from '@/lib/pending-questions'
import type { ChatHistoryResult } from '@/lib/protocol/chat.generated'
import type { WsRpcClient } from '@/lib/ws-rpc'
import {
  parseSingleDeleteResult,
  SESSIONS_LIST_LIMIT,
  type DeleteResult,
} from '@/views/sessions/logic'
import type { SessionRow } from './session-list'
import { useShell } from './shell-store'

// The live Sessions list (D6, shell spec "Live session list"): one React Query
// cache filled by sessions.list, invalidated by `sessions.changed`, refetched
// every 5 s while the tab is visible, plus provisional rows for sessions this
// tab is creating.

export const SESSIONS_QUERY_KEY = ['sessions', 'list'] as const
export const SESSIONS_REFRESH_MS = 5_000
/**
 * `sessions.changed` of any session reaches a connection that subscribed to
 * all of them (the Session tab does), and each refetch is the whole list: a
 * burst of events refetches at once, then once more when its window closes.
 */
export const SESSIONS_CHANGED_THROTTLE_MS = 1_500
/** Slack for a session created while a list was in flight. */
const LIST_RACE_MS = 10_000

interface SessionsListResponse {
  sessions?: SessionRow[]
  total?: unknown
}

/** The shared sessions cache: the listed rows plus the gateway's own count. */
export interface SessionsListData {
  rows: SessionRow[]
  /** Every stored session, as `sessions.list` reported it; null if it did not. */
  total: number | null
}

export async function fetchSessions(rpc: WsRpcClient): Promise<SessionsListData> {
  await rpc.waitForConnection()
  // includePinned: a pinned session stays listed however far it has fallen
  // behind the newest `limit` rows, so the Pinned section never loses one.
  const data = await rpc.call<SessionsListResponse>('sessions.list', {
    limit: SESSIONS_LIST_LIMIT,
    includePinned: true,
  })
  const total = data?.total
  return {
    rows: (data?.sessions ?? []).filter((row): row is SessionRow => typeof row?.key === 'string'),
    // Null from a gateway that does not report a total (or reports a bogus one).
    total: typeof total === 'number' && Number.isFinite(total) && total >= 0 ? total : null,
  }
}

/**
 * Run `run` for `sessions.changed`, leading edge: the first event runs it at
 * once, and the events of the next `SESSIONS_CHANGED_THROTTLE_MS` collapse
 * into one trailing run when the window closes (which opens the next window).
 * Returns the unsubscribe, which also drops a pending run.
 */
export function onSessionsChanged(rpc: WsRpcClient, run: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined
  let pending = false
  // Runs for what arrived, and keeps a window open only while something did.
  const tick = () => {
    timer = pending ? setTimeout(tick, SESSIONS_CHANGED_THROTTLE_MS) : undefined
    if (pending) run()
    pending = false
  }
  const off = rpc.on('sessions.changed', () => {
    pending = true
    if (!timer) tick()
  })
  return () => {
    off()
    clearTimeout(timer)
  }
}

function subscribeVisibility(onChange: () => void): () => void {
  document.addEventListener('visibilitychange', onChange)
  return () => document.removeEventListener('visibilitychange', onChange)
}

export function useDocumentVisible(): boolean {
  return useSyncExternalStore(
    subscribeVisibility,
    () => document.visibilityState !== 'hidden',
    () => true,
  )
}

interface ProvisionalState {
  rows: SessionRow[]
  add(row: SessionRow): void
  remove(key: string): void
}

export const useProvisionalSessions = create<ProvisionalState>((set) => ({
  rows: [],
  add: (row) => set((s) => ({ rows: [...s.rows.filter((r) => r.key !== row.key), row] })),
  remove: (key) => set((s) => ({ rows: s.rows.filter((r) => r.key !== key) })),
}))

export function useSessionsList() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const visible = useDocumentVisible()
  const query = useQuery({
    queryKey: SESSIONS_QUERY_KEY,
    queryFn: () => fetchSessions(rpc),
    refetchInterval: visible ? SESSIONS_REFRESH_MS : false,
    refetchIntervalInBackground: false,
  })

  // A pending question whose session is gone can never be answered: keep the
  // questions to sessions that still exist, so the rail badge and the Inbox
  // drop them wherever the session was deleted. Only a complete list can
  // prove a session gone, so a list cut at the limit prunes nothing.
  const { data, dataUpdatedAt, isSuccess } = query
  useEffect(() => {
    if (!isSuccess || !data || data.rows.length >= SESSIONS_LIST_LIMIT) return
    usePendingQuestions
      .getState()
      .retainSessions(new Set(data.rows.map((r) => r.key)), dataUpdatedAt - LIST_RACE_MS)
  }, [data, dataUpdatedAt, isSuccess])

  useEffect(
    () =>
      onSessionsChanged(rpc, () => {
        void queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
      }),
    [rpc, queryClient],
  )

  const provisional = useProvisionalSessions((s) => s.rows)
  const rows = useMemo(() => {
    const listed = query.data?.rows ?? []
    const known = new Set(listed.map((r) => r.key))
    return [...provisional.filter((r) => !known.has(r.key)), ...listed]
  }, [query.data, provisional])

  return { ...query, rows }
}

export interface CreateSessionParams {
  agentId: string
  displayName?: string
}

let provisionalSeq = 0

/**
 * Create a session with an immediate provisional row. The row is replaced by
 * the listed one on success and removed if creation fails.
 */
export async function createSessionOptimistic(
  rpc: WsRpcClient,
  queryClient: QueryClient,
  params: CreateSessionParams,
): Promise<string> {
  const provisionalKey = `agent:${params.agentId}:webchat:~provisional-${++provisionalSeq}`
  const store = useProvisionalSessions.getState()
  store.add({
    key: provisionalKey,
    agent_id: params.agentId,
    display_name: params.displayName,
    updated_at: Date.now(),
    provisional: true,
  })
  try {
    const result = await rpc.call<{ key?: string }>('sessions.create', {
      agentId: params.agentId,
      ...(params.displayName ? { displayName: params.displayName } : {}),
    })
    if (!result?.key) throw new Error('sessions.create returned no key')
    await queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
    return result.key
  } finally {
    useProvisionalSessions.getState().remove(provisionalKey)
  }
}

/**
 * Best-effort cleanup of an abandoned session created before its first
 * message. Opening, pinning or naming the chat keeps it. A failed or
 * refused delete leaves the row in the list.
 */
export async function discardEmptySession(
  rpc: WsRpcClient,
  queryClient: QueryClient,
  key: string,
): Promise<void> {
  // Remember an open even if the user leaves again before history arrives.
  let opened = useShell.getState().openSession === key
  const unsubscribe = useShell.subscribe((state) => {
    if (state.openSession === key) opened = true
  })
  const adopted = () => {
    const row = queryClient
      .getQueryData<SessionsListData>(SESSIONS_QUERY_KEY)
      ?.rows.find((r) => r.key === key)
    return opened || row?.pinned || row?.display_name || row?.displayName
  }
  try {
    if (adopted()) return
    const history = await rpc.call<ChatHistoryResult>('chat.history', {
      sessionKey: key,
      limit: 1,
      includeCanonical: false,
      includeSummaries: false,
    })
    if (!Array.isArray(history?.messages) || history.messages.length > 0) return
    if (history.in_flight_run || history.pending_inputs?.length) return
    // The user may have opened, pinned or renamed it during the read.
    if (adopted()) return
    const res = await rpc.call<DeleteResult>('sessions.delete', { key })
    if (!parseSingleDeleteResult(res, key).ok) return
    queryClient.setQueryData<SessionsListData>(SESSIONS_QUERY_KEY, (prev) =>
      prev?.rows.some((r) => r.key === key)
        ? {
            rows: prev.rows.filter((r) => r.key !== key),
            total: prev.total === null ? null : Math.max(0, prev.total - 1),
          }
        : prev,
    )
    void queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
  } catch {
    // Still listed: the user can delete it from the list.
  } finally {
    unsubscribe()
  }
}

interface AgentsListResponse {
  agents?: {
    id?: string
    name?: string
    description?: string | null
    model?: string | null
    enabled?: boolean
    isBuiltin?: boolean
  }[]
  default?: string
  defaultAgent?: string
}

export interface AgentOption {
  id: string
  name: string
  description?: string
  model?: string
  /** False for an agent switched off in the registry. */
  enabled?: boolean
}

export const AGENTS_QUERY_KEY = ['agents', 'list'] as const

export function useAgents() {
  const rpc = useRpc()
  const query = useQuery({
    queryKey: AGENTS_QUERY_KEY,
    queryFn: async (): Promise<AgentOption[]> => {
      await rpc.waitForConnection()
      const data = await rpc.call<AgentsListResponse>('agents.list', {})
      return (data?.agents ?? [])
        .filter(
          (a): a is NonNullable<AgentsListResponse['agents']>[number] & { id: string } =>
            typeof a?.id === 'string' && !!a.id,
        )
        .map((a) => ({
          id: a.id,
          name: a.name || a.id,
          ...(a.description ? { description: a.description } : {}),
          ...(a.model ? { model: a.model } : {}),
          ...(typeof a.enabled === 'boolean' ? { enabled: a.enabled } : {}),
        }))
    },
    staleTime: 30_000,
  })

  // An agent that is gone filters nothing any more, nor is it New session's.
  const { data } = query
  useEffect(() => {
    const { filters, setFilters } = useShell.getState()
    if (filters.agent && data && !data.some((a) => a.id === filters.agent))
      setFilters({ agent: null })
  }, [data])

  return query
}
