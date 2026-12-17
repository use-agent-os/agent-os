/**
 * What the trading engine holds for the owner: orders (swaps, sends,
 * bridges, liquidity), DCA plans, price triggers and brackets, as the one
 * list `trading.approvals.list` serves. They are not in the approval queue:
 * the engine keeps them, and each kind is decided with its own method.
 *
 * The store is tiny on purpose: the Inbox badge reads it from the initial
 * bundle, while what fills it (`web/features/trading/TradeApprovalsSync.tsx`)
 * and what shows an item load on demand. The desktop never fills it: its
 * trading desk lists them itself.
 */
import { create } from 'zustand'
import type { Bracket, Mandate, Order, Trigger } from '@/views/trading/types'

interface Waiting<K extends string, T> {
  kind: K
  /** What the kind's approve and reject take; a multisend's is its first leg. */
  id: string
  /** The chat whose agent asked, when one did. */
  sessionKey: string | null
  createdAt: number
  expiresAt: number | null
  /** Echoed on approve; null on a multisend, whose digest comes with its legs. */
  digest: string | null
  /** How many transfers one decision covers. */
  legs: number
  item: T
}

export type TradeApproval =
  | Waiting<'order', Order>
  | Waiting<'dca', Mandate>
  | Waiting<'trigger', Trigger>
  | Waiting<'bracket', Bracket>

interface TradeApprovalsState {
  /** One per decision, the longest wait first. */
  items: readonly TradeApproval[]
}

export const useTradeApprovals = create<TradeApprovalsState>(() => ({ items: [] }))

/** Stable across reads, and unique across kinds. */
export function tradeApprovalKey(approval: Pick<TradeApproval, 'kind' | 'id'>): string {
  return `${approval.kind}:${approval.id}`
}
