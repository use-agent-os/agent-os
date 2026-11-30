// What a `sessions.list` row says about itself, for the clients that read it
// (the web console's rail, the Session panel's older-gateway fallback in the
// web console and in the desktop app). Pure.
import { sessionRunStatus, type RawSession } from '@/views/sessions/logic'
import { plain } from './text'

/** A `sessions.list` row with the fields a child session carries. */
export interface ListedSession extends RawSession {
  key: string
  parent_session_key?: string | null
  parentSessionKey?: string | null
  updatedAt?: string | number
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

/** Updated time in epoch ms (sessions.list mixes seconds and ms). */
export function sessionUpdatedMs(row: ListedSession): number {
  const raw = row.updated_at ?? row.updatedAt
  const numeric = typeof raw === 'number' ? raw : raw ? Number(raw) : NaN
  if (Number.isFinite(numeric)) return Math.abs(numeric) < 10_000_000_000 ? numeric * 1000 : numeric
  const parsed = raw ? Date.parse(String(raw)) : NaN
  return Number.isFinite(parsed) ? parsed : 0
}

/** Running indicator, from the row's task-state summary. */
export function sessionIsRunning(row: ListedSession): boolean {
  const status = sessionRunStatus(row)
  return status === 'queued' || status === 'running'
}

const LABEL_CHARS = 80

function clip(text: string): string {
  const flat = text.split(/\s+/).join(' ').trim()
  return flat.length <= LABEL_CHARS ? flat : `${flat.slice(0, LABEL_CHARS - 1).trimEnd()}…`
}

/**
 * What a child session is called, by the gateway's rule for
 * `sessions.children`: the session name, else the first line of the task it
 * was given, else its origin's label. Null when the row says none of them;
 * the Session tab then shows the key, a session list its own title.
 */
export function sessionRowLabel(row: ListedSession): string | null {
  const name = String(row.display_name || row.displayName || '').trim()
  const origin = (row.origin && typeof row.origin === 'object' ? row.origin : {}) as {
    task?: unknown
    label?: unknown
  }
  const firstLine =
    typeof origin.task === 'string'
      ? (origin.task.split('\n').find((line) => line.trim()) ?? '')
      : ''
  return clip(plain(name || firstLine || String(origin.label ?? ''))) || null
}
