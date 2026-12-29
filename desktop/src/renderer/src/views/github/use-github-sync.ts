import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { create } from 'zustand'
import { useRpc } from '@/app/providers'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { clearGitHubWork, GITHUB_WORK_KEYS } from '~/app/gateway-cache'
import { useGateway } from '~/stores/gateway'

/** The one method the page cannot be without; an older gateway has none of `work.*`. */
const NEEDED = 'work.status'

/** Which gateway the page is about. */
export const useGitHubGateway = create<{
  /** Counts the changes to another gateway: what the page holds belongs to one of them. */
  epoch: number
  /** The app went to another gateway, and that one has not said hello yet. */
  awaited: boolean
}>(() => ({ epoch: 0, awaited: false }))

/**
 * Whether the gateway has GitHub work at all, on or off. A list of methods that is
 * not known yet counts as no, and so does the list of the last gateway, which the
 * client keeps until the next one answers. Over a lost connection it stays as it was.
 */
export function useGitHubOffered(): boolean {
  const listed = useGatewayMethods()?.includes(NEEDED) ?? false
  const awaited = useGitHubGateway((s) => s.awaited)
  return listed && !awaited
}

/**
 * What the shared reading of GitHub work leaves to the app around it: a new
 * connection. Every answer is read again then, as events were missed meanwhile. When
 * the app went to another gateway, everything the last one said is dropped first, so
 * none of it is shown as the new one's. Called once, by the shell: the page is not
 * always open, and its answers outlive it for a while.
 */
export function useGitHubSync(): void {
  const rpc = useRpc()
  const queryClient = useQueryClient()

  // The address the app is pointed at changes first, long before a gateway answers there.
  const url = useGateway((s) => s.status.url)
  const pointedAt = useRef(url)
  useEffect(() => {
    // No address while the gateway is stopped: started again, it is the same one.
    if (url === null || url === pointedAt.current) return
    const first = pointedAt.current === null
    pointedAt.current = url
    if (first) return
    clearGitHubWork(queryClient)
    useGitHubGateway.setState((s) => ({ epoch: s.epoch + 1, awaited: true }))
  }, [url, queryClient])

  useEffect(
    () =>
      rpc.on('_hello', () => {
        useGitHubGateway.setState({ awaited: false })
        // The page is on its way out where the new gateway has nothing for it.
        if (!rpc.methods?.includes(NEEDED)) return clearGitHubWork(queryClient)
        for (const queryKey of GITHUB_WORK_KEYS) void queryClient.invalidateQueries({ queryKey })
      }),
    [rpc, queryClient],
  )
}
