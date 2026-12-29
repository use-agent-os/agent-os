import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { hasReadyChange } from '@/lib/attention-inbox'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { threadName } from './logic'
import { Shown, spelled } from './marks'
import { waitingText } from './words'

// A ticket that waits for the owner, as Home and the Inbox list it.

/** Where the owner deals with it: the change when one is ready, else the ticket. */
export function ticketPath(ticket: WorkTicket): string {
  const id = encodeURIComponent(ticket.ticketId)
  return hasReadyChange(ticket) ? `/github?review=${id}` : `/github?ticket=${id}`
}

/**
 * The `state` of a link to `ticketPath`. The GitHub page then goes on at the opened
 * ticket with the keyboard and the view, as it does for one who comes back from its change.
 */
export const TO_TICKET = { from: 'review' }

/** Its number and title. The title is anybody's text: what hides in it gets a mark. */
export function TicketName({ ticket }: { ticket: WorkTicket }) {
  return (
    <>
      <span className="font-normal text-text-muted">#{ticket.number}</span>{' '}
      <bdi>
        {ticket.title.trim() ? <Shown name>{ticket.title}</Shown> : t('webGithub.untitled')}
      </bdi>
    </>
  )
}

/** The line below its name: why it waits, then where, which a narrow screen may cut. */
export const ticketLine = (ticket: WorkTicket): string =>
  `${waitingText(ticket)} · ${spelled(ticket.repo)}`

/** Its whole name as one text, for a label. */
export function ticketLabel(ticket: WorkTicket): string {
  return `${spelled(threadName(ticket.repo, ticket.number))} ${spelled(ticket.title).trim() || t('webGithub.untitled')}`
}
