import {
  keepPreviousData,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useRpc } from '@/app/providers'
import { usePageVisible, useGatewayMethods } from '@/lib/gateway-methods'
import type { WsRpcClient } from '@/lib/ws-rpc'
import {
  childFromWire,
  childrenFromSessionList,
  type ChildrenPageWire,
  type SubagentChild,
} from './children'
import type { ListedSession } from './session-rows'
import { plain } from './text'
import {
  fileId,
  fileSignature,
  shownPath,
  type ChangedFileWire,
  type ChangesSummaryWire,
  type FileDiffWire,
} from './changes'

// The Session tab's data: the session's subagents (`sessions.children`, paged;
// the session list on a gateway without it) and its workspace changes
// (`checkpoints.summary`). Both refresh on the events that change them and on
// a poll while the tab is on screen.
//
// Shared by the web console and the desktop app. What differs between them
// is passed in (`SessionPanelHost`): where the session list comes from, and
// who owns the connection's `sessions.subscribe`.

export const CHILDREN_PAGE = 100
/** How often the changes summary is asked again while the tab is on screen. */
export const CHANGES_REFRESH_MS = 10_000
/** Events arrive in bursts (a child starting, its task rows); one refetch per burst. */
export const EVENT_SETTLE_MS = 250
/** How often the first page of children is read again while the tab is on screen. */
export const CHILDREN_REFRESH_MS = 5_000

export const childrenQueryKey = (key: string) => ['session-panel', 'children', key] as const
export const changesQueryKey = (key: string) => ['session-panel', 'changes', key] as const

/** A gateway from before a method answers METHOD_NOT_FOUND. */
export function methodMissing(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === 'METHOD_NOT_FOUND'
}

/**
 * A caller refused for this session (FORBIDDEN: an agent's connection asking
 * about another's). The method exists; it is an error to show, never a gap
 * to hide, and asking again will not change the answer.
 */
function refused(error: unknown): boolean {
  return methodMissing(error) || (error as { code?: unknown } | null)?.code === 'FORBIDDEN'
}

/**
 * The gateway does not know the session (`session.not_found`): a conversation
 * the panel is bound to before its first message is sent. Nothing is wrong and
 * nothing will change by asking again; it has no subagents yet.
 */
function sessionMissing(error: unknown): boolean {
  return (error as { details?: { code?: unknown } } | null)?.details?.code === 'session.not_found'
}

/** One page of `sessions.children`; a session the gateway has not seen yet has an empty one. */
export async function childrenPage(
  rpc: WsRpcClient,
  sessionKey: string,
  offset: number,
): Promise<ChildrenPageWire> {
  try {
    return await rpc.call<ChildrenPageWire>('sessions.children', {
      key: sessionKey,
      limit: CHILDREN_PAGE,
      offset,
    })
  } catch (error) {
    if (!sessionMissing(error)) throw error
    return { key: sessionKey, children: [], total: 0, offset, has_more: false }
  }
}

function offers(methods: readonly string[] | null, method: string): boolean {
  return methods ? methods.includes(method) : true
}

/* ── sessions.subscribe, once per connection ─────────────────────────── */

interface Subscription {
  count: number
  /** The gateway holds a subscription for this connection (as far as we know). */
  subscribed: boolean
  /** Every subscribe and unsubscribe runs in this order, one at a time. */
  chain: Promise<void>
  offHello: (() => void) | null
}

const subscriptions = new WeakMap<object, Subscription>()

function reconcile(rpc: WsRpcClient, entry: Subscription): void {
  entry.chain = entry.chain.then(async () => {
    if (entry.count > 0) {
      if (entry.subscribed) return
      await rpc.waitForConnection()
      // The last holder may have let go while the connection was coming up.
      if (entry.count === 0) return
      await rpc.call('sessions.subscribe', {})
      entry.subscribed = true
    } else if (entry.subscribed) {
      entry.subscribed = false
      await rpc.call('sessions.unsubscribe', {})
    }
  })
  entry.chain = entry.chain.catch(() => undefined)
}

/**
 * `sessions.changed` for a session other than the open one (its children)
 * only reaches connections that asked for every session's changes. Ask once
 * per connection while any holder needs it, again after a reconnect, and
 * stop asking when the last holder lets go. The two calls never overtake each
 * other, so letting go before the connection is up sends no unsubscribe ahead
 * of its subscribe, and a first hello does not subscribe twice.
 */
