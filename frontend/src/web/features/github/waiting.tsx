import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { hasReadyChange } from '@/lib/attention-inbox'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { threadName } from './logic'
import { Shown, spelled } from './marks'

// A ticket that waits for the owner, as Home and the Inbox list it. Why it waits
// is said by `waitingText` (words.ts).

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

const thread = (ticket: WorkTicket) => threadName(ticket.repo, ticket.number)

/** Its thread and title. The title is anybody's text: what hides in it gets a mark. */
export function TicketName({ ticket }: { ticket: WorkTicket }) {
  return (
    <>
      <Shown name>{thread(ticket)}</Shown>{' '}
      <bdi>
        {ticket.title.trim() ? <Shown name>{ticket.title}</Shown> : t('webGithub.untitled')}
      </bdi>
    </>
  )
}

/** The same as one text, for a label. */
export function ticketLabel(ticket: WorkTicket): string {
  return `${spelled(thread(ticket))} ${spelled(ticket.title).trim() || t('webGithub.untitled')}`
}
