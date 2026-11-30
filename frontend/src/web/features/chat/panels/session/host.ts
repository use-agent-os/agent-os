import { useMemo } from 'react'
import {
  heldSessionsSubscription,
  type SessionPanelHost,
} from '@/lib/session-panel/use-session-children'
import { SESSIONS_QUERY_KEY, SESSIONS_REFRESH_MS, useSessionsList } from '@/web/shell/session-data'

/**
 * What the web console gives the shared Session tab hooks: the rail's own
 * session list (the fallback on a gateway without `sessions.children`), and
 * a `sessions.subscribe` held only while a Session tab is on screen.
 */
export function useWebSessionPanelHost(): SessionPanelHost {
  const list = useSessionsList()
  const { rows, isPending, isError, data, error, isFetching, refetch } = list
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
      subscription: heldSessionsSubscription,
      pollMs: SESSIONS_REFRESH_MS,
    }),
    [rows, isPending, isError, data, error, isFetching, refetch],
  )
}
