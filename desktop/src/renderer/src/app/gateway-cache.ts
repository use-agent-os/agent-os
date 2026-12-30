import type { Query, QueryClient } from '@tanstack/react-query'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import { SESSIONS_QUERY_KEY } from '~/stores/sessions'

/**
 * The sidebar's lists, which only the gateway can fill. Exact keys: a
 * session's own queries under `['sessions', …]` are not the sidebar's.
 */
export const GATEWAY_LIST_KEYS = [SESSIONS_QUERY_KEY] as const

/**
 * All that is read of GitHub work, by the first part of each key. Written out
 * here, as the shared module that names them (`@/lib/github/use-work`) brings
 * its whole catalog along, and this one loads at startup.
 */
export const GITHUB_WORK_KEYS = [['github-work'], ['github-work-patch']] as const

/** Which gateway it is, as far as GitHub work tells: the one answer that names a repository. */
export const GITHUB_STATUS_KEY = ['github-work', 'status'] as const

/**
 * Whether *after* can be the answer of the gateway that gave *before*. An address does
 * not say so: behind an SSH tunnel it is the same for every machine, and the hello names
 * none. The repository and the account do. A gateway that knows its account keeps it.
 */
export function sameGateway(before: WorkStatusResult, after: WorkStatusResult): boolean {
  const repo = (status: WorkStatusResult) => status.repo?.toLowerCase() ?? null
  return (
    repo(before) === repo(after) &&
    (before.accountLogin == null || before.accountLogin === after.accountLogin)
  )
}

/** The changes of the code: what is decided on has to be read over the present connection. */
export const GITHUB_CHANGES_KEY = ['github-work', 'changes'] as const

/**
 * Drop what the last gateway reported once there is no gateway to ask. The
 * list queries are disabled while disconnected, so they would otherwise keep
 * drawing the old sessions until a gateway answered again.
 * Resetting (not removing) notifies the sidebar's observers at once, and a
 * disabled query is not refetched; the next connection's `_hello` refills
 * them.
 */
export function clearGatewayLists(queryClient: QueryClient): void {
  for (const queryKey of GATEWAY_LIST_KEYS) {
    void queryClient.resetQueries({ queryKey, exact: true })
  }
  clearGitHubWork(queryClient)
}

/**
 * Drop everything that was read of GitHub work. Query by query, because
 * `resetQueries` would read those on screen again at once: that request would
 * wait for the next connection and be sent to a gateway that may not know it.
 * *keep*: the one answer that is the new gateway's already.
 */
export function clearGitHubWork(queryClient: QueryClient, keep?: Query): void {
  for (const queryKey of GITHUB_WORK_KEYS) {
    for (const query of queryClient.getQueryCache().findAll({ queryKey })) {
      if (query !== keep) query.reset()
    }
  }
}
