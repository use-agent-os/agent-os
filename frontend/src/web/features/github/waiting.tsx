import { GitPullRequest } from 'lucide-react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { hasReadyChange } from '@/lib/attention-inbox'
import { threadName } from '@/lib/github/logic'
import { waitingText } from '@/lib/github/words'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { Shown, spelled } from './marks'
import '@/web/styles/waiting.css'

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

/**
 * Its number and title. The title is anybody's text: what hides in it gets a mark, and it
 * runs and is cut in its own direction, beside the number. *mark*: in a list of other
 * things, a sign that this one is from GitHub.
 */
export function TicketName({ ticket, mark = false }: { ticket: WorkTicket; mark?: boolean }) {
  return (
    <span className="wt-name" title={ticketLabel(ticket)}>
      <span className="wt-number">
        {mark ? (
          <>
            <GitPullRequest aria-hidden />
            <span className="sr-only">{t('webGithub.title')}</span>{' '}
          </>
        ) : null}
        #{ticket.number}
      </span>{' '}
      <span dir="auto" className="wt-title">
        {ticket.title.trim() ? <Shown name>{ticket.title}</Shown> : t('webGithub.untitled')}
      </span>
    </span>
  )
}

/** The line below its name: why it waits, then where, which a narrow screen may cut. */
export const ticketLine = (ticket: WorkTicket): string =>
  `${waitingText(ticket)} · ${spelled(ticket.repo)}`

/** Its whole name as one text, for a label. */
export function ticketLabel(ticket: WorkTicket): string {
  return `${spelled(threadName(ticket.repo, ticket.number))} ${spelled(ticket.title).trim() || t('webGithub.untitled')}`
}
