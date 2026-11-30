// What a `sessions.list` row says about itself, for the clients that read it
// (the web console's rail, the Session panel's older-gateway fallback in the
// web console and in the desktop app). Pure.
import type { RawSession } from '@/views/sessions/logic'

/** A `sessions.list` row with the fields a child session carries. */
export interface ListedSession extends RawSession {
  key: string
  parent_session_key?: string | null
  parentSessionKey?: string | null
}

/** A readable label from the key alone: `agent:main:webchat:abc` -> `abc`. */
export function keyLabel(key: string): string {
  const parts = key.split(':')
  const rest = parts[0] === 'agent' ? parts.slice(2) : parts
  if (rest[0] === 'webchat' && rest.length > 1) rest.shift()
  return rest.join(' · ') || key
}

/** The agent id of an `agent:<id>:…` key, if it has one. */
export function agentOfSessionKey(key: string): string | null {
  const parts = key.split(':')
  return parts[0] === 'agent' && parts[1] ? parts[1] : null
}

/** The row's agent: its own field, else the one its key names. */
export function sessionAgent(row: ListedSession): string {
  return String(row.agent_id || row.agentId || agentOfSessionKey(row.key) || '')
}

/** The session that spawned this one, when the row names it. */
export function sessionParent(row: ListedSession): string | null {
  const parent = row.parent_session_key ?? row.parentSessionKey
  return parent ? String(parent) : null
}
