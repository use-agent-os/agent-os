import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import type {
  WorkChange,
  WorkChangeChecks,
  WorkChangeFile,
} from '@/lib/protocol/work_change.generated'
import { errorCode } from './logic'
import type { PatchLine } from './patch'
import { changeHoldText, changeStateText, holdText, type FixText } from './words'

// ── which version is on the page ────────────────────────────────────────────

/** What is read and decided on: everything but where the change stands. */
function content(change: WorkChange): string {
  const { ticketId, attempt, repo, number, baseBranch, baseSha, parentSha, commit } = change
  const { title, body, reply, commitMessage, note, files, checks, head } = change
  // The fork's name is known, and a pull request there, once it is published.
  const target = [ticketId, attempt, repo, number, baseBranch, baseSha, parentSha, commit]
  const texts = [head?.owner, head?.branch, title, body, reply, commitMessage, note]
  return JSON.stringify([target, texts, files, checks])
}

/** The version on the page. */
export interface ShownChange {
  change: WorkChange
  /** Its digest, also while it is not up for a decision and the gateway gives none. */
  digest: string | null
}

/**
 * Whether *now* is the version *shown*, wherever it stands by now. A version that
 * waits has a digest, always the same one, and none once it is not what the gateway
 * wrote. Another digest is another version, whatever else looks the same.
 */
export function sameVersion({ change, digest }: ShownChange, now: WorkChange): boolean {
  if (change === now) return true
  const known = digest !== null || change.state === 'ready'
  if (known && now.state === 'ready' && (now.approvalDigest ?? null) !== digest) return false
  return content(change) === content(now)
}

/**
 * Whether *now* may take the place of *shown* unasked: it is the same version, or
 * there was nothing to read yet. Anything else waits until the owner asks for it.
 */
export function follows(shown: ShownChange | null, now: WorkChange): boolean {
  return !shown || shown.change.commit == null || sameVersion(shown, now)
}

/**
 * Whether *now* is not the version, or does not stand where it stood, when *about* was
 * put up for a decision. Then that decision is over, whatever comes after it.
 */
export function movedOn(about: WorkChange, now: WorkChange | null): boolean {
  if (!now) return true
  const terms = ({ attempt, commit, approvalDigest, state, approvedAt, pushedAt }: WorkChange) =>
    JSON.stringify([attempt, commit, approvalDigest, state, approvedAt, pushedAt])
  return terms(about) !== terms(now)
}

export function show(now: WorkChange, before: ShownChange | null = null): ShownChange {
  const same = before && sameVersion(before, now)
  return { change: now, digest: now.approvalDigest ?? (same ? before.digest : null) }
}

// ── why nothing can be published ────────────────────────────────────────────

/** Why nothing is written or published for this change now, or null when nothing holds it. */
export function holdOf(change: WorkChange, status: WorkStatusResult | undefined): FixText | null {
  if (!status) return null
  // `disabled` is the word for either switch: without the first the second does nothing.
  if (status.state === 'off') return holdText(status.reason)
  if (status.change.state !== 'ready') return changeHoldText(status.change.reason)
  const here = change.repo.toLowerCase() === (status.repo ?? '').toLowerCase()
  return here ? null : changeHoldText('repository_changed')
}

// ── the check ───────────────────────────────────────────────────────────────

/** Why the owner has to look twice, for the confirmation; null when the checks passed. */
export function checkWarning(checks: WorkChangeChecks | null | undefined): string | null {
  if (!checks) return t('webGithub.confirmNoCheck')
  switch (checks.state) {
    case 'passed':
      return null
    case 'timed_out':
      return t('webGithub.confirmTimedOut')
    case 'not_started':
      return t('webGithub.confirmNotStarted')
    default:
      return checks.exitCode == null
        ? t('webGithub.confirmStopped')
        : t('webGithub.confirmFailed', { code: checks.exitCode })
  }
}

/** The command as one line; an argument with a space or a quote in it is quoted. */
export function commandLine(command: readonly string[]): string {
  return command.map((arg) => (/^[\w@%+=:,./-]+$/.test(arg) ? arg : JSON.stringify(arg))).join(' ')
}

/** `850 ms`, `12 s`, `3 min 5 s`. */
export function duration(ms: number): string {
  if (ms < 1000) return t('webGithub.tookMs', { ms: Math.round(ms) })
  const seconds = Math.round(ms / 1000)
  if (seconds < 60) return t('webGithub.tookSeconds', { count: seconds })
  return t('webGithub.tookMinutes', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 })
}

// ── files ───────────────────────────────────────────────────────────────────

/** A file with more changed lines than this starts closed. */
export const LONG_FILE = 400

export const changedLines = (file: WorkChangeFile) => file.added + file.removed
export const startsOpen = (file: WorkChangeFile) => changedLines(file) <= LONG_FILE

/** Whether the lines that came are as many as the gateway counted for *file*. */
export function complete(file: WorkChangeFile, lines: readonly PatchLine[]): boolean {
  const count = (kind: PatchLine['kind']) => lines.filter((line) => line.kind === kind).length
  return count('add') === file.added && count('del') === file.removed
}

// ── a decision the gateway did not take ─────────────────────────────────────

export interface Refusal {
  /** Only a proved owner decides. *via*: why this browser is not taken for one. */
  unproved?: { via?: string }
  /** What was read is not up for this decision: nothing to try again. */
  over?: boolean
  text: string
}

/** What came of a decision that failed, in words. */
export function refusalOf(error: unknown): Refusal {
  const details = ((error as { details?: unknown } | null)?.details ?? {}) as {
    via?: string
    reason?: string
    state?: string
  }
  switch (errorCode(error)) {
    case 'work.operator_required':
      return { unproved: { via: details.via }, text: '' }
    case 'work.change_held': {
      const why = changeHoldText(details.reason)
      return { text: t('webGithub.decideHeld', { why: why.title, fix: why.fix }) }
    }
    case 'work.change_terms_changed':
      return { over: true, text: t('webGithub.decideOther') }
    case 'work.change_not_ready': {
      const state = changeStateText(details.state ?? '')
      return { over: true, text: t('webGithub.decideTooLate', { state }) }
    }
    case 'work.not_found':
      return { over: true, text: t('webGithub.decideGone') }
  }
  // The signing sheet was closed (`lib/passkey-request.ts`): nothing was sent.
  if ((error as Error | null)?.name === 'SignCancelled') {
    return { text: t('webGithub.decideNotSigned') }
  }
  const message = error instanceof Error ? error.message : String(error)
  return { text: t('webGithub.decideFailed', { message }) }
}
