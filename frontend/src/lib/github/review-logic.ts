import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkStatusResult } from '@/lib/protocol/work.generated'
import type {
  WorkChange,
  WorkChangeChecks,
  WorkChangeFile,
} from '@/lib/protocol/work_change.generated'
import { NOT_CONNECTED } from '@/lib/ws-rpc'
import { errorCode, readErrorText } from './logic'
import { spelled } from './marks'
import type { PatchLine } from './patch'
import {
  changeHoldText,
  changeStateText,
  holdText,
  publicText,
  ticketWhy,
  type FixText,
} from './words'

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

// ── what is said and offered ────────────────────────────────────────────────

/** Why a run left no change. The time limit of a question is not that of a change. */
export const failedWhy = (reason: string | null | undefined): string =>
  reason === 'timed_out' ? t('webGithub.failedTimedOut') : ticketWhy(reason).why

/**
 * What leads on then. For what any run can end with, the ticket's own text speaks of a
 * mention, and a plain one asks for an answer.
 */
export function failedNext(reason: string | null | undefined): string {
  switch (reason) {
    case 'timed_out':
    case 'interrupted':
      return t('webGithub.nextChangeFailed')
    case 'run_failed':
    case 'no_answer':
      return t('webGithub.failedNextLog')
    default:
      return ticketWhy(reason).next
  }
}

/** Said in place of a pull request while *change* names none. None is promised once it is over. */
export function noPullText({ state }: Pick<WorkChange, 'state'>): string {
  const over = state === 'discarded' || state === 'superseded'
  return t(over ? 'webGithub.pullNone' : 'webGithub.pullNew')
}

/**
 * What approving does, as a name and a sentence. *ahead*: approving is still to come.
 * *held*: nothing can be approved for now, so nothing is promised; null while that is
 * not known.
 */
export function planText(
  { head, pull }: WorkChange,
  thread: string,
  { ahead, held }: { ahead: boolean; held: boolean | null },
): { title: string; lead: string | null } {
  if (!ahead) return { title: t('webGithub.planTitleOver'), lead: null }
  const title = held ? t('webGithub.planTitleHeld') : t('webGithub.planTitle')
  if (held === null) return { title, lead: t('webGithub.planUnknown') }
  const lead = pull
    ? t(held ? 'webGithub.planUpdateHeld' : 'webGithub.planUpdate', {
        pull: String(pull.number),
        thread,
      })
    : t(held ? 'webGithub.planNewHeld' : 'webGithub.planNew', {
        owner: spelled(head?.owner ?? ''),
        thread,
      })
  return { title, lead }
}

/**
 * Whether something of *change* is public, or null while that is not known. *current*:
 * the page shows what the gateway says now, and not what it said before it was gone.
 * *newer*: another version is there, and this one is not read any more.
 */
export function publicNow(
  change: WorkChange,
  { current, newer }: { current: boolean; newer: WorkChange | null },
): string | null {
  return current && !newer ? publicText(change) : null
}

export interface TextForGitHub {
  name: string
  text: string
  hint?: string
}

/**
 * The texts an approval makes public. A pull request that is there keeps its own:
 * *kept* says so.
 */
export function publicTexts(
  change: WorkChange,
  thread: string,
): { kept: string | null; texts: TextForGitHub[] } {
  const { pull } = change
  const answer: TextForGitHub[] = [
    {
      name: t('webGithub.textReply', { thread }),
      text: change.reply ?? '',
      hint: t('webGithub.textReplyHint'),
    },
    { name: t('webGithub.textCommit'), text: (change.commitMessage ?? '').trimEnd() },
  ]
  // An update pushes the commit and answers; it does not write these two again.
  if (pull && change.state !== 'published') {
    return { kept: t('webGithub.textsKept', { pull: String(pull.number) }), texts: answer }
  }
  const request = [
    { name: t('webGithub.textTitle'), text: change.title ?? '' },
    { name: t('webGithub.textBody'), text: change.body ?? '' },
  ]
  return { kept: null, texts: [...request, ...answer] }
}

