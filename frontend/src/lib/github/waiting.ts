import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { hasReadyChange } from '@/lib/attention-inbox'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { threadName } from './logic'
import { spelled } from './marks'
import { waitingText } from './words'

// A ticket that waits for the owner, in a list of other things that wait.

/** Where the owner deals with it: the change when one is ready, else the ticket. */
export function ticketPath(ticket: WorkTicket): string {
  const id = encodeURIComponent(ticket.ticketId)
  return hasReadyChange(ticket) ? `/github?review=${id}` : `/github?ticket=${id}`
}

/** The line below its name: why it waits, then where, which a narrow screen may cut. */
export const ticketLine = (ticket: WorkTicket): string =>
  `${waitingText(ticket)} · ${spelled(ticket.repo)}`

/** Its whole name as one text, for a label. */
export function ticketLabel(ticket: WorkTicket): string {
  return `${spelled(threadName(ticket.repo, ticket.number))} ${spelled(ticket.title).trim() || t('webGithub.untitled')}`
}