export function retainSessionsSubscription(rpc: WsRpcClient): () => void {
  let entry = subscriptions.get(rpc)
  if (!entry) {
    entry = { count: 0, subscribed: false, chain: Promise.resolve(), offHello: null }
    subscriptions.set(rpc, entry)
  }
  const held = entry
  held.count += 1
  if (held.count === 1) {
    // A new connection starts with no subscription.
    held.offHello = rpc.on('_hello', () => {
      held.subscribed = false
      reconcile(rpc, held)
    })
    reconcile(rpc, held)
  }
  let released = false
  return () => {
    if (released) return
    released = true
    held.count -= 1
    if (held.count > 0) return
    held.offHello?.()
    held.offHello = null
    reconcile(rpc, held)
  }
}

/**
 * Who asks the gateway for every session's `sessions.changed` (a child's
 * events reach only a connection that subscribed), and for how long.
 */
export interface SessionsSubscription {
  /**
   * Called while a Session tab is on screen and wants the events; the
   * function it returns is called when that tab no longer does.
   */
  retain(rpc: WsRpcClient): () => void
}

/**
 * The web console's: the tab itself subscribes while it is on screen and
 * unsubscribes when the last one lets go, so a console with no Session tab
 * open does not receive every session's events.
 */
export const heldSessionsSubscription: SessionsSubscription = {
  retain: retainSessionsSubscription,
}

/**
 * The desktop app's: the app subscribes for its whole life (its sidebar and
 * notifications need the events), so the tab only listens. It sends neither
 * `sessions.subscribe` nor, above all, `sessions.unsubscribe`: that would
 * silence the app's own subscription.
 */
export const ambientSessionsSubscription: SessionsSubscription = {
  retain: () => () => undefined,
}

/**
 * The client's own session list, for a gateway without `sessions.children`:
 * the rows it already holds and the query they came from.
 */
export interface SessionListSource {
  rows: readonly ListedSession[]
  isPending: boolean
  /** The list failed and there are no rows from before. */
  failed: boolean
  error: unknown
  isFetching: boolean
  refetch(): void
  /** The list's query key: invalidated when a child's event arrives. */
  queryKey: readonly unknown[]
}

/** What a client supplies to the Session tab's hooks. */
export interface SessionPanelHost {
  list: SessionListSource
  subscription: SessionsSubscription
  /** How often the first page of children is read again (default `CHILDREN_REFRESH_MS`). */
  pollMs?: number
}

/* ── Clock ────────────────────────────────────────────────────────────── */

/**
 * Now, in epoch ms, ticking every `stepMs` while `enabled` and the page is in
 * front; frozen (and no timer at all) otherwise. It reads the clock again when
 * it starts, so a value left from before is never shown.
 */
export function useNow(enabled: boolean, stepMs = 1000): number {
  const [now, setNow] = useState(() => Date.now())
  const visible = usePageVisible()
  const ticking = enabled && visible
  useEffect(() => {
    if (!ticking) return
    // eslint-disable-next-line react-hooks/set-state-in-effect -- re-read the external clock when ticking resumes, so a stale value is never shown
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), stepMs)
    return () => window.clearInterval(id)
  }, [ticking, stepMs])
  return now
}

/* ── Live refresh ─────────────────────────────────────────────────────── */

function frameKey(payload: unknown): string {
  const p = (payload ?? {}) as Record<string, unknown>
  const value = p.session_key ?? p.key ?? p.sessionKey
  return typeof value === 'string' ? value : ''
}

/** Debounced invalidation of a few query keys. */
function settler(queryClient: QueryClient, keys: () => readonly (readonly unknown[])[]) {
  let timer: ReturnType<typeof setTimeout> | null = null
  return {
    poke() {
      if (timer) return
      timer = setTimeout(() => {
        timer = null
        for (const queryKey of keys()) void queryClient.invalidateQueries({ queryKey })
      }, EVENT_SETTLE_MS)
    },
    cancel() {
      if (timer) clearTimeout(timer)
      timer = null
    },
  }
}

