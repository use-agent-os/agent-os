/**
 * Channel pairing requests waiting on the operator: someone messaged a
 * Telegram, Discord, Slack or MS Teams channel that admits senders by pairing
 * and asked to be let in (`channels.pairing.list`). The attention inbox lists
 * each one with Approve and Deny (`channels.pairing.approve|deny`).
 *
 * The list is read on every hello and again when the gateway sends
 * `activity.changed` with the reason `pairing` (a request arrived, or was
 * approved or denied anywhere: here, in Settings or from the CLI). No timer.
 * A gateway without the method, or a connection it refuses, lists nothing.
 *
 * The store is tiny and free of catalog copy, so the rail badge can read it
 * from the initial bundle; the host words each row.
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

function text(value: unknown): string {
  return typeof value === 'string' ? value : typeof value === 'number' ? String(value) : ''
}

/** Seconds (the store's unit) or milliseconds -> milliseconds; null when absent or odd. */
function stamp(value: unknown): number | null {
  const n = Number(value)
  if (value == null || value === '' || !Number.isFinite(n) || n <= 0) return null
  return n < 1e12 ? n * 1000 : n
}

/** `channels.pairing.list` -> one request per pending sender, oldest first. */
export function parsePairingList(raw: unknown): PairingRequest[] {
  const channels = (raw as { channels?: unknown } | null)?.channels
  if (!Array.isArray(channels)) return []
  const out: PairingRequest[] = []
  for (const row of channels) {
    if (!row || typeof row !== 'object') continue
    const r = row as Record<string, unknown>
    const channel = text(r.name)
    if (!channel || !Array.isArray(r.pending)) continue
    for (const entry of r.pending) {
      if (!entry || typeof entry !== 'object') continue
      const e = entry as Record<string, unknown>
      const senderId = text(e.sender_id).trim()
      if (!senderId) continue
      out.push({
        id: pairingRequestId(channel, senderId),
        channel,
        channelType: text(r.type),
        senderId,
        username: text(e.username),
        displayName: text(e.display_name),
        createdAt: stamp(e.created_at),
        expiresAt: stamp(e.expires_at),
      })
    }
  }
  return out.sort(
    (a, b) => (a.createdAt ?? Number.POSITIVE_INFINITY) - (b.createdAt ?? Number.POSITIVE_INFINITY),
  )
}

interface CallRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

interface EventRpc extends CallRpc {
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

let loading: Promise<void> | null = null
let again = false

/** Read the list; a call while one runs is folded into one more read after it. */
export function loadPairingRequests(rpc: CallRpc): Promise<void> {
  if (loading) {
    again = true
    return loading
  }
  loading = (async () => {
    do {
      again = false
      try {
        const answer = await rpc.call('channels.pairing.list', {})
        usePairingRequests.getState().set(parsePairingList(answer))
      } catch {
        // An older gateway, or a refusal: nothing to list from here.
        if (!usePairingRequests.getState().loaded) usePairingRequests.getState().set([])
      }
    } while (again)
  })().finally(() => {
    loading = null
  })
  return loading
}

/** `activity.changed` names its reasons; a frame without them may be about anything. */
function mentionsPairing(payload: unknown): boolean {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  return !Array.isArray(reasons) || reasons.includes('pairing')
}

/** Keep the store in step with one client's connection. Returns the disposer. */
export function bindPairingRequests(rpc: EventRpc): () => void {
  const offs = [
    rpc.on('_hello', () => void loadPairingRequests(rpc)),
    rpc.on('activity.changed', (payload) => {
      if (mentionsPairing(payload)) void loadPairingRequests(rpc)
    }),
  ]
  return () => {
    for (const off of offs) off()
  }
}

/**
 * Approve or deny one request. Once the gateway has it, the request leaves
 * the list at once and the list is read again; when the gateway refuses, the
 * request stays where it is (so its row can say why) and the error is thrown.
 */
export async function resolvePairingRequest(
  rpc: CallRpc,
  request: Pick<PairingRequest, 'id' | 'channel' | 'senderId'>,
  approved: boolean,
): Promise<void> {
  await rpc.call(approved ? 'channels.pairing.approve' : 'channels.pairing.deny', {
    channel: request.channel,
    senderId: request.senderId,
  })
  usePairingRequests.getState().hide([request.id])
  await loadPairingRequests(rpc)
}
