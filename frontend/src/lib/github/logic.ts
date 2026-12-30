import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'

// ── text and links from GitHub ──────────────────────────────────────────────

const CONTROLS = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g
// Marks that hide in the text or turn its direction around. The joiners
// (U+200C, U+200D) stay: scripts and emoji need them.
const HIDDEN =
  /[\u00ad\u061c\u200b\u200e\u200f\u202a-\u202e\u2060-\u206f\ufeff\u{e0000}-\u{e007f}]/gu

/** Text from GitHub as one plain line: no line breaks, no direction overrides. */
export function plain(text: string | null | undefined): string {
  return (text ?? '').replace(CONTROLS, ' ').replace(HIDDEN, '').replace(/\s+/g, ' ').trim()
}

/** *url* when it is a page of https://github.com/, else null: nothing else is linked. */
export function githubUrl(url: string | null | undefined): string | null {
  if (!url) return null
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return null
  }
  const ok =
    parsed.protocol === 'https:' &&
    parsed.host === 'github.com' &&
    !parsed.username &&
    !parsed.password
  return ok ? parsed.href : null
}

/** `#7` in the repository that is read, `owner/name#7` in any other. */
export function threadName(repo: string, number: number | string, current?: string | null): string {
  return repo.toLowerCase() === (current ?? '').toLowerCase() ? `#${number}` : `${repo}#${number}`
}

/** An event's `repoThread` (`owner/name#7`) the same way. */
export function eventThread(repoThread: string, current?: string | null): string {
  const at = repoThread.lastIndexOf('#')
  if (at < 0) return plain(repoThread)
  return threadName(plain(repoThread.slice(0, at)), plain(repoThread.slice(at + 1)), current)
}

// ── time ────────────────────────────────────────────────────────────────────

/** `20s ago`, `4m ago`. A time in the future (another clock) reads as just now. */
export function ago(at: number, now: number): string {
  const seconds = Math.floor((now - at) / 1000)
  if (seconds < 5) return t('webGithub.agoNow')
  if (seconds < 60) return t('webGithub.agoSeconds', { count: Math.floor(seconds / 5) * 5 })
  if (seconds < 3600) return t('webGithub.agoMinutes', { count: Math.floor(seconds / 60) })
  if (seconds < 86_400) return t('webGithub.agoHours', { count: Math.floor(seconds / 3600) })
  return t('webGithub.agoDays', { count: Math.floor(seconds / 86_400) })
}

/** `in 40s`, `in 8m`; `now` once it is due. */
export function until(at: number, now: number): string {
  const seconds = Math.ceil((at - now) / 1000)
  if (seconds <= 0) return t('webGithub.inNow')
  if (seconds < 90) return t('webGithub.inSeconds', { count: Math.ceil(seconds / 5) * 5 })
  if (seconds < 5400) return t('webGithub.inMinutes', { count: Math.round(seconds / 60) })
  return t('webGithub.inHours', { count: Math.round(seconds / 3600) })
}

// ── the source ──────────────────────────────────────────────────────────────

const AFTER_POLL_MS = 2_000
const SOONEST_MS = 10_000
const LATEST_MS = 5 * 60_000
const HELD_MS = 60_000

/**
 * How long after `work.status` was read to read it again. A read of GitHub that
 * finds nothing sends no `work.changed`, so the times on the page would stand
 * still: the status is read once more shortly after each read is due. Off never
 * changes without a restart.
 */
export function statusDelay(status: WorkStatusResult | undefined, readAt: number): number | false {
  if (!status || status.state === 'off') return false
  if (status.state === 'blocked' || status.state === 'held') return HELD_MS
  if (status.nextPollAt == null) return SOONEST_MS
  const due = status.nextPollAt - readAt + AFTER_POLL_MS
  return Math.min(LATEST_MS, Math.max(SOONEST_MS, due))
}

/** GitHub that is read less often than this is not "being read". */
export const FRESH_MS = 10 * 60_000
/** What a read itself may take, on top of the pause between two of them. */
export const READ_MS = 60_000

/**
 * What is known about reading while the gateway names nothing that holds it:
 *
 * - `reading`: the next read follows soon on the last one, and is not overdue.
 *   Only then does an empty list mean that nothing needs the owner.
 * - `waiting`: the two are far apart, or the last read is long ago. GitHub asked
 *   for a pause, or the owner reads seldom.
 * - `starting`: nothing was read yet, or no next read is planned yet.
 * - `unknown`: what is shown is an old answer; the gateway did not give a new one.
 */
export type Pace = 'reading' | 'waiting' | 'starting' | 'unknown'

export function paceOf(status: WorkStatusResult, answered: boolean, now: number): Pace {
  if (!answered) return 'unknown'
  if (status.lastOkAt == null || status.nextPollAt == null) return 'starting'
  // By the pause between the reads, not by where *now* is in it: else the answer
  // changes twice in every pause of 10 to 20 minutes.
  const often = status.nextPollAt - status.lastOkAt <= FRESH_MS + READ_MS
  return often && now - status.lastOkAt <= FRESH_MS + 2 * READ_MS ? 'reading' : 'waiting'
}

/** The parts `work.changed` names; every part when it has no list. */
export type Part = 'source' | 'events' | 'tickets' | 'changes'
export const PARTS: readonly Part[] = ['source', 'events', 'tickets', 'changes']

export function changedParts(payload: unknown): readonly Part[] {
  const reasons = (payload as { reasons?: unknown } | null)?.reasons
  if (!Array.isArray(reasons)) return PARTS
  return PARTS.filter((part) => reasons.includes(part))
}

// ── tickets ─────────────────────────────────────────────────────────────────

export type Stage = WorkTicket['stage']

/**
 * Each ticket once, as it was last changed: lists are read one after another,
 * so a ticket that moves can be in two of them for a moment.
 */
export function freshest(rows: readonly WorkTicket[]): Map<string, WorkTicket> {
  const found = new Map<string, WorkTicket>()
  for (const row of rows) {
    const known = found.get(row.ticketId)
    if (!known || row.updatedAt > known.updatedAt) found.set(row.ticketId, row)
  }
  return found
}

/** The groups in reading order; what needs you is always read and always first. */
export const GROUPS = {
  working: ['running', 'replying', 'queued'],
  answered: ['answered'],
  stopped: ['stopped'],
} as const satisfies Record<string, readonly Stage[]>
export type Group = keyof typeof GROUPS
export type Show = 'all' | Group

export function showFrom(value: string | null): Show {
  return value && Object.hasOwn(GROUPS, value) ? (value as Group) : 'all'
}

// ── a button that confirms ──────────────────────────────────────────────────

/**
 * Whether a click is the second half of a double click. That never confirms anything:
 * it was meant for the button which opened the dialog, and lands on whatever came up
 * under the pointer. A key and a screen reader click with no count at all.
 */
export const isSecondClick = (event: { detail: number }) => event.detail > 1

// ── errors ──────────────────────────────────────────────────────────────────

export function errorCode(error: unknown): string | null {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' ? code : null
}

export function readErrorText(error: unknown): string {
  switch (errorCode(error)) {
    case 'work.operator_required':
      return t('webGithub.refused')
    case 'UNAVAILABLE':
      return t('webGithub.unavailable')
    default:
      return error instanceof Error ? error.message : String(error ?? '')
  }
}
