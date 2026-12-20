import { t, tPlural } from '@/i18n'
import '@/i18n/en/webTasks'
import type { TaskRow, TasksActiveParams, TasksActiveResult } from '@/lib/protocol/tasks.generated'
import type { ActivityState } from '@/views/activity/StatusGlyph'

// Pure helpers of the Task Manager page: what to ask `tasks.active` for, how
// a row reads (state, kind, step, times), the "Running now" totals and which
// existing stop method a row's Stop calls. No new stop path: a row names its
// own (`cancel`), and only `sessions.abort` and `acp.cancel` are ever called.

export type { TaskRow, TasksActiveResult }
export type TaskKind = TaskRow['kind']

export const TASKS_QUERY_KEY = ['tasks', 'active'] as const
/** The queued and running rows: read again on every change. */
export const LIVE_QUERY_KEY = [...TASKS_QUERY_KEY, 'live'] as const
/** The finished rows: read again only when something finished. */
export const RECENT_QUERY_KEY = [...TASKS_QUERY_KEY, 'recent'] as const
/** Finished rows to show under the live ones. */
export const RECENT_LIMIT = 50

export const ALL_KINDS: readonly TaskKind[] = [
  'main',
  'channel',
  'subagent',
  'acp',
  'cron',
  'heartbeat',
  'memory',
]

/** The kinds to ask for: the gateway's own runs (heartbeat, memory) only with System on. */
function kindsParam(showSystem: boolean): Pick<TasksActiveParams, 'kinds'> {
  return showSystem ? { kinds: [...ALL_KINDS] } : {}
}

/** The queued and running tasks. */
export function liveParams(showSystem: boolean): TasksActiveParams {
  return kindsParam(showSystem)
}

/** The tasks that finished last, without the live ones. */
export function recentParams(showSystem: boolean): TasksActiveParams {
  return {
    includeLive: false,
    includeRecent: true,
    recentLimit: RECENT_LIMIT,
    ...kindsParam(showSystem),
  }
}

/**
 * What a `tasks.changed` frame asks to read again: the live rows always, the
 * finished ones when something finished (or the frame says nothing usable).
 */
export function changedParts(payload: unknown): { live: boolean; recent: boolean } {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  if (!Array.isArray(reasons)) return { live: true, recent: true }
  return { live: true, recent: reasons.includes('finished') }
}

export function isLive(row: TaskRow): boolean {
  return row.status === 'queued' || row.status === 'running'
}

/** The shared glyph state of a task. */
export function taskState(status: string): ActivityState {
  switch (status) {
    case 'running':
      return 'working'
    case 'succeeded':
      return 'done'
    case 'queued':
    case 'cancelled':
      return 'idle'
    default:
      return 'failed'
  }
}

export function statusLabel(status: string): string {
  switch (status) {
    case 'queued':
      return t('webTasks.statusQueued')
    case 'running':
      return t('webTasks.statusRunning')
    case 'succeeded':
      return t('webTasks.statusSucceeded')
    case 'failed':
      return t('webTasks.statusFailed')
    case 'cancelled':
      return t('webTasks.statusCancelled')
    case 'timeout':
      return t('webTasks.statusTimeout')
    case 'abandoned':
      return t('webTasks.statusAbandoned')
    default:
      return t('webTasks.statusOther')
  }
}

export function kindLabel(kind: string): string {
  switch (kind) {
    case 'channel':
      return t('webTasks.kindChannel')
    case 'subagent':
      return t('webTasks.kindSubagent')
    case 'acp':
      return t('webTasks.kindAcp')
    case 'cron':
      return t('webTasks.kindCron')
    case 'heartbeat':
      return t('webTasks.kindHeartbeat')
    case 'memory':
      return t('webTasks.kindMemory')
    default:
      return t('webTasks.kindMain')
  }
}

function acpKindLabel(kind: string | null | undefined): string {
  switch (kind) {
    case 'read':
      return t('webTasks.acpRead')
    case 'edit':
      return t('webTasks.acpEdit')
    case 'delete':
      return t('webTasks.acpDelete')
    case 'move':
      return t('webTasks.acpMove')
    case 'search':
      return t('webTasks.acpSearch')
    case 'execute':
      return t('webTasks.acpExecute')
    case 'think':
      return t('webTasks.acpThink')
    case 'fetch':
      return t('webTasks.acpFetch')
    case 'text':
      return t('webTasks.acpText')
    default:
      return t('webTasks.acpOther')
  }
}

/** A session's name: its title, else the last part of its key. */
export function taskTitle(row: Pick<TaskRow, 'title' | 'sessionKey'>): string {
  if (row.title) return row.title
  const parts = row.sessionKey.split(':')
  return parts.length > 2 ? parts.slice(2).join(':') : row.sessionKey
}

/** The short name of a parent session key, for "From …". */
export function sessionShortName(key: string): string {
  return taskTitle({ title: null, sessionKey: key })
}

export interface TaskStep {
  /** What it is doing, in words. */
  text: string
  /** The tool's registered name, shown as code. */
  tool: string | null
  /** When the step began (epoch ms), for a ticking "for 12s". */
  since: number | null
}

