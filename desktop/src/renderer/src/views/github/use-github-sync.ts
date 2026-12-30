import { hashKey, useQueryClient, type Query } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react'
import { create } from 'zustand'
import { useRpc } from '@/app/providers'
import { useGatewayMethods } from '@/lib/gateway-methods'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import {
  clearGitHubWork,
  GITHUB_CHANGES_KEY,
  GITHUB_STATUS_KEY,
  GITHUB_WORK_KEYS,
} from '~/app/gateway-cache'
import { useGateway } from '~/stores/gateway'

/** The one method the page cannot be without; an older gateway has none of `work.*`. */
const NEEDED = 'work.status'

/** Which gateway the page is about. */
export const useGitHubGateway = create<{
  /** Counts the changes to another gateway: what the page holds belongs to one of them. */
  epoch: number
  /** The app went to another gateway, and that one has not said hello yet. */
  awaited: boolean
  /** Connected again, and it is not known yet whether to the gateway the page is about. */
  checking: boolean
  /** Counts the connections: what was read over the last one may be old by now. */
  hellos: number
}>(() => ({ epoch: 0, awaited: false, checking: false, hellos: 0 }))

/** How often each answer had been read when the app connected last. */
const readBefore = new WeakMap<Query, number>()

/**
 * Whether what is known at *queryKey* was read over this connection. A read that never
 * ends is why this has to be asked: until it does, the old answer stays on the page.
 */
export function useReadAgain(queryKey: readonly string[]): boolean {
  const cache = useQueryClient().getQueryCache()
  const hash = hashKey(queryKey)
  useGitHubGateway((s) => s.hellos)
  return useSyncExternalStore(
    useCallback((onChange) => cache.subscribe(onChange), [cache]),
    () => {
      const query = cache.get(hash)
      return !!query && readBefore.get(query) !== query.state.dataUpdateCount
    },
  )
}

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
 * Whether *after* can be the answer of the gateway that gave *before*. An address does
 * not say so: behind an SSH tunnel it is the same for every machine, and the hello names
 * none. The repository and the account do. A gateway that knows its account keeps it.
 */
function sameGateway(before: WorkStatusResult, after: WorkStatusResult): boolean {
  const repo = (status: WorkStatusResult) => status.repo?.toLowerCase() ?? null
  return (
    repo(before) === repo(after) &&
    (before.accountLogin == null || before.accountLogin === after.accountLogin)
  )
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

  useEffect(() => {
    const cache = queryClient.getQueryCache()
    let stopWaiting = () => {}

    /** What was read so far is from before. An answer that is dropped counts from nought. */
    const noteReads = () => {
      for (const query of cache.findAll({ queryKey: GITHUB_CHANGES_KEY }))
        readBefore.set(query, query.state.dataUpdateCount)
    }
    const drop = (keep?: Query) => {
      clearGitHubWork(queryClient, keep)
      noteReads()
    }

    /** Read the state first. The rest is kept or dropped by what it says. */
    const check = ({ queryHash }: Query, before: WorkStatusResult) => {
      useGitHubGateway.setState({ checking: true })
      stopWaiting = cache.subscribe((event) => {
        if (event.type !== 'updated' || event.action.type !== 'success') return
        // By its name: left unused for a while, the query itself is made anew.
        const status = event.query
        if (status.queryHash !== queryHash) return
        stopWaiting()
        if (sameGateway(before, status.state.data as WorkStatusResult)) {
          useGitHubGateway.setState({ checking: false })
          readAgain(status)
          return
        }
        drop(status)
        useGitHubGateway.setState((s) => ({ epoch: s.epoch + 1, checking: false }))
      })
      void queryClient.invalidateQueries({ queryKey: GITHUB_STATUS_KEY })
    }
    const readAgain = (except?: Query) => {
      for (const queryKey of GITHUB_WORK_KEYS)
        void queryClient.invalidateQueries({ queryKey, predicate: (query) => query !== except })
    }

    const off = rpc.on('_hello', () => {
      stopWaiting()
      noteReads()
      useGitHubGateway.setState((s) => ({
        awaited: false,
        checking: false,
        hellos: s.hellos + 1,
      }))
      const status = cache.find({ queryKey: GITHUB_STATUS_KEY })
      // The page is on its way out where the new gateway has nothing for it. And while
      // it is closed, nobody reads the state: what was read before is not kept for later.
      if (!rpc.methods?.includes(NEEDED) || !status?.isActive()) drop()
      else if (status.state.data) check(status, status.state.data as WorkStatusResult)
      else readAgain()
    })
    return () => {
      off()
      stopWaiting()
    }
  }, [rpc, queryClient])
}
