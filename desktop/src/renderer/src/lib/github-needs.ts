/**
 * GitHub tickets that need the owner, as far as the app loads them at startup:
 * whether the gateway is asked for them at all, and where one opens. The reading
 * itself, the notifications and the words come with `github-needs-watch.ts`, on
 * the first hello of a gateway that has GitHub work.
 */
import type { ComponentType } from 'react'
import { create } from 'zustand'
import type { NotifyTarget } from '@shared/notify'
import { hasReadyChange, type AttentionItem } from '@/lib/attention-inbox'
import { noteRead, onAttentionRefresh } from '@/lib/attention-reads'
import { loadOnHello } from '@/lib/load-on-hello'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import type { WsRpcClient } from '@/lib/ws-rpc'

export type NeedsRpc = Pick<WsRpcClient, 'call' | 'on' | 'methods' | 'currentUrl'>

export interface TicketRowProps {
  item: AttentionItem
  onNavigate: () => void
}

export const useGitHubNeeds = create<{
  /** Draws a ticket. Loaded with the reader, so it is there before the first ticket. */
  Row: ComponentType<TicketRowProps> | null
  /**
   * Whether the gateway that is connected writes changes of the code. Until it has
   * said so, nothing about one is shown: its ticket says the rest.
   */
  changes: boolean
}>(() => ({ Row: null, changes: false }))

/** An older gateway has none of `work.*`, and is asked for none of it. */
export const offersGitHub = (rpc: Pick<NeedsRpc, 'methods'>): boolean =>
  rpc.methods?.includes('work.status') ?? false

/**
 * Follow the tickets of whichever gateway is connected, for the life of the app.
 * Each connection starts with an empty list: behind an SSH tunnel another machine can
 * answer at the same address, and the hello does not say so.
 */
export function bindGitHubNeeds(rpc: NeedsRpc): () => void {
  let unbind: (() => void) | null = null
  let gone = false
  // Before the reader's own listener for a hello, so what that one reads stays.
  const offHello = rpc.on('_hello', () => {
    useWaitingTickets.setState(NO_TICKETS)
    useGitHubNeeds.setState({ changes: false })
  })
  const offLoad = loadOnHello(
    rpc,
    async () => {
      if (!offersGitHub(rpc)) throw new Error('This gateway has no GitHub work')
      const [watch, row] = await Promise.all([
        import('~/lib/github-needs-watch'),
        import('~/components/AttentionTicket'),
      ])
      useGitHubNeeds.setState({ Row: row.AttentionTicket })
      return watch
    },
    ({ watchGitHubNeeds }) => {
      if (!gone) unbind = watchGitHubNeeds(rpc)
    },
    (retry) => {
      if (gone || !offersGitHub(rpc)) return
      noteRead('github', Date.now(), true)
      onAttentionRefresh('github', retry)
    },
  )
  return () => {
    gone = true
    offHello()
    offLoad()
    unbind?.()
  }
}

/** *ticket*, without its change while the gateway has not said that it writes any. */
export function shownTicket(
  ticket: WorkTicket,
  changes = useGitHubNeeds.getState().changes,
): WorkTicket {
  return changes || !ticket.change ? ticket : { ...ticket, change: null }
}

type GitHubTarget = Extract<NotifyTarget, { type: 'github' }>

/** Where the owner deals with a ticket: its change when one is ready, else the ticket. */
export function ticketTarget(ticket: WorkTicket): GitHubTarget {
  const target: GitHubTarget = { type: 'github', ticket: ticket.ticketId }
  return hasReadyChange(shownTicket(ticket)) ? { ...target, review: true } : target
}

/** Its address, as the page's own rows link: the way back from a change leads to its ticket. */
export function githubPath({ ticket, review }: GitHubTarget): string {
  if (!ticket) return '/github'
  const search = new URLSearchParams({ ticket })
  if (review) search.set('review', ticket)
  return `/github?${search}`
}
