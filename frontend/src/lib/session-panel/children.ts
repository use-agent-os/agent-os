// A session's subagents as the Session tab shows them: the wire rows of
// `sessions.children`, or (a gateway from before it) the session list's rows
// whose parent is this session, folded into one shape. Pure; the hook that
// fetches them is in use-session-children.ts. Shared by the web console and
// the desktop app, each with its own components.
import { sessionRunStatus } from '@/views/sessions/logic'
import { plain } from './text'
import {
  keyLabel,
  sessionAgent,
  sessionParent,
  sessionRowLabel,
  type ListedSession,
} from './session-rows'

/** The five states a row renders (the gateway folds timeout and abandoned into failed). */
export type SubagentStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled'

export const SUBAGENT_STATUSES: readonly SubagentStatus[] = [
  'queued',
  'running',
  'done',
  'failed',
  'cancelled',
]

/** One row of `sessions.children` (gateway/rpc_session_children.py). */
export interface ChildRowWire {
  key: string
  agent_id?: string | null
  /** The name `agents.list` shows; null when unknown. */
  agent_name?: string | null
  runtime?: string | null
  label?: string | null
  status?: string | null
  task_status?: string | null
  terminal_reason?: string | null
  created_at?: number | null
  started_at?: number | null
  ended_at?: number | null
  /** Started to ended (or to the gateway's now while running). */
  duration_ms?: number | null
  /** Tool calls the child was refused; absent when none. */
  blocked_tools?: { tool?: string | null; reason?: string | null }[] | null
  /** The child's own progress note (`set_status`); absent when it set none. */
  status_note?: StatusNoteWire | null
  /** Which attempt of its task this child is (1 for a first spawn). */
  attempt?: number | null
}

/** A child's `set_status` note as the gateway sends it (agent-written text). */
export interface StatusNoteWire {
  phase?: string | null
  note?: string | null
  updated_at?: number | null
}

export type StatusPhase = 'working' | 'blocked' | 'in_review' | 'done'

export const STATUS_PHASES: readonly StatusPhase[] = ['working', 'blocked', 'in_review', 'done']

/** A child's progress note, ready to show as plain text. */
export interface StatusNote {
  phase: StatusPhase
  note: string
  updatedAt: number | null
}

const NOTE_MAX = 280

/**
 * The note as one line of plain text: bidi controls and other control
 * characters dropped, whitespace collapsed, at most 280 characters. Always
 * rendered as a text node, never as markup.
 */
export function statusNoteOf(raw: unknown): StatusNote | null {
  if (!raw || typeof raw !== 'object') return null
  const wire = raw as StatusNoteWire
  const phase = STATUS_PHASES.find((p) => p === wire.phase)
  if (!phase || typeof wire.note !== 'string') return null
  const note = plain(wire.note.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, ' '))
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, NOTE_MAX)
  const updated = wire.updated_at
  return {
    phase,
    note,
    updatedAt: typeof updated === 'number' && Number.isFinite(updated) ? updated : null,
  }
}

export interface ChildrenPageWire {
  key?: string
  children?: ChildRowWire[]
  total?: number
  offset?: number
  has_more?: boolean
}

export interface SubagentChild {
  key: string
  agentId: string
  /** The agent's display name, when the gateway gave one. */
  agentName: string | null
  label: string
  status: SubagentStatus
  /** The task's own status when it says more than `status` (timeout, abandoned). */
  detail: string | null
  createdAt: number | null
  startedAt: number | null
  endedAt: number | null
  /** The gateway's own duration, for a finished child. */
  durationMs: number | null
  /** Tool calls the child was refused (its status alone reads "done"); absent when none. */
  refused?: readonly RefusedTool[]
  /** Its own progress note (`set_status`); absent when it set none. */
  statusNote?: StatusNote
  /** Its attempt number when it is a retry (2 and up); absent for a first spawn. */
  attempt?: number
}

export interface RefusedTool {
  tool: string
  reason: string
}

function refusedTools(raw: ChildRowWire['blocked_tools']): RefusedTool[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((item) => item && typeof item.tool === 'string' && item.tool)
    .map((item) => ({ tool: plain(String(item.tool)), reason: plain(String(item.reason ?? '')) }))
}

/** The gateway's task and session states, folded into the five a row shows. */
const STATUS_OF: Record<string, SubagentStatus> = {
  queued: 'queued',
  pending: 'queued',
  running: 'running',
  done: 'done',
  succeeded: 'done',
  success: 'done',
  complete: 'done',
  idle: 'done',
  failed: 'failed',
  timeout: 'failed',
  abandoned: 'failed',
  blocked: 'failed',
  interrupted: 'failed',
  error: 'failed',
  cancelled: 'cancelled',
  canceled: 'cancelled',
  killed: 'cancelled',
}

