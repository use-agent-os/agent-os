import { ChevronDown } from 'lucide-react'
import { useId, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { formatNumber, t } from '@/i18n'
import '@/i18n/en/webGithub'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { Button } from '@/web/components/ui/button'
import { LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { DecisionList } from './Decisions'
import { plain, threadName } from './logic'
import { GitHubLink, Older, ReadError, Setting, When } from './parts'
import { useEvents } from './use-work'
import {
  errorText,
  publishes,
  replyTrouble,
  stageGlyph,
  stageText,
  ticketWhy,
  type TicketNote,
} from './words'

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

interface RowNote extends Partial<TicketNote> {
  why: string
  /** What the ticket does now, said before what went wrong. */
  stage: string | null
}

/** What the ticket does now. Where a change is published, no answer is saved yet. */
const stageOf = (ticket: WorkTicket) =>
  publishes(ticket) ? t('webGithub.stagePublishing') : stageText(ticket.stage)

/** Why the ticket is where it is, when there is more to say than its stage. */
function note(ticket: WorkTicket, repo: string | null): RowNote | null {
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
    return publishes(ticket)
      ? {
          ...said,
          stage: t('webGithub.stagePublishWaits'),
          next: t('webGithub.nextRepositoryPublish'),
        }
      : {
          ...said,
          stage: t('webGithub.stageReplyWaits'),
          next: t('webGithub.nextRepositoryReply'),
        }
  }
  // Its repository is read again, and the ticket had no turn since.
  if (!stageReason || (waits && stageReason === 'repository_changed')) return null
  if (stage === 'replying') {
    const why = t('webGithub.lastTry', { why: replyTrouble(stageReason) ?? '' })
    if (!publishes(ticket))
      return { stage: stageOf(ticket), why, next: t('webGithub.nextReplying') }
    const { fix, setting } = errorText(stageReason)
    const next = `${fix} ${t('webGithub.nextPublishing')}`
    return { stage: stageOf(ticket), why, next, setting: setting ?? undefined }
  }
  return { stage: stageText(stage), ...ticketWhy(stageReason) }
}

/** To the change of a ticket, keeping the filter and the opened ticket for the way back. */
function ReviewLink({
  ticket,
  thread,
  className,
}: {
  ticket: WorkTicket
  thread: string
  className?: string
}) {
  const [search] = useSearchParams()
  const to = new URLSearchParams(search)
  to.set('ticket', ticket.ticketId)
  to.set('review', ticket.ticketId)
  return (
    <Link
      to={{ search: `?${to}` }}
      aria-label={t('webGithub.reviewLabel', { thread })}
      className={className}
    >
      {t('webGithub.review')}
    </Link>
  )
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
  const said = note(ticket, repo)
  const next = said?.next ?? (publishes(ticket) ? t('webGithub.nextPublishing') : null)
  return (
    <div
      id={id}
      role="region"
      aria-label={t('webGithub.detailLabelFor', { thread })}
      className="gh-detail"
    >
      {next ? <p className="gh-next">{next}</p> : null}
      {said?.setting ? <Setting name={said.setting} /> : null}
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
  const said = note(ticket, repo)
  const login = plain(ticket.openedBy)
  const asked = login ? t('webGithub.askedBy', { login }) : t('webGithub.askedBySomeone')
  return (
    <li className="gh-ticket" data-stage={ticket.stage} data-open={open || undefined}>
      <div className="gh-ticket-row">
        <span aria-hidden className="gh-glyph">
          {/* The shared glyph has no "waiting": a still ring, so only work under way moves. */}
          {ticket.stage === 'queued' ? (
            <span className="gh-queued" />
          ) : (
            <StatusGlyph state={stageGlyph(ticket.stage)} size={needsYou ? 18 : 14} />
          )}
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
          {said ? (
            <p className="gh-why">
              {said.stage ? `${said.stage}. ` : null}
              {said.why}.{/* An open row says the next step in full. */}
              {said.todo && !open ? <strong> {said.todo}</strong> : null}
            </p>
          ) : null}
          {ticket.change?.state === 'ready' ? (
            <div className="gh-links mt-1.5">
              <Button asChild size="sm" variant="outline">
                <ReviewLink ticket={ticket} thread={thread} />
              </Button>
            </div>
          ) : null}
          <div className="gh-meta">
            {needsYou || said?.stage ? null : <span className="gh-stage">{stageOf(ticket)}</span>}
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
              {ticket.change && ticket.change.state !== 'ready' ? (
                <ReviewLink ticket={ticket} thread={thread} className="gh-link target" />
              ) : null}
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
            {/* Beside the title where there is room (page-github.css). */}
            <When
              at={ticket.endedAt ?? ticket.updatedAt}
              now={now}
              className="gh-age gh-ticket-age"
            />
          </div>
        </div>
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
