import { ChevronDown } from 'lucide-react'
import { useId, type ReactNode } from 'react'
import { Link } from 'react-router'
import { formatNumber, t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { Button } from '@/web/components/ui/button'
import { LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { DecisionList } from './Decisions'
import { plain, threadName } from './logic'
import { GitHubLink, Older, ReadError, When } from './parts'
import { useEvents } from './use-work'
import { replyTrouble, stageGlyph, stageText, ticketWhy } from './words'

// Tickets as rows that open in place: the row's title is the button, the links
// beside it stay links. An open row shows what was decided on each comment.

/** Comments of one ticket per page. */
const COMMENTS = 20

export interface RowContext {
  now: number
  /** The repository that is read: its threads are named by number alone. */
  repo: string | null
  open: string | null
  onToggle: (ticketId: string) => void
  onStop: (ticket: WorkTicket) => void
}

export function threadOf(ticket: WorkTicket, repo: string | null): string {
  return threadName(plain(ticket.repo), ticket.number, repo)
}

/** Why the ticket is where it is, when there is more to say than its stage. */
function note(ticket: WorkTicket): { why: string; next: string } | null {
  if (ticket.stage === 'needs_you') return ticketWhy(ticket.stageReason)
  if (ticket.stage === 'replying') {
    const why = replyTrouble(ticket.stageReason)
    return why ? { why: t('webGithub.lastTry', { why }), next: t('webGithub.nextReplying') } : null
  }
  // The owner's own stop gives no reason.
  return ticket.stageReason ? ticketWhy(ticket.stageReason) : null
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

function Detail({ ticket, id, context }: { ticket: WorkTicket; id: string; context: RowContext }) {
  const { now, repo } = context
  const comments = useEvents(ticket.ticketId, COMMENTS)
  const thread = threadOf(ticket, repo)
  const rows = comments.data?.rows
  const next = note(ticket)?.next
  return (
    <div
      id={id}
      role="region"
      aria-label={t('webGithub.detailLabelFor', { thread })}
      className="gh-detail"
    >
      {next ? <p className="gh-next">{next}</p> : null}
      <h4 className="gh-label">{t('webGithub.commentsTitle')}</h4>
      {comments.isError ? (
        <ReadError title={t('webGithub.commentsError')} query={comments} />
      ) : null}
      {rows ? (
        rows.length ? (
          <DecisionList events={rows} now={now} repo={repo} inThread />
        ) : (
          <p className="gh-note">{t('webGithub.commentsEmpty')}</p>
        )
      ) : comments.isError ? null : (
        <LoadingRegion label={t('webGithub.commentsLoading')}>
          <Skeleton className="h-10" />
        </LoadingRegion>
      )}
      {comments.data?.next ? (
        <Older loading={comments.loadingOlder} onClick={() => void comments.showOlder()} />
      ) : null}
      {ticket.sessionKey ? <p className="gh-note">{t('webGithub.sessionNote')}</p> : null}
      <div className="gh-detail-foot">
        <dl className="gh-detail-facts">
          <Fact label={t('webGithub.factAgent')}>{ticket.agentId}</Fact>
          <Fact label={t('webGithub.factRuns')}>{formatNumber(ticket.attempt)}</Fact>
          <Fact label={t('webGithub.factOpened')}>
            <When at={ticket.createdAt} now={now} />
          </Fact>
        </dl>
        {ticket.endedAt == null ? (
          <Button
            size="sm"
            variant="outline"
            aria-label={t('webGithub.stopLabel', { thread })}
            onClick={() => context.onStop(ticket)}
          >
            {t('webGithub.stop')}
          </Button>
        ) : null}
      </div>
    </div>
  )
}

export function TicketRow({ ticket, context }: { ticket: WorkTicket; context: RowContext }) {
  const { now, repo } = context
  const id = useId()
  const open = context.open === ticket.ticketId
  const thread = threadOf(ticket, repo)
  const needsYou = ticket.stage === 'needs_you'
  const why = note(ticket)?.why
  const login = plain(ticket.openedBy)
  const asked = login ? t('webGithub.askedBy', { login }) : t('webGithub.askedBySomeone')
  return (
    <li className="gh-ticket" data-stage={ticket.stage} data-open={open || undefined}>
      <div className="gh-ticket-row">
        <span aria-hidden className="gh-glyph">
          <StatusGlyph state={stageGlyph(ticket.stage)} size={needsYou ? 18 : 14} />
        </span>
        <div className="gh-ticket-text">
          <h3 className="gh-ticket-title">
            <button
              type="button"
              data-ticket={ticket.ticketId}
              aria-expanded={open}
              aria-controls={open ? id : undefined}
              onClick={() => context.onToggle(ticket.ticketId)}
            >
              <span className="gh-thread">{thread}</span>{' '}
              <bdi>{plain(ticket.title) || t('webGithub.untitled')}</bdi>
            </button>
          </h3>
          {why ? <p className="gh-why">{why}</p> : null}
          <div className="gh-meta">
            {needsYou ? null : <span className="gh-stage">{stageText(ticket.stage)}</span>}
            <span>
              <bdi>{asked}</bdi>
            </span>
            <span className="gh-links">
              <GitHubLink url={ticket.url} label={t('webGithub.linkThreadLabel', { thread })}>
                {t('webGithub.linkThread')}
              </GitHubLink>
              <GitHubLink url={ticket.replyUrl} label={t('webGithub.linkReplyLabel', { thread })}>
                {t('webGithub.linkReply')}
              </GitHubLink>
              {/* Every run has a session of its own; before the first there is none. */}
              {ticket.sessionKey ? (
                <Link
                  to={sessionKeyToPath(ticket.sessionKey)}
                  aria-label={t('webGithub.linkSessionLabel', { thread })}
                  className="gh-link target"
                >
                  {t('webGithub.linkSession')}
                </Link>
              ) : null}
            </span>
          </div>
        </div>
        <When at={ticket.endedAt ?? ticket.updatedAt} now={now} className="gh-age" />
        <ChevronDown aria-hidden className="gh-chevron" />
      </div>
      {open ? <Detail ticket={ticket} id={id} context={context} /> : null}
    </li>
  )
}

/** `7`, or `25+` while older ones are not loaded. */
export function Count({ rows, more }: { rows: number; more: boolean }) {
  if (!more) return <span className="gh-count">{formatNumber(rows)}</span>
  return (
    <span className="gh-count">
      <span aria-hidden>{t('webGithub.countMore', { count: rows })}</span>
      <span className="sr-only">{t('webGithub.countMoreLabel', { count: rows })}</span>
    </span>
  )
}

interface GroupQuery {
  loadingOlder: boolean
  showOlder: () => Promise<void>
}

/** The tickets of one group, under its name. */
export function TicketGroup({
  title,
  tickets,
  older,
  empty,
  context,
}: {
  title: string
  tickets: readonly WorkTicket[]
  /** The lists that have older tickets to show. */
  older: readonly GroupQuery[]
  /** Said in place of the list; without it an empty group is left out. */
  empty?: string
  context: RowContext
}) {
  const id = useId()
  if (!tickets.length && !older.length && !empty) return null
  return (
    <section aria-labelledby={id} className="gh-group">
      <h3 id={id} className="gh-label">
        {title} <Count rows={tickets.length} more={older.length > 0} />
      </h3>
      {tickets.length ? (
        <ul role="list" className="gh-list">
          {tickets.map((ticket) => (
            <TicketRow key={ticket.ticketId} ticket={ticket} context={context} />
          ))}
        </ul>
      ) : (
        <p className="gh-note">{empty}</p>
      )}
      {older.length ? (
        <Older
          label={t('webGithub.olderIn', { group: title })}
          loading={older.some((query) => query.loadingOlder)}
          onClick={() => older.forEach((query) => void query.showOlder())}
        />
      ) : null}
    </section>
  )
}
