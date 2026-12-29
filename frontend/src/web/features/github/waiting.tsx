import { GitPullRequest } from 'lucide-react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { ticketLabel } from '@/lib/github/waiting'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { Shown } from './marks'
import '@/web/styles/waiting.css'

// A ticket that waits for the owner, as Home and the Inbox list it.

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
