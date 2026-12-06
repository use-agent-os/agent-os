/**
 * The unlock of one chat, as the gateway reports it.
 *
 * On a gateway that asks for paired devices, a turn a browser's passkey
 * session starts runs at Ask: the agent asks before it changes anything.
 * One signed `chat.unlock` lets that chat run at the gateway's permission
 * mode until it has sat idle a while; `chat.lock` (unsigned: the safe
 * direction) ends it. `chat.unlock.status` and the `chat.unlock.changed`
 * event say where a chat stands.
 *
 * Kept free of React and of the web console's stores: the passkey sheet
 * (`passkey-request.ts`) reads the terms of an unlock through this too.
 */
import type { UnlockTerms } from './sign-terms'

export const CHAT_UNLOCK_STATUS = 'chat.unlock.status'
export const CHAT_UNLOCK_CHANGED = 'chat.unlock.changed'

/** `chat.unlock.status`, and the payload of `chat.unlock.changed`. */
export interface UnlockStatus {
  sessionKey: string
  /** The gateway caps this connection's turns: it is a browser's passkey session. */
  applies: boolean
  unlocked: boolean
  /** The gateway's permission mode, which an unlocked chat runs at. */
  mode: string
  /** Epoch ms: the chat locks if no turn comes before this. */
  idleExpiresAt: number | null
  /** Epoch ms: the chat locks at this, turns or not. */
  expiresAt: number | null
  idleMinutes: number
  maxHours: number
  /** False when the gateway allows no unlock (`unlock_idle_minutes = 0`). */
  available: boolean
}

const time = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null

const count = (value: unknown): number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : 0

/** A status from the wire, or null for a value that is not one. */
export function readUnlockStatus(value: unknown): UnlockStatus | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const v = value as Record<string, unknown>
  if (typeof v.sessionKey !== 'string' || !v.sessionKey) return null
  if (typeof v.applies !== 'boolean' || typeof v.unlocked !== 'boolean') return null
  return {
    sessionKey: v.sessionKey,
    applies: v.applies,
    unlocked: v.unlocked,
    mode: typeof v.mode === 'string' ? v.mode : '',
    idleExpiresAt: time(v.idleExpiresAt),
    expiresAt: time(v.expiresAt),
    idleMinutes: count(v.idleMinutes),
    maxHours: count(v.maxHours),
    // Absent on a lock's or an unlock's own answer: those say nothing of it.
    available: v.available !== false,
  }
}

/** Whether the chat can be unlocked from this connection at all. */
export function canUnlock(status: UnlockStatus | null | undefined): status is UnlockStatus {
  return Boolean(status && status.applies && status.available && status.idleMinutes > 0)
}

/** When an unlocked chat locks by itself (epoch ms), or null when it is not unlocked. */
export function locksAt(status: UnlockStatus | null | undefined): number | null {
  if (!status?.unlocked) return null
  const ends = [status.idleExpiresAt, status.expiresAt].filter((v): v is number => v !== null)
  return ends.length ? Math.min(...ends) : null
}

/** Whole minutes left before `at`, rounded up: "1 min" until the last second. */
export function minutesLeft(at: number, now: number): number {
  return Math.max(0, Math.ceil((at - now) / 60_000))
}

/** The gateway is older than this page: it has no such method. */
export function isMethodNotFound(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === 'METHOD_NOT_FOUND'
}

/** What an unlock of a chat grants, for the passkey sheet, or null when it cannot be unlocked. */
export function unlockTerms(status: UnlockStatus | null): UnlockTerms | null {
  if (!canUnlock(status)) return null
  return {
    sessionKey: status.sessionKey,
    mode: status.mode,
    idleMinutes: status.idleMinutes,
    maxHours: status.maxHours,
  }
}

type Call = <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T>

/** The terms of unlocking `sessionKey`, read from the gateway now; null when it cannot be. */
export async function readUnlockTerms(call: Call, sessionKey: string): Promise<UnlockTerms | null> {
  if (!sessionKey) return null
  let status: UnlockStatus | null
  try {
    status = readUnlockStatus(await call(CHAT_UNLOCK_STATUS, { sessionKey }))
  } catch {
    return null
  }
  return status && status.sessionKey === sessionKey ? unlockTerms(status) : null
}
