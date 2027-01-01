import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { isHeld, publishes } from './hold'
import { plain, threadName } from './logic'
import {
  changeHoldText,
  errorText,
  replyTrouble,
  stageText,
  ticketWhy,
  type FixText,
  type TicketNote,
} from './words'

// What a list of tickets says about each of them.

export function threadOf(ticket: WorkTicket, repo: string | null): string {
  return threadName(plain(ticket.repo), ticket.number, repo)
}

export interface RowNote extends Partial<TicketNote> {
  why: string
  /** What the ticket does now, said before what went wrong. */
  stage: string | null
}

/**
 * What the ticket does now. Where a change is published, no answer is saved yet. *held*:
 * nothing is published for now.
 */
export function stageOf(ticket: WorkTicket, held = false): string {
  if (!publishes(ticket)) return stageText(ticket.stage)
  return t(held ? 'webGithub.stagePublishWaits' : 'webGithub.stagePublishing')
}

/**
 * Why the ticket is where it is, when there is more to say than its stage. *held*: nothing
 * is published for now, so what the last try met is neither tried again nor in the way.
 */
export function rowNote(ticket: WorkTicket, repo: string | null, held = false): RowNote | null {
  const { stage, stageReason } = ticket
  const elsewhere = !!repo && ticket.repo.toLowerCase() !== repo.toLowerCase()
  if (stage === 'needs_you') {
    const said = { stage: null, ...ticketWhy(stageReason) }
    // Asking again does not help there; a reply that was posted can still be looked at.
    if (!elsewhere || stageReason === 'posted_as_other_account') return said
    return {
      ...said,
      todo: t('webGithub.doNotRead'),
      next: t('webGithub.nextNotRead'),
      setting: 'work.github.repo',
    }
  }
  // Neither runs nor posts while another repository is read. The gateway writes
  // that down only when the ticket would have had its turn, so go by the names.
  const waits = stage === 'queued' || stage === 'replying'
  if (waits && elsewhere) {
    const said = { ...ticketWhy('repository_changed'), setting: 'work.github.repo' }
    if (stage === 'queued') return { ...said, stage: stageText(stage) }
    const [now, next] = publishes(ticket)
      ? [t('webGithub.stagePublishWaits'), t('webGithub.nextRepositoryPublish')]
      : [t('webGithub.stageReplyWaits'), t('webGithub.nextRepositoryReply')]
    return { ...said, stage: now, next }
  }
  // Its repository is read again, and the ticket had no turn since.
  if (!stageReason || (waits && stageReason === 'repository_changed')) return null
  if (held && publishes(ticket)) return null
  if (stage === 'replying') {
    const why = t('webGithub.lastTry', { why: replyTrouble(stageReason) ?? '' })
    const now = stageOf(ticket)
    if (!publishes(ticket)) return { stage: now, why, next: t('webGithub.nextReplying') }
    const { fix, setting } = errorText(stageReason)
    const next = `${fix} ${t('webGithub.nextPublishing')}`
    return { stage: now, why, next, setting: setting ?? undefined }
  }
  return { stage: stageText(stage), ...ticketWhy(stageReason) }
}

/** Whether requests for a change wait for now, in a gateway that takes some. */
export const changesWait = (status: WorkStatusResult | undefined): boolean =>
  status?.change.state === 'blocked' && status.change.reason !== 'not_available'

/**
 * Why, and what to do about it. Null while all of GitHub work is held, as the page says that
 * once, above the tickets.
 */
export const heldWhy = (
  ticket: WorkTicket,
  status: WorkStatusResult | undefined,
): FixText | null =>
  status && !status.reason && isHeld(ticket, status) ? changeHoldText(status.change.reason) : null

/**
 * {@link rowNote} for a row in the list. A closed one names what holds the change of its
 * ticket; an opened one says that in full below.
 */
export function listNote(
  ticket: WorkTicket,
  repo: string | null,
  status: WorkStatusResult | undefined,
  open: boolean,
): RowNote | null {
  const held = isHeld(ticket, status)
  const why = open ? null : heldWhy(ticket, status)
  if (!why) return rowNote(ticket, repo, held)
  return { stage: stageOf(ticket, held), why: t('webGithub.whyHeld', { why: why.title }) }
}

/** What a run can fail with, one for an answer and one for a change alike. */
const RUN_FAILED = /^(timed_out|run_failed|no_answer|interrupted)$/
/** What a reply can fail with. */
const REPLY_FAILED = /^(delivery_timeout|reply_.*)$/

/**
 * The next step in full, for a ticket that is opened; null where there is none to say.
 * *waits*: {@link changesWait}. The gateway does not say of a ticket whether one waits there.
 * *held*: `isHeld`.
 */
export function nextStep(
  ticket: WorkTicket,
  repo: string | null,
  waits = false,
  held = false,
): string | null {
  const found = rowNote(ticket, repo, held)?.next
  if (found == null) {
    if (!publishes(ticket)) return null
    return t(held ? 'webGithub.standApprovedHeld' : 'webGithub.nextPublishing')
  }
  const here = ticket.repo.toLowerCase() === repo?.toLowerCase() && !ticket.isPull
  const why = ticket.stage === 'needs_you' ? (ticket.stageReason ?? '') : ''
  // The latest run was the change's own: that request is used up, and nothing goes on.
  const own = ticket.change?.attempt === ticket.attempt
  const beside = REPLY_FAILED.test(why) || (RUN_FAILED.test(why) && !own)
  return waits && here && beside ? `${found} ${t('webGithub.nextBesideChange')}` : found
}

/** What a stop does to a ticket, by the stage it is in. */
export function stopEffect(ticket: {
  stage: string
  change?: WorkTicket['change']
}): string | null {
  if (publishes(ticket)) return t('webGithub.stopPublishing')
  switch (ticket.stage) {
    case 'queued':
      return t('webGithub.stopQueued')
    case 'running':
      return t('webGithub.stopRunning')
    case 'replying':
      return t('webGithub.stopReplying')
    case 'answered':
      return t('webGithub.stopAnswered')
    case 'needs_you':
      return t('webGithub.stopNeedsYou')
    default:
      return null
  }
}