/** A raw status as one of the five; a name it does not know reads as failed, as the gateway folds it, and none as done. */
export function subagentStatus(raw: unknown): SubagentStatus {
  const name = String(raw ?? '').toLowerCase()
  return name ? (STATUS_OF[name] ?? 'failed') : 'done'
}

/** Task states worth naming beside the folded one ("Failed (timed out)"). */
const DETAILED: ReadonlySet<string> = new Set(['timeout', 'abandoned', 'interrupted', 'blocked'])

export function isLive(status: SubagentStatus): boolean {
  return status === 'queued' || status === 'running'
}

function ms(value: unknown): number | null {
  const n = typeof value === 'number' ? value : value == null ? NaN : Number(value)
  if (!Number.isFinite(n) || n <= 0) return null
  // Some rows carry seconds.
  return n < 10_000_000_000 ? n * 1000 : n
}

function duration(value: unknown): number | null {
  const n = typeof value === 'number' ? value : NaN
  return Number.isFinite(n) && n >= 0 ? n : null
}

export function childFromWire(row: ChildRowWire): SubagentChild {
  const status = subagentStatus(row.status ?? row.task_status)
  const task = String(row.task_status ?? '').toLowerCase()
  const refused = refusedTools(row.blocked_tools)
  const statusNote = statusNoteOf(row.status_note)
  const attempt = typeof row.attempt === 'number' && row.attempt > 1 ? row.attempt : null
  return {
    ...(refused.length ? { refused } : {}),
    ...(statusNote ? { statusNote } : {}),
    ...(attempt ? { attempt } : {}),
    key: row.key,
    agentId: String(row.agent_id ?? ''),
    agentName: plain(String(row.agent_name ?? '')).trim() || null,
    label: plain(String(row.label ?? '')).trim() || keyLabel(row.key),
    status,
    detail: DETAILED.has(task) ? task : null,
    createdAt: ms(row.created_at),
    startedAt: ms(row.started_at),
    endedAt: isLive(status) ? null : ms(row.ended_at),
    durationMs: isLive(status) ? null : duration(row.duration_ms),
  }
}

interface TaskSummary {
  status?: string
  created_at?: unknown
  started_at?: unknown
  finished_at?: unknown
}

/**
 * A child from a `sessions.list` row, for a gateway without
 * `sessions.children`: the label follows the gateway's rule (the session
 * name, else the task's first line, else the key), the times come from the
 * row's task summaries.
 */
/**
 * A listed child as the session tree shows it. Its state is derived as the
 * gateway derives it for `sessions.children` and the inbox: its latest task
 * row, else its session row's status (a child that timed out with no task
 * row is failed, never done).
 */
export function childFromSessionRow(row: ListedSession): SubagentChild {
  const label = sessionRowLabel(row) ?? keyLabel(row.key)
  const ran = !!(row.active_task || row.activeTask || row.last_task || row.lastTask)
  const raw = ran ? sessionRunStatus(row) : String(row.status ?? '').toLowerCase()
  const status = subagentStatus(raw)
  const active = (row.active_task || row.activeTask || null) as TaskSummary | null
  const last = (row.last_task || row.lastTask || null) as TaskSummary | null
  const task = active ?? last
  const statusNote = statusNoteOf(row.status_note)
  return {
    ...(statusNote ? { statusNote } : {}),
    key: row.key,
    agentId: sessionAgent(row),
    agentName: null,
    label,
    status,
    detail: DETAILED.has(raw) ? raw : null,
    createdAt: ms(task?.created_at) ?? ms(row.created_at),
    startedAt: ms(task?.started_at),
    endedAt: isLive(status) ? null : ms(last?.finished_at),
    durationMs: null,
  }
}

/** The listed rows spawned by `parentKey`, oldest first (spawn order, as the RPC). */
export function childrenFromSessionList(
  rows: readonly ListedSession[],
  parentKey: string,
): SubagentChild[] {
  return rows
    .filter((row) => row.key !== parentKey && sessionParent(row) === parentKey)
    .map(childFromSessionRow)
    .sort((a, b) => (a.createdAt ?? 0) - (b.createdAt ?? 0) || a.key.localeCompare(b.key))
}

/**
 * How long a child has run, in ms: to now while it runs; once it ended the
 * gateway's own figure, else its end; null while it is queued or when it
 * never started.
 */
export function childDurationMs(child: SubagentChild, now: number): number | null {
  if (child.status === 'queued') return null
  const start = child.startedAt ?? child.createdAt
  if (start === null) return null
  if (child.status === 'running') return Math.max(0, now - start)
  if (child.durationMs !== null) return child.durationMs
  return child.endedAt === null ? null : Math.max(0, child.endedAt - start)
}