/* ── Subagents ────────────────────────────────────────────────────────── */

export type LoadPhase = 'loading' | 'error' | 'ready'

export interface SessionChildren {
  children: SubagentChild[]
  /** Every child the gateway knows, including pages not loaded yet. */
  total: number
  hasMore: boolean
  loadingMore: boolean
  loadMore(): void
  phase: LoadPhase
  error: unknown
  retry(): void
  retrying: boolean
  /** `rpc`: sessions.children; `list`: derived from sessions.list (an older gateway). */
  source: 'rpc' | 'list'
}

/**
 * The subagents `sessionKey` spawned, in spawn order. Pages of
 * `sessions.children` load on request; a gateway without it falls back to
 * the session list's rows that name this session as their parent.
 *
 * Refreshes when a child's `sessions.changed` arrives (matched by its
 * `parent_session_key`, or by a key already listed), when this session's turn
 * spawns a child or hears one finish, and every few seconds while `active`.
 */
export function useSessionChildren(
  sessionKey: string,
  active: boolean,
  host: SessionPanelHost,
): SessionChildren {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const methods = useGatewayMethods()
  const visible = usePageVisible()
  const live = active && visible
  const { list, subscription, pollMs = CHILDREN_REFRESH_MS } = host
  const listKey = list.queryKey
  // What a poll was refused with: an error to show, and no more asks until
  // Retry (or another session).
  const [pollRefusal, setPollRefusal] = useState<unknown>(null)

  const query = useInfiniteQuery({
    queryKey: childrenQueryKey(sessionKey),
    enabled: offers(methods, 'sessions.children'),
    initialPageParam: 0,
    queryFn: async ({ pageParam }) => {
      await rpc.waitForConnection()
      return childrenPage(rpc, sessionKey, pageParam)
    },
    getNextPageParam: (last) =>
      last?.has_more ? (last.offset ?? 0) + (last.children?.length ?? 0) : undefined,
    retry: (count, error) => !refused(error) && count < 2,
  })

  const viaRpc =
    offers(methods, 'sessions.children') && !(query.isError && methodMissing(query.error))

  const children = useMemo(() => {
    if (!viaRpc) return childrenFromSessionList(list.rows, sessionKey)
    const seen = new Set<string>()
    const rows: SubagentChild[] = []
    for (const page of query.data?.pages ?? []) {
      for (const row of page?.children ?? []) {
        if (typeof row?.key !== 'string' || seen.has(row.key)) continue
        seen.add(row.key)
        rows.push(childFromWire(row))
      }
    }
    return rows
  }, [viaRpc, list.rows, sessionKey, query.data])

  // Which keys are this session's children, for events that do not say.
  const known = useRef<ReadonlySet<string>>(new Set())
  useEffect(() => {
    known.current = new Set(children.map((child) => child.key))
  }, [children])

  // A client may build the key anew each render; the listeners read the latest.
  const listKeyRef = useRef(listKey)
  useEffect(() => {
    listKeyRef.current = listKey
  })

  // Refused on the first load, on a refetch or on a poll: the rows on screen
  // are no longer this caller's to see, so the error replaces them.
  const refusal = viaRpc ? (pollRefusal ?? (refused(query.error) ? query.error : null)) : null
  const blocked = refusal !== null
  useEffect(() => {
    if (!live || blocked) return
    const release = offers(methods, 'sessions.subscribe') ? subscription.retain(rpc) : null
    const settle = settler(queryClient, () => [
      childrenQueryKey(sessionKey),
      ...(viaRpc ? [] : [listKeyRef.current]),
    ])
    const offs = [
      rpc.on('sessions.changed', (payload) => {
        const p = (payload ?? {}) as { key?: unknown; parent_session_key?: unknown }
        const key = typeof p.key === 'string' ? p.key : ''
        if (p.parent_session_key === sessionKey || (key && known.current.has(key))) settle.poke()
      }),
      // No event fires when a child is merely queued: the spawn's own result is the signal.
      rpc.on('session.event.tool_result', (payload) => {
        const p = (payload ?? {}) as { tool_name?: unknown }
        if (frameKey(payload) === sessionKey && p.tool_name === 'sessions_spawn') settle.poke()
      }),
      rpc.on('session.event.subagent_completion', (payload) => {
        if (frameKey(payload) === sessionKey) settle.poke()
      }),
    ]
    return () => {
      settle.cancel()
      for (const off of offs) off()
      release?.()
    }
  }, [live, blocked, rpc, queryClient, sessionKey, methods, viaRpc, subscription])

  // A poll asks for the first page only and swaps it in: the later pages are
  // read when they are asked for and when an event invalidates the lot.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query
  const polling = live && viaRpc && !blocked
  useEffect(() => {
    if (!polling) return
    const id = window.setInterval(() => {
      if (queryClient.isFetching({ queryKey: childrenQueryKey(sessionKey) }) > 0) return
      void childrenPage(rpc, sessionKey, 0)
        .then((page) =>
          queryClient.setQueryData<InfiniteData<ChildrenPageWire, number>>(
            childrenQueryKey(sessionKey),
            (old) => (old ? { ...old, pages: [page, ...old.pages.slice(1)] } : old),
          ),
        )
        .catch((error: unknown) => {
          if (refused(error)) setPollRefusal(error)
        })
    }, pollMs)
    return () => window.clearInterval(id)
  }, [polling, rpc, queryClient, sessionKey, pollMs])

  // One function for the life of the hook, so an observer on it is not rebuilt each render.
  const more = useRef({ viaRpc, hasNextPage, isFetchingNextPage, fetchNextPage })
  useEffect(() => {
    more.current = { viaRpc, hasNextPage, isFetchingNextPage, fetchNextPage }
  })
  const loadMore = useCallback(() => {
    const m = more.current
    if (m.viaRpc && m.hasNextPage && !m.isFetchingNextPage) void m.fetchNextPage()
  }, [])

  const first = query.data?.pages[0]
  let phase: LoadPhase
  if (!viaRpc) phase = list.isPending ? 'loading' : list.failed ? 'error' : 'ready'
  else if (query.isPending) phase = 'loading'
  else phase = blocked || (query.isError && !query.data) ? 'error' : 'ready'

  return {
    children,
    total: viaRpc ? Math.max(Number(first?.total ?? 0), children.length) : children.length,
    hasMore: viaRpc && query.hasNextPage,
    loadingMore: viaRpc && query.isFetchingNextPage,
    loadMore,
    phase,
    error: viaRpc ? (refusal ?? query.error) : list.error,
    retry: () => {
      if (!viaRpc) return void list.refetch()
      // The refusal stays on screen until the gateway has answered again.
      void query.refetch().then(() => setPollRefusal(null))
    },
    retrying: viaRpc ? query.isFetching : list.isFetching,
    source: viaRpc ? 'rpc' : 'list',
  }
}