/** Off: it is there, and *why* says why nothing happens. Null: it is not offered at all. */
export type Offer = 'on' | 'off' | null

/**
 * The decisions on *change* now. *ready*: it waits for one; else it can only be asked for
 * again. Without a digest it is not what the gateway wrote, and cannot be approved.
 */
export function offersOf(
  change: WorkChange,
  { ready, held, connected }: { ready: boolean; held: FixText | null; connected: boolean },
): { approve: Offer; revise: Offer; discard: Offer; why: string | null } {
  const stopped = !connected || !!held
  let why: string | null = null
  if (!connected) why = t('webGithub.decideOffline')
  else if (held) {
    why = t('webGithub.decideHeldShort', { why: held.title })
    // Of a run that left nothing there is nothing to discard.
    if (ready) why += ` ${t('webGithub.decideHeldDiscard')}`
  } else if (ready && !change.approvalDigest) why = t('webGithub.decideTampered')
  const offer = (off: boolean): Offer => (off ? 'off' : 'on')
  return {
    approve: ready ? offer(stopped || !change.approvalDigest) : null,
    revise: offer(stopped),
    discard: ready ? offer(!connected) : null,
    why,
  }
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

/** One letter for what became of a file, as git has it. */
export const FILE_LETTERS: Record<WorkChangeFile['status'], string> = {
  added: 'A',
  modified: 'M',
  deleted: 'D',
  renamed: 'R',
}

export function fileStatusText(status: WorkChangeFile['status']): string {
  switch (status) {
    case 'added':
      return t('webGithub.fileAdded')
    case 'deleted':
      return t('webGithub.fileDeleted')
    case 'renamed':
      return t('webGithub.fileRenamed')
    default:
      return t('webGithub.fileModified')
  }
}

/**
 * How long the gateway keeps the lines of a version that was discarded or replaced:
 * `KEEP_LINES_DAYS` in `src/agentos/work/change.py`, which a test there compares.
 */
export const KEEP_LINES_DAYS = 30

/**
 * What a discard of *change* means: *ahead* of it, or after it. Nothing is said of its lines
 * where it was approved once: it may be public, so the gateway keeps them.
 */
export function discardText(
  { approvedAt, pushedAt }: Pick<WorkChange, 'approvedAt' | 'pushedAt'>,
  { ahead }: { ahead: boolean },
): string {
  const kept = approvedAt != null || pushedAt != null
  if (kept) return t(ahead ? 'webGithub.discardBody' : 'webGithub.standDiscarded')
  const days = { days: KEEP_LINES_DAYS }
  return t(ahead ? 'webGithub.discardBodyLines' : 'webGithub.standDiscardedLines', days)
}

/** Why the lines of a file did not come. *gone*: they never will, so nothing to try again. */
export function noLinesText(error: unknown): { gone: boolean; text: string } {
  const { reason } = ((error as { details?: unknown } | null)?.details ?? {}) as { reason?: string }
  if (errorCode(error) !== 'UNAVAILABLE') {
    return { gone: false, text: spelled(readErrorText(error)) }
  }
  return reason === 'not_kept'
    ? { gone: true, text: t('webGithub.linesNotKept', { days: KEEP_LINES_DAYS }) }
    : { gone: false, text: t('webGithub.linesUnavailable') }
}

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
  /** Nobody said that it was not taken: it may have gone through. */
  unsure?: boolean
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
  // It never left, or was turned away before anything ran: the gateway looks at the device
  // and its signature first. Any other end, a code included, may have come later.
  const code = errorCode(error)
  if (!code && message === NOT_CONNECTED) return { text: t('webGithub.decideNotConnected') }
  if (code?.startsWith('device.')) return { text: t('webGithub.decideRefused', { message }) }
  return { unsure: true, text: t('webGithub.decideFailed', { message }) }
}
