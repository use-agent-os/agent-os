import type { Group, Show } from './logic'
import { useTickets } from './use-work'

// Every list of tickets of the page: one per stage, so "nothing needs you" is the
// gateway's answer and not a guess from the newest rows.

/** Tickets per page. What needs you is read a whole gateway page at a time. */
const NEEDS_SIZE = 100
const WORKING_SIZE = 50
const ANSWERED_SIZE = 20
const STOPPED_SIZE = 10

export type TicketQuery = ReturnType<typeof useTickets>

export const rowsOf = (queries: readonly TicketQuery[]) =>
  queries.flatMap((query) => query.data?.rows ?? [])
export const olderOf = (queries: readonly TicketQuery[]) =>
  queries.filter((query) => query.data?.next)
/** Not answered yet: neither its rows nor an error. */
export const isUnread = (query: TicketQuery) => !query.data && !query.isError

/** *all*: read every list, also those the filter leaves out. */
export function useAllTickets(show: Show, all: boolean) {
  const shown = (group: Group) => all || show === 'all' || show === group
  return {
    needs: useTickets('needs_you', NEEDS_SIZE),
    running: useTickets('running', WORKING_SIZE, shown('working')),
    replying: useTickets('replying', WORKING_SIZE, shown('working')),
    queued: useTickets('queued', WORKING_SIZE, shown('working')),
    answered: useTickets('answered', ANSWERED_SIZE, shown('answered')),
    stopped: useTickets('stopped', STOPPED_SIZE, shown('stopped')),
  }
}