/* ── Workspace changes ────────────────────────────────────────────────── */

export interface SessionChanges {
  /** False on a gateway without `checkpoints.summary`: the row is hidden. */
  supported: boolean
  summary: ChangesSummaryWire | undefined
  phase: LoadPhase
  error: unknown
  retry(): void
  retrying: boolean
  /** Ask again past the gateway's short cache (the Refresh button). */
  refresh(): void
  /** A `refresh()` is under way: the user's own ask, never a poll or an event's refetch. */
  refreshing: boolean
}

/**
 * What the session changed in its workspace since its first checkpoint.
 * Refreshes after each of the session's tool results (a write, an edit) and
 * every few seconds while `active`; the gateway caches it briefly.
 */
export function useSessionChanges(sessionKey: string, active: boolean): SessionChanges {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const methods = useGatewayMethods()
  const visible = usePageVisible()
  const live = active && visible
  const offered = offers(methods, 'checkpoints.summary')
  const [refreshing, setRefreshing] = useState(false)

  const query = useQuery({
    queryKey: changesQueryKey(sessionKey),
    enabled: offered,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<ChangesSummaryWire>('checkpoints.summary', { key: sessionKey })
    },
    retry: (count, error) => !refused(error) && count < 2,
    refetchInterval: (q) => (live && !refused(q.state.error) ? CHANGES_REFRESH_MS : false),
    refetchIntervalInBackground: false,
  })

  useEffect(() => {
    if (!live || !offered || refused(query.error)) return
    const settle = settler(queryClient, () => [changesQueryKey(sessionKey)])
    const offs = ['session.event.tool_result', 'session.event.done'].map((event) =>
      rpc.on(event, (payload) => {
        if (frameKey(payload) === sessionKey) settle.poke()
      }),
    )
    return () => {
      settle.cancel()
      for (const off of offs) off()
    }
  }, [live, offered, query.error, rpc, queryClient, sessionKey])

  return {
    supported: offered && !(query.isError && methodMissing(query.error)),
    summary: query.data,
    phase: query.isPending ? 'loading' : query.isError && !query.data ? 'error' : 'ready',
    error: query.error,
    retry: () => void query.refetch(),
    retrying: query.isFetching,
    refreshing,
    refresh: () => {
      setRefreshing(true)
      void queryClient
        .fetchQuery({
          queryKey: changesQueryKey(sessionKey),
          queryFn: () =>
            rpc.call<ChangesSummaryWire>('checkpoints.summary', {
              key: sessionKey,
              refresh: true,
            }),
          staleTime: 0,
        })
        .catch(() => undefined)
        // The open diff is read again too, though its key (status and counts) did not change.
        .finally(() => {
          setRefreshing(false)
          return queryClient.invalidateQueries({ queryKey: diffQueriesKey(sessionKey) })
        })
    },
  }
}

