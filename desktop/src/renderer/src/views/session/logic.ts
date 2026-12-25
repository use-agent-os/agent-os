import type { ChangeStatus, ChangesReason } from '@/lib/session-panel/changes'
import type {
  StatusNote,
  StatusPhase,
  SubagentChild,
  SubagentStatus,
} from '@/lib/session-panel/children'
import { t, type MessageKey } from '~/i18n'
import { fill } from '~/views/files/text'

/**
 * The Session tab's words. The shared modules (`@/lib/session-panel`) carry
 * the states; what they are called here is the desktop's own copy.
 */

const STATUS_KEY: Record<SubagentStatus, MessageKey> = {
  queued: 'sessionTab.status.queued',
  running: 'sessionTab.status.running',
  done: 'sessionTab.status.done',
  failed: 'sessionTab.status.failed',
  cancelled: 'sessionTab.status.cancelled',
}

const DETAIL_KEY: Record<string, MessageKey> = {
  timeout: 'sessionTab.status.timeout',
  abandoned: 'sessionTab.status.abandoned',
  interrupted: 'sessionTab.status.interrupted',
  blocked: 'sessionTab.status.blocked',
}

const PHASE_KEY: Record<StatusPhase, MessageKey> = {
  working: 'sessionTab.note.working',
  blocked: 'sessionTab.note.blocked',
  in_review: 'sessionTab.note.inReview',
  done: 'sessionTab.note.done',
}

/** A child's own progress note in words ("Blocked: waiting for the API key"). Plain text. */
export function noteLabel(note: StatusNote): string {
  const phase = t(PHASE_KEY[note.phase])
  return note.note ? fill(t('sessionTab.note'), { phase, note: note.note }) : phase
}

/** A child's state in words: the folded state, or the task's own when it says more. */
export function statusLabel(child: Pick<SubagentChild, 'status' | 'detail'>): string {
  const detail = child.status === 'failed' && child.detail ? DETAIL_KEY[child.detail] : undefined
  return t(detail ?? STATUS_KEY[child.status])
}

/** The row's accessible name: label, status and (once it has started) how long. */
export function rowName(child: SubagentChild, status: string, duration: string | null): string {
  const label = child.agentName ? `${child.label} (${child.agentName})` : child.label
  return duration === null
    ? fill(t('sessionTab.subagent.row.queued'), { label, status })
    : fill(t('sessionTab.subagent.row'), { label, status, duration })
}

/** "1 subagent", "9 subagents". */
export function subagentCount(count: number): string {
  return fill(
    t(count === 1 ? 'sessionTab.subagents.count.one' : 'sessionTab.subagents.count.many'),
    { count },
  )
}

/** "1 file · +4 −0", "5 files · +83 −6". */
export function changesSummary(files: number, added: number, removed: number): string {
  return fill(t(files === 1 ? 'sessionTab.diff.summary.one' : 'sessionTab.diff.summary.many'), {
    count: files,
    added,
    removed,
  })
}

/** The Changes row's right-hand side when there is nothing to count. */
export function idleChanges(reason: ChangesReason): string {
  if (reason === 'disabled') return t('sessionTab.changes.off')
  if (reason === 'no_checkpoints') return t('sessionTab.changes.none')
  return t('sessionTab.changes.unavailable')
}

const CHANGE_KEY: Record<ChangeStatus, MessageKey> = {
  added: 'sessionTab.diff.status.added',
  modified: 'sessionTab.diff.status.modified',
  deleted: 'sessionTab.diff.status.deleted',
  renamed: 'sessionTab.diff.status.renamed',
}

export function changeLabel(status: ChangeStatus): string {
  return t(CHANGE_KEY[status])
}

export const CHANGE_LETTER: Record<ChangeStatus, string> = {
  added: 'A',
  modified: 'M',
  deleted: 'D',
  renamed: 'R',
}

/** Why a session has no changes to show: a title and a sentence per reason. */
export const UNAVAILABLE: Record<ChangesReason, { title: MessageKey; body: MessageKey }> = {
  no_checkpoints: { title: 'sessionTab.diff.none.title', body: 'sessionTab.diff.none.body' },
  disabled: { title: 'sessionTab.diff.disabled.title', body: 'sessionTab.diff.disabled.body' },
  git_missing: {
    title: 'sessionTab.diff.gitMissing.title',
    body: 'sessionTab.diff.gitMissing.body',
  },
  error: { title: 'sessionTab.diff.error.title', body: 'sessionTab.diff.error.body' },
}

/** A path as its folder (with the trailing slash) and its name. */
export function splitPath(path: string): { dir: string; name: string } {
  const at = path.lastIndexOf('/')
  return at < 0 ? { dir: '', name: path } : { dir: path.slice(0, at + 1), name: path.slice(at + 1) }
}

/** The gateway's own words for a failure, when it gave any. */
export function errorText(error: unknown): string | undefined {
  return error instanceof Error && error.message ? error.message : undefined
}

/**
 * Up and Down move between the `selector` rows of a list, Home and End to its
 * ends: the same keys the Files tree answers to.
 */
export function rovingRow(
  list: HTMLElement,
  selector: string,
  key: string,
  active: Element | null,
): HTMLElement | null {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) return null
  const rows = [...list.querySelectorAll<HTMLElement>(selector)]
  const at = rows.indexOf(active as HTMLElement)
  if (at < 0) return null
  const next =
    key === 'Home'
      ? 0
      : key === 'End'
        ? rows.length - 1
        : Math.max(0, Math.min(rows.length - 1, at + (key === 'ArrowDown' ? 1 : -1)))
  return rows[next] ?? null
}
