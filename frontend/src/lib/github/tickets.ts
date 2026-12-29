import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { plain, threadName } from './logic'
import { replyTrouble, stageText, ticketWhy, type TicketNote } from './words'

// What a list of tickets says about each of them.

export function threadOf(ticket: WorkTicket, repo: string | null): string {
  return threadName(plain(ticket.repo), ticket.number, repo)
}

export interface RowNote extends Partial<TicketNote> {
  why: string
  /** What the ticket does now, said before what went wrong. */
  stage: string | null
}

/** Why the ticket is where it is, when there is more to say than its stage. */
export function rowNote(ticket: WorkTicket, repo: string | null): RowNote | null {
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
    const saved = stage === 'replying'
    return {
      ...ticketWhy('repository_changed'),
      stage: saved ? t('webGithub.stageReplyWaits') : stageText(stage),
      ...(saved ? { next: t('webGithub.nextRepositoryReply') } : {}),
      setting: 'work.github.repo',
    }
  }
  // Its repository is read again, and the ticket had no turn since.
  if (!stageReason || (waits && stageReason === 'repository_changed')) return null
  if (stage === 'replying') {
    const why = replyTrouble(stageReason) ?? ''
    return {
      stage: stageText(stage),
      why: t('webGithub.lastTry', { why }),
      next: t('webGithub.nextReplying'),
    }
  }
  return { stage: stageText(stage), ...ticketWhy(stageReason) }
}

/** What a stop does to a ticket in this stage. */
export function stopEffect(stage: string): string | null {
  switch (stage) {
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
