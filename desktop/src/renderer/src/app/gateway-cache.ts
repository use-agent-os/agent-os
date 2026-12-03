import type { QueryClient } from '@tanstack/react-query'
import { SESSIONS_QUERY_KEY } from '~/stores/sessions'

/**
 * The sidebar's lists, which only the gateway can fill. Exact keys: a
 * session's own queries under `['sessions', …]` are not the sidebar's.
 */
export const GATEWAY_LIST_KEYS = [SESSIONS_QUERY_KEY, ['projects']] as const

/**
 * Drop what the last gateway reported once there is no gateway to ask. The
 * list queries are disabled while disconnected, so they would otherwise keep
 * drawing the old projects and sessions until a gateway answered again.
 * Resetting (not removing) notifies the sidebar's observers at once, and a
 * disabled query is not refetched; the next connection's `_hello` refills
 * them.
 */
export function clearGatewayLists(queryClient: QueryClient): void {
  for (const queryKey of GATEWAY_LIST_KEYS) {
    void queryClient.resetQueries({ queryKey, exact: true })
  }
}
