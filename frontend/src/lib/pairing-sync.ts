/**
 * Fills the pairing request store (`pairing-requests.ts`) from the gateway:
 * read on every hello and again when the gateway sends `activity.changed`
 * with the reason `pairing` (a request arrived, or was approved or denied
 * through the gateway). No timer. A gateway without the method, or a
 * connection it refuses, lists nothing. Loaded on the first hello, so none of
 * it sits in the initial bundle.
 */
import { noteRead, noteReadError, onAttentionRefresh } from '@/lib/attention-reads'
import { pairingRequestId, usePairingRequests, type PairingRequest } from '@/lib/pairing-requests'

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
      const at = Date.now()
      try {
        const answer = await rpc.call('channels.pairing.list', {})
        usePairingRequests.getState().set(parsePairingList(answer))
        noteRead('pairing', at)
      } catch (error) {
        // An older gateway, or a refusal: nothing to list from here.
        if (!usePairingRequests.getState().loaded) usePairingRequests.getState().set([])
        noteReadError('pairing', at, error)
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
    onAttentionRefresh('pairing', () => loadPairingRequests(rpc)),
  ]
  return () => {
    for (const off of offs) off()
  }
}

/**
 * Approve or deny one request. Once the gateway has it, the request leaves
 * the list at once and the list is read again. When the gateway refuses, the
 * list is read again too and the error is thrown: a request that is still
 * pending (a lockout, say) stays where it is so its row can say why, and one
 * that is gone already (answered from the CLI, or expired) leaves the list.
 */
export async function resolvePairingRequest(
  rpc: CallRpc,
  request: Pick<PairingRequest, 'id' | 'channel' | 'senderId'>,
  approved: boolean,
): Promise<void> {
  try {
    await rpc.call(approved ? 'channels.pairing.approve' : 'channels.pairing.deny', {
      channel: request.channel,
      senderId: request.senderId,
    })
  } catch (error) {
    void loadPairingRequests(rpc)
    throw error
  }
  usePairingRequests.getState().hide([request.id])
  await loadPairingRequests(rpc)
}
