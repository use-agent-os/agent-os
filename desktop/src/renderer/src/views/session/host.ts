import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { useRpc } from '@/app/providers'
import type { ListedSession } from '@/lib/session-panel/session-rows'
import {
  ambientSessionsSubscription,
  type SessionPanelHost,
} from '@/lib/session-panel/use-session-children'
import { useConnection } from '@/stores/connection'
import { SESSIONS_QUERY_KEY, sessionsQuery, type SessionsList } from '~/stores/sessions'

/**
 * What the desktop gives the shared Session tab hooks.
 *
 * The session list is the sidebar's own query (the same cache entry, so no
 * second `sessions.list`): the fallback on an engine without
 * `sessions.children`.
 *
 * The subscription is the app's: `useSessions` asks for every session's
 * changes on each connect and keeps them for the life of the app, because
 * the sidebar and the reply-finished notifications need them. The tab only
 * listens (`ambientSessionsSubscription`); it never sends
 * `sessions.unsubscribe`, which would silence both.
 */
export function useDesktopSessionPanelHost(): SessionPanelHost {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  const query = useQuery<SessionsList>({ ...sessionsQuery(rpc), enabled: connected })
  const { data, isPending, isError, error, isFetching, refetch } = query
  const rows = useMemo(
    () =>
      (data?.sessions ?? []).filter(
        (row): row is ListedSession => typeof row.key === 'string' && row.key !== '',
      ),
    [data],
  )
  return useMemo(
    () => ({
      list: {
        rows,
        isPending,
        failed: isError && !data,
        error,
        isFetching,
        refetch: () => void refetch(),
        queryKey: SESSIONS_QUERY_KEY,
      },
      subscription: ambientSessionsSubscription,
    }),
    [rows, isPending, isError, data, error, isFetching, refetch],
  )
}