/** What a live task is doing now; null for a finished one. */
export function taskStep(row: TaskRow): TaskStep | null {
  if (row.status === 'queued') return { text: t('webTasks.stepWaiting'), tool: null, since: null }
  if (row.status !== 'running') return null
  if (row.currentTool) {
    return {
      text: t('webTasks.stepTool', { tool: row.currentTool }),
      tool: row.currentTool,
      since: row.toolStartedAt ?? null,
    }
  }
  const acp = row.acpActivity
  if (acp) {
    const words = acpKindLabel(acp.kind)
    const steps = acp.toolCalls > 0 ? ` · ${tPlural('webTasks.acpToolCalls', acp.toolCalls)}` : ''
    return { text: `${words}${steps}`, tool: null, since: null }
  }
  if (row.toolStartedAt) {
    return { text: t('webTasks.stepTools'), tool: null, since: row.toolStartedAt }
  }
  return { text: t('webTasks.stepWorking'), tool: null, since: null }
}

/**
 * How long it has run: started → finished, or → now while running. A queued
 * task has waited since it was queued. Clamped at 0 (a clock behind the gateway's).
 */
export function elapsedMs(row: TaskRow, now: number): number {
  if (row.status === 'queued' || (!isLive(row) && row.startedAt == null)) {
    return Math.max(0, (row.finishedAt ?? now) - row.queuedAt)
  }
  const start = row.startedAt ?? row.queuedAt
  const end = row.finishedAt ?? (isLive(row) ? now : start)
  return Math.max(0, end - start)
}

export interface RunningSummary {
  running: number
  queued: number
  /** Totals of the distinct sessions with a running task. */
  totalTokens: number
  costUsd: number
}

/** "Running now": counts, and usage summed once per session with work running. */
export function runningSummary(rows: readonly TaskRow[]): RunningSummary {
  const summary: RunningSummary = { running: 0, queued: 0, totalTokens: 0, costUsd: 0 }
  const counted = new Set<string>()
  for (const row of rows) {
    if (row.status === 'queued') summary.queued += 1
    if (row.status !== 'running') continue
    summary.running += 1
    if (counted.has(row.sessionKey)) continue
    counted.add(row.sessionKey)
    summary.totalTokens += row.usage.totalTokens
    summary.costUsd += row.usage.costUsd
  }
  return summary
}

export type StopCall =
  | { method: 'sessions.abort'; params: { key: string; taskId: string } }
  | { method: 'acp.cancel'; params: { key: string } }

/** The existing method a row's Stop calls, or null when it has none. */
export function stopCall(row: TaskRow): StopCall | null {
  if (!isLive(row)) return null
  if (row.cancel === 'session') {
    return { method: 'sessions.abort', params: { key: row.sessionKey, taskId: row.taskId } }
  }
  if (row.cancel === 'acp') return { method: 'acp.cancel', params: { key: row.sessionKey } }
  return null
}

/** Whether a Stop stopped something, from the method's answer. */
export function stopOutcome(call: StopCall, result: unknown): 'stopped' | 'ended' {
  const answer = (result ?? {}) as {
    aborted?: unknown
    withdrawn?: unknown
    cancelled?: unknown
  }
  if (call.method === 'acp.cancel') return answer.cancelled === true ? 'stopped' : 'ended'
  if (answer.withdrawn === true) return 'stopped'
  const aborted = answer.aborted
  return (Array.isArray(aborted) ? aborted.length > 0 : aborted === true) ? 'stopped' : 'ended'
}

/** The confirmation's body: what this Stop stops (for a turn, every running
 * subagent and coding agent under the session too). */
export function stopConfirmBody(row: TaskRow): string {
  const title = taskTitle(row)
  if (row.cancel === 'acp') return t('webTasks.stopConfirmAcp', { title })
  if (row.status === 'queued') return t('webTasks.stopConfirmQueued', { title })
  return t('webTasks.stopConfirmBody', { title })
}

/** Why the list was refused, in words; the error's own message for anything else. */
export function tasksErrorText(error: unknown): string {
  const code = (error as { code?: unknown } | null)?.code
  if (code === 'tasks.operator_required') {
    const via = (error as { details?: { via?: unknown } }).details?.via
    return via === 'window' ? t('webTasks.errAgentWindow') : t('webTasks.errAgent')
  }
  return error instanceof Error ? error.message : String(error ?? '')
}

export interface TasksRead {
  rows: TaskRow[]
  /** The gateway's clock minus this browser's when the answer came (ms). */
  offset: number
}

/** The result of `tasks.active`, tolerant of an older or partial answer. */
export function readTasks(data: unknown, receivedAt: number = Date.now()): TasksRead {
  const answer = data as Partial<TasksActiveResult> | null
  const rows = Array.isArray(answer?.tasks) ? answer.tasks : []
  const now = answer?.now
  return { rows, offset: typeof now === 'number' && Number.isFinite(now) ? now - receivedAt : 0 }
}
