/**
 * Trade orders the engine parked for the owner (`awaiting_approval`), as the
 * web console holds them. They are not in the approval queue: the engine
 * keeps them, and they are approved with `trading.orders.approve`.
 *
 * The store is tiny on purpose: the Inbox badge reads it from the initial
 * bundle, while what fills it (`web/features/trading/WaitingTradesSync.tsx`)
 * and what shows an order load on demand. The desktop never fills it: its
 * trading desk lists the orders itself.
 */
import { create } from 'zustand'
import type { Order } from '@/views/trading/types'

interface WaitingTradesState {
  /** One order per decision, the longest wait first. */
  items: readonly Order[]
}

export const useWaitingTrades = create<WaitingTradesState>(() => ({ items: [] }))

/** What one decision covers: a multisend's legs are approved or rejected as one. */
export function tradeDecisionId(order: Pick<Order, 'orderId' | 'batchId'>): string {
  return order.batchId || order.orderId
}

/** The decisions waiting among `orders`: one order per multisend, oldest first. */
export function waitingDecisions(orders: readonly Order[]): Order[] {
  const seen = new Set<string>()
  return orders
    .filter((o) => o.status === 'awaiting_approval')
    .sort((a, b) => a.createdAt - b.createdAt)
    .filter((o) => {
      const id = tradeDecisionId(o)
      if (seen.has(id)) return false
      seen.add(id)
      return true
    })
}
