import { Link } from 'react-router'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { Shown } from '@/lib/github/marks'
import { ticketLabel, ticketLine } from '@/lib/github/waiting'
import { waitingGlyph } from '@/lib/github/words'
import { StatusGlyph, activityStateLabel } from '@/views/activity/StatusGlyph'
import { t } from '~/i18n'
import {
  githubPath,
  shownTicket,
  ticketTarget,
  useGitHubNeeds,
  type TicketRowProps,
} from '~/lib/github-needs'

/**
 * A GitHub ticket that needs the owner. It is dealt with on the GitHub page, so the row
 * as a whole is the link there. The title is anybody's text: what hides in it gets a
 * mark, and it runs and is cut in its own direction, beside the number.
 */
export function AttentionTicket({ item, onNavigate }: TicketRowProps) {
  const changes = useGitHubNeeds((s) => s.changes)
  if (!item.ticket) return null
  const ticket = shownTicket(item.ticket, changes)
  const state = waitingGlyph(ticket)
  return (
    <article
      className="attn__item attn__item--link"
      data-tone={state === 'failed' ? 'danger' : 'warn'}
      data-kind="github"
      aria-label={ticketLabel(ticket)}
    >
      <Link
        to={githubPath(ticketTarget(ticket))}
        title={ticketLabel(ticket)}
        className="attn__open"
        onClick={onNavigate}
      >
        <span className="attn__item-head">
          <StatusGlyph state={state} label={activityStateLabel(state)} />
          <span className="attn__kind">{t('sidebar.github')}</span>
          <span className="attn__number">#{ticket.number}</span>
          <span dir="auto" className="attn__item-title">
            {ticket.title.trim() ? (
              <Shown name>{ticket.title}</Shown>
            ) : (
              tShared('webGithub.untitled')
            )}
          </span>
        </span>
        <span className="attn__detail">{ticketLine(ticket)}</span>
      </Link>
    </article>
  )
}
