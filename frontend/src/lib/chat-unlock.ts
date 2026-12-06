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
 * The signed `chat.unlock` names the terms the passkey sheet showed
 * (`{sessionKey, mode, idleMinutes, maxHours}`), and an answer to a prompt
 * that also unlocks its chat carries the same three beside `unlock: true`
 * (`unlockMode`, `unlockIdleMinutes`, `unlockMaxHours`). The gateway refuses
 * either with `chat.unlock_terms_changed` when they are not what it would
 * grant now; nothing is unlocked or answered then.
 *
 * Every status carries `now`, the gateway's own clock: the time left is its
 * end minus `now`, counted from when the status arrived on this page's
 * monotonic clock. The browser's wall clock is never held against the
 * gateway's timestamps.
 *
 * Kept free of React and of the web console's stores: the approval monitor
 * reads the terms of an unlock through this too.
 */

export const CHAT_UNLOCK_STATUS = 'chat.unlock.status'
export const CHAT_UNLOCK_CHANGED = 'chat.unlock.changed'
/** The gateway's refusal of an unlock whose terms are not what it grants now. */
export const UNLOCK_TERMS_CHANGED = 'chat.unlock_terms_changed'

/** The gateway's own limits (`[auth.devices] unlock_idle_minutes`, `unlock_max_hours`). */
const MAX_IDLE_MINUTES = 24 * 60
const MAX_HOURS = 7 * 24

/**
 * The modes the passkey sheet has words for (`UNLOCK_MODES` in
 * `sign-terms.ts`, which a test holds this to). Named here, not imported:
 * the approval monitor is in the page's first load, and the sheet's words
 * are not.
 */
export const UNLOCK_MODE_NAMES: readonly string[] = ['ask', 'auto', 'bypass']

/** `chat.unlock.status`, the answer of `chat.unlock` and `chat.lock`, and `chat.unlock.changed`. */
export interface UnlockStatus {
  sessionKey: string
  /** The gateway caps this connection's turns: it is a browser's passkey session. */
  applies: boolean
  unlocked: boolean
  /** The gateway's permission mode, which an unlocked chat runs at. */
  mode: string
  /** Epoch ms on the gateway's clock: the chat locks if no turn comes before this. */
  idleExpiresAt: number | null
  /** Epoch ms on the gateway's clock: the chat locks at this, turns or not. */
  expiresAt: number | null
  idleMinutes: number
  maxHours: number
  /**
   * False when the gateway allows no new unlock (`unlock_idle_minutes = 0`,
   * or no mode to run at). An unlock already running stays, and can be locked.
   */
  available: boolean
  /** The gateway's clock when it wrote this (epoch ms); null from a gateway that does not send it. */
  now: number | null
}

/** What an unlock grants: the signed params of `chat.unlock`. */
export interface UnlockTerms {
  sessionKey: string
  mode: string
  idleMinutes: number
  maxHours: number
}

const time = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null

const whole = (value: unknown, max: number): number | null =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= max ? value : null

/** A status from the wire, or null for a value that is not one (or out of the gateway's bounds). */
export function readUnlockStatus(value: unknown): UnlockStatus | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const v = value as Record<string, unknown>
  if (typeof v.sessionKey !== 'string' || !v.sessionKey) return null
  if (typeof v.applies !== 'boolean' || typeof v.unlocked !== 'boolean') return null
  const idleMinutes = whole(v.idleMinutes, MAX_IDLE_MINUTES)
  const maxHours = whole(v.maxHours, MAX_HOURS)
  if (idleMinutes === null || maxHours === null) return null
  return {
    sessionKey: v.sessionKey,
    applies: v.applies,
    unlocked: v.unlocked,
    mode: typeof v.mode === 'string' ? v.mode : '',
    idleExpiresAt: time(v.idleExpiresAt),
    expiresAt: time(v.expiresAt),
    idleMinutes,
    maxHours,
    available: v.available === true,
    now: time(v.now),
  }
}

/** Whether a new unlock of the chat can be asked for, and worded, from this connection. */
export function canUnlock(status: UnlockStatus | null | undefined): status is UnlockStatus {
  return Boolean(
    status &&
    status.applies &&
    status.available &&
    status.idleMinutes > 0 &&
    status.maxHours > 0 &&
    UNLOCK_MODE_NAMES.includes(status.mode),
  )
}

/**
 * How long an unlocked chat has left (ms) as the gateway's clock said when
 * the status was written; null when it is not unlocked, or when the gateway
 * did not send its clock (the time left is then not known here).
 */
export function remainingMs(status: UnlockStatus | null | undefined): number | null {
  if (!status?.unlocked || status.now === null) return null
  const ends = [status.idleExpiresAt, status.expiresAt].filter((v): v is number => v !== null)
  return ends.length ? Math.min(...ends) - status.now : null
}

/** Whole minutes in `ms`, rounded up: "1 min" until the last second. */
export function minutesIn(ms: number): number {
  return Math.max(0, Math.ceil(ms / 60_000))
}

/** The gateway is older than this page: it has no such method. */
export function isMethodNotFound(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === 'METHOD_NOT_FOUND'
}

/** The gateway refused an unlock: its terms changed since they were shown. */
export function isTermsChanged(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === UNLOCK_TERMS_CHANGED
}

/** What an unlock of a chat grants now, or null when it cannot be unlocked. */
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

/**
 * The terms of unlocking `sessionKey`, read from the gateway now; null when
 * it cannot be. The gateway answers with its own form of the key (an agent
 * id in its canonical case): the terms keep the key as asked, which is what
 * the signed params name.
 */
export async function readUnlockTerms(call: Call, sessionKey: string): Promise<UnlockTerms | null> {
  if (!sessionKey) return null
  let status: UnlockStatus | null
  try {
    status = readUnlockStatus(await call(CHAT_UNLOCK_STATUS, { sessionKey }))
  } catch {
    return null
  }
  const terms = unlockTerms(status)
  return terms ? { ...terms, sessionKey } : null
}
