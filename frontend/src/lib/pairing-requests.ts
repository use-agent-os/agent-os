/**
 * Channel pairing requests waiting on the operator: someone messaged a
 * Telegram, Discord, Slack or MS Teams channel that admits senders by pairing
 * and asked to be let in (`channels.pairing.list`). The attention inbox lists
 * each one with Approve and Deny (`channels.pairing.approve|deny`).
 *
 * This module is the store and its types, all the initial bundle needs for
 * the rail badge; the host words each row. Reading, approving and denying
 * (`pairing-sync.ts`) is loaded on the first hello.
 */
import { create } from 'zustand'

/** One pending request. `username` / `displayName` come from the sender: data, never markup. */
export interface PairingRequest {
  /** Stable: `pairing:<channel>:<senderId>`, the inbox item id. */
  id: string
  channel: string
  /** `telegram`, `discord`, `slack` or `msteams`. */
  channelType: string
  senderId: string
  username: string
  displayName: string
  /** Milliseconds; the store keeps seconds. */
  createdAt: number | null
  expiresAt: number | null
}

interface PairingState {
  items: PairingRequest[]
  loaded: boolean
  /** Ids answered here and not yet confirmed by a reload. */
  hidden: string[]
  set(items: PairingRequest[]): void
  hide(ids: string[]): void
  unhide(ids: string[]): void
  reset(): void
}

export const usePairingRequests = create<PairingState>((set) => ({
  items: [],
  loaded: false,
  hidden: [],
  set: (items) => set({ items, loaded: true, hidden: [] }),
  hide: (ids) => set((s) => ({ hidden: [...new Set([...s.hidden, ...ids])] })),
  unhide: (ids) => set((s) => ({ hidden: s.hidden.filter((id) => !ids.includes(id)) })),
  reset: () => set({ items: [], loaded: false, hidden: [] }),
}))

/** The requests still waiting: not answered here, not past their expiry. */
export function waitingPairingRequests(
  state: Pick<PairingState, 'items' | 'hidden'>,
  now: number = Date.now(),
): PairingRequest[] {
  return state.items.filter(
    (item) => !state.hidden.includes(item.id) && (item.expiresAt === null || item.expiresAt > now),
  )
}

export function pairingRequestId(channel: string, senderId: string): string {
  return `pairing:${channel}:${senderId}`
}
