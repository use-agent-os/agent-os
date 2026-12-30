/**
 * GitHub tickets that wait for the owner (`work.tickets`, stage `needs_you`),
 * as the attention inbox lists them.
 *
 * This module is the store alone, all the initial bundle needs for a count; the
 * host words each row. Reading (`waiting-tickets-sync.ts`) is loaded on a hello:
 * the first one in the web console, the first of a gateway that lists
 * `work.status` in the desktop app.
 */
import { create } from 'zustand'
import type { WorkTicket } from '@/lib/protocol/work.generated'

export interface WaitingTickets {
  /** Each ticket once. Its title comes from GitHub: data, never markup. */
  tickets: readonly WorkTicket[]
  /** The gateway has more of them than it answers with at a time. */
  more: boolean
}

export const NO_TICKETS: WaitingTickets = { tickets: [], more: false }

export const useWaitingTickets = create<WaitingTickets>(() => NO_TICKETS)
