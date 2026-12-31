/**
 * Which sources of the attention inbox have been read on this connection.
 *
 * Each source fills its own store and lists nothing when its read fails, so
 * an empty inbox alone does not say that nothing waits. Every reader notes
 * here when its latest read started and how it ended; "nothing needs you" may
 * only be said once each has answered since the connection came up.
 *
 * Kept tiny on purpose: approvals and questions are read from the initial
 * bundle. It reads nothing itself and has no timer.
 */
import { create } from 'zustand'

export const ATTENTION_SOURCES = [
  'approvals',
  'questions',
  'activity',
  'pairing',
  'trades',
  'setup',
  'mcp',
  'github',
  /** What holds changes for GitHub tickets until the owner ends it. */
  'held',
] as const

export type AttentionSource = (typeof ATTENTION_SOURCES)[number]

export interface AttentionRead {
  /** When the read started (epoch ms), on the clock of `connectedAt`. */
  at: number
  failed: boolean
}

export type AttentionReads = Partial<Record<AttentionSource, AttentionRead>>

export const useAttentionReads = create<AttentionReads>(() => ({}))

/**
 * Note a read that started at `at`. Call it after the source's store is
 * filled. A read that started before the one already noted changes nothing.
 */
export function noteRead(source: AttentionSource, at: number, failed = false): void {
  const known = useAttentionReads.getState()[source]
  if (known && known.at > at) return
  useAttentionReads.setState({ [source]: { at, failed } })
}

/** The gateway has no such list (an older one, or trading is off): an answer, with nothing in it. */
const NOT_OFFERED = new Set(['METHOD_NOT_FOUND', 'trading.disabled'])

/** Note a read that ended in `error`. */
export function noteReadError(source: AttentionSource, at: number, error: unknown): void {
  const code = (error as { code?: unknown } | null)?.code
  noteRead(source, at, !(typeof code === 'string' && NOT_OFFERED.has(code)))
}

export type ReadState = 'pending' | 'failed' | 'answered'

/** How a source stands on the connection that came up at `connectedAt`. */
export function readState(read: AttentionRead | undefined, connectedAt: number | null): ReadState {
  if (!read || read.at < (connectedAt ?? 0)) return 'pending'
  return read.failed ? 'failed' : 'answered'
}

const rereads = new Map<AttentionSource, () => unknown>()

/** How to read a source again on request. The latest registration counts. Returns the disposer. */
export function onAttentionRefresh(source: AttentionSource, read: () => unknown): () => void {
  rereads.set(source, read)
  return () => {
    if (rereads.get(source) === read) rereads.delete(source)
  }
}

/** Read every source again now, the ones whose last read failed included. */
export function refreshAttention(): void {
  for (const read of [...rereads.values()]) void read()
}
