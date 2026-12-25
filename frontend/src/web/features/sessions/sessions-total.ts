import { SESSIONS_LIST_LIMIT } from '@/views/sessions/logic'

// The shared session list holds the newest SESSIONS_LIST_LIMIT sessions only.
// Anything that counts or filters it must say so once the list is full, and
// name the real total when the gateway reports one (`sessions.list` `total`,
// kept by `fetchSessions` alongside the rows).

export interface SessionsTotal {
  /** The loaded list is the newest SESSIONS_LIST_LIMIT, not every session. */
  truncated: boolean
  /** Every stored session; null when the list is full and the gateway did not say. */
  total: number | null
  /** How many rows the list holds. */
  listed: number
}

/** Combine the list size with a reported total (null when unknown). */
export function sessionsTotal(listed: number, reported: number | null): SessionsTotal {
  if (listed < SESSIONS_LIST_LIMIT) return { truncated: false, total: listed, listed }
  if (reported !== null && reported <= listed) return { truncated: false, total: listed, listed }
  return { truncated: true, total: reported, listed }
}