const diffQueriesKey = (key: string) => ['session-panel', 'diff', key] as const

/**
 * A file's diff, keyed by what it depends on (the file and its status and
 * counts), not by when the summary was computed: the summary is recomputed
 * every few seconds and the open diff must not reload each time.
 */
export const diffQueryKey = (key: string, file: string, signature: string) =>
  [...diffQueriesKey(key), file, signature] as const

/**
 * One changed file's unified diff (`checkpoints.diff`), between the same two
 * trees as the summary. A binary file is not asked for. The diff on screen
 * stays, scroll and all, while a changed file's is read again.
 */
export function useFileDiff(sessionKey: string, file: ChangedFileWire) {
  const rpc = useRpc()
  return useQuery({
    queryKey: diffQueryKey(sessionKey, fileId(file), fileSignature(file)),
    enabled: !file.binary,
    queryFn: () => readFileDiff(rpc, sessionKey, file),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
    retry: false,
  })
}

async function readFileDiff(
  rpc: WsRpcClient,
  sessionKey: string,
  file: ChangedFileWire,
): Promise<FileDiffWire> {
  await rpc.waitForConnection()
  return rpc.call<FileDiffWire>('checkpoints.diff', {
    key: sessionKey,
    path: file.path,
    ...(file.root ? { root: file.root } : {}),
  })
}

/**
 * Reads, fresh, the diffs a send of line notes is placed against
 * (`placeNotes`): each listed file's diff text by the path a note names
 * (`shownPath`), through the same cache as the open file's. A file whose diff
 * cannot be read now is null; a path that is not among *files*, or that the
 * gateway no longer counts among the changes, is absent.
 */
export function useNoteDiffs(
  sessionKey: string,
  files: readonly ChangedFileWire[],
): (paths: readonly string[]) => Promise<Map<string, string | null>> {
  const rpc = useRpc()
  const client = useQueryClient()
  return useCallback(
    async (paths) => {
      const found = new Map<string, string | null>()
      await Promise.all(
        [...new Set(paths)].map(async (path) => {
          const file = files.find((f) => shownPath(f) === path)
          if (!file) return
          if (file.binary) {
            found.set(path, null)
            return
          }
          try {
            const diff = await client.fetchQuery({
              queryKey: diffQueryKey(sessionKey, fileId(file), fileSignature(file)),
              queryFn: () => readFileDiff(rpc, sessionKey, file),
              staleTime: 0,
              retry: false,
            })
            found.set(path, diff.available === false || diff.binary ? null : plain(diff.text ?? ''))
          } catch (error) {
            if (!diffGone(error)) found.set(path, null)
          }
        }),
      )
      return found
    },
    [rpc, client, sessionKey, files],
  )
}

/** The gateway no longer counts this file among the changes (`checkpoints.unknown_path`). */
export function diffGone(error: unknown): boolean {
  return (
    (error as { details?: { code?: unknown } } | null)?.details?.code === 'checkpoints.unknown_path'
  )
}
