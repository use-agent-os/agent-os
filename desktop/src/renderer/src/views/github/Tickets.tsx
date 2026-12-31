import { ChevronDown } from 'lucide-react'
import { useId, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { formatNumber, t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { Shown } from '@/lib/github/marks'
import { isHeld } from '@/lib/github/hold'
import {
  changesWait,
  heldWhy,
  listNote,
  nextStep,
  rowNote,
  stageOf,
  threadOf,
} from '@/lib/github/tickets'
import { useEvents } from '@/lib/github/use-work'
import { stageGlyph } from '@/lib/github/words'
import type { WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { Wait } from '~/views/workspace/parts'
import { DecisionList } from './Decisions'
import { Locked } from './owner'
import { GitHubLink, Older, ReadError, Setting, Untrusted, When } from './parts'

// Tickets as rows that open in place: the row's title is the button, the links
// beside it stay links. An open row shows what was decided on each comment.

/** Comments of one ticket per page. */
const COMMENTS = 20

export interface RowContext {
  now: number
  /** The repository that is read: its threads are named by number alone. */
  repo: string | null
  /** Whether changes are held, and why. */
  status: WorkStatusResult | undefined
  open: string | null
  /** This release of the gateway writes no changes of the code: nothing leads to one. */
  noChanges: boolean
  /** The gateway would refuse a stop from this app. */
  unproved: boolean
  /** What is shown is from the last connection. */
  stale: boolean
  /** There is a connection again, and what is shown is being checked against it. */
  checking: boolean
  onToggle: (ticketId: string) => void
  onStop: (ticket: WorkTicket) => void
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

/** To the change of a ticket, with the filter and the opened ticket for the way back. */
function ReviewLink({ ticket, thread }: { ticket: WorkTicket; thread: string }) {
  const [search] = useSearchParams()
  const to = new URLSearchParams(search)
  to.set('ticket', ticket.ticketId)
  to.set('review', ticket.ticketId)
  return (
    <Link
      to={{ search: `?${to}` }}
      aria-label={tShared('webGithub.reviewLabel', { thread })}
      className="ghv-link ghv-link--strong"
    >
      {tShared('webGithub.review')}
    </Link>
  )
}

/** **Stop ticket**, or why there is none. */
function Stop({ ticket, context }: { ticket: WorkTicket; context: RowContext }) {
  const reason = useId()
  if (ticket.endedAt != null) return null
  if (context.unproved) return <Locked to="stop" />
  const { stale, checking } = context
  return (
    <div className="ghv-stop">
      <Button
        aria-label={tShared('webGithub.stopLabel', { thread: threadOf(ticket, context.repo) })}
        aria-disabled={stale || undefined}
        aria-describedby={stale ? reason : undefined}
        onClick={() => (stale ? undefined : context.onStop(ticket))}
      >
        {tShared('webGithub.stop')}
      </Button>
      {/* Below, so that the button stays where it is when this comes and goes. */}
      {stale ? (
        <p id={reason} className="ghv-note">
          {t(checking ? 'github.stop.checking' : 'github.stop.offline')}
        </p>
      ) : null}
    </div>
  )
}

function Detail({ ticket, id, context }: { ticket: WorkTicket; id: string; context: RowContext }) {
  const { now, repo } = context
  const comments = useEvents(ticket.ticketId, COMMENTS)
  const rows = comments.data?.rows
  const waits = isHeld(ticket, context.status)
  const said = rowNote(ticket, repo, waits)
  const next = nextStep(ticket, repo, changesWait(context.status), waits)
  const held = heldWhy(ticket, context.status)
  const setting = held?.setting ?? said?.setting
  return (
    <div
      id={id}
      role="region"
      aria-label={tShared('webGithub.detailLabelFor', { thread: threadOf(ticket, repo) })}
      className="ghv-detail"
    >
      {held ? <p className="ghv-detail__next">{`${held.title}. ${held.fix}`}</p> : null}
      {next ? <p className="ghv-detail__next">{next}</p> : null}
      {setting ? <Setting name={setting} /> : null}
      <h4 className="ghv-label">{tShared('webGithub.commentsTitle')}</h4>
      {comments.isError ? (
        <ReadError title={tShared('webGithub.commentsError')} query={comments} />
      ) : null}
      {rows ? (
        rows.length ? (
          <DecisionList events={rows} now={now} repo={repo} inThread />
        ) : (
          <p className="ghv-note">{tShared('webGithub.commentsEmpty')}</p>
        )
      ) : comments.isError ? null : (
        <Wait label={tShared('webGithub.commentsLoading')} />
      )}
      {comments.data?.next ? (
        <Older loading={comments.loadingOlder} onClick={() => void comments.showOlder()} />
      ) : null}
      {ticket.sessionKey ? <p className="ghv-note">{tShared('webGithub.sessionNote')}</p> : null}
      <dl className="ghv-facts-table">
        <Fact label={tShared('webGithub.factAgent')}>{ticket.agentId}</Fact>
        <Fact label={tShared('webGithub.factRuns')}>{formatNumber(ticket.attempt)}</Fact>
        <Fact label={tShared('webGithub.factOpened')}>
          <When at={ticket.createdAt} now={now} />
        </Fact>
      </dl>
      <Stop ticket={ticket} context={context} />
    </div>
  )
}

export function TicketRow({ ticket, context }: { ticket: WorkTicket; context: RowContext }) {
  const { now, repo } = context
  const id = useId()
  const open = context.open === ticket.ticketId
  const thread = threadOf(ticket, repo)
  const needsYou = ticket.stage === 'needs_you'
  const said = listNote(ticket, repo, context.status, open)
  const login = ticket.openedBy?.trim()
  return (
    <li className="ghv-ticket" data-stage={ticket.stage} data-open={open || undefined}>
      <div className="ghv-row">
        <span aria-hidden className="ghv-row__glyph">
          {/* The shared glyph has no "waiting": a still ring, so only work under way moves. */}
          {ticket.stage === 'queued' ? (
            <span className="ghv-queued" />
          ) : (
            <StatusGlyph state={stageGlyph(ticket.stage)} size={needsYou ? 16 : 13} />
          )}
        </span>
        <div className="ghv-row__text">
          <h3 className="ghv-row__title">
            <button
              type="button"
              data-ticket={ticket.ticketId}
              aria-expanded={open}
              aria-controls={open ? id : undefined}
              onClick={() => context.onToggle(ticket.ticketId)}
            >
              <span className="ghv-thread">{thread}</span>{' '}
              <Untrusted>{ticket.title.trim() || tShared('webGithub.untitled')}</Untrusted>
            </button>
          </h3>
          {said ? (
            <p className="ghv-why">
              {said.stage ? `${said.stage}. ` : null}
              <span className="ghv-why__reason">{said.why}.</span>
              {/* An open row says the next step in full. */}
              {said.todo && !open ? <strong> {said.todo}</strong> : null}
            </p>
          ) : null}
          <div className="ghv-meta">
            {needsYou || said?.stage ? null : (
              <span className="ghv-stage">{stageOf(ticket, isHeld(ticket, context.status))}</span>
            )}
            <span>
              {login ? (
                <bdi>
                  <Shown name>{tShared('webGithub.askedBy', { login })}</Shown>
                </bdi>
              ) : (
                tShared('webGithub.askedBySomeone')
              )}
            </span>
            <span className="ghv-links">
              {ticket.change && !context.noChanges ? (
                <ReviewLink ticket={ticket} thread={thread} />
              ) : null}
              <GitHubLink url={ticket.url} label={tShared('webGithub.linkThreadLabel', { thread })}>
                {tShared('webGithub.linkThread')}
              </GitHubLink>
              <GitHubLink
                url={ticket.replyUrl}
                label={tShared('webGithub.linkReplyLabel', { thread })}
              >
                {tShared('webGithub.linkReply')}
              </GitHubLink>
              {/* Every run has a session of its own; before the first there is none. */}
              {ticket.sessionKey ? (
                <Link
                  to={sessionPath(ticket.sessionKey)}
                  aria-label={tShared('webGithub.linkSessionLabel', { thread })}
                  className="ghv-link"
                >
                  {tShared('webGithub.linkSession')}
                </Link>
              ) : null}
            </span>
            <When at={ticket.endedAt ?? ticket.updatedAt} now={now} className="ghv-row__age" />
          </div>
        </div>
        <ChevronDown size={14} strokeWidth={1.75} aria-hidden className="ghv-row__chevron" />
      </div>
      {open ? <Detail ticket={ticket} id={id} context={context} /> : null}
    </li>
  )
}

/** `7`, or `25+` while older ones are not loaded. */
function Count({ rows, more }: { rows: number; more: boolean }) {
  if (!more) return <span className="ghv-count">{formatNumber(rows)}</span>
  return (
    <span className="ghv-count">
      <span aria-hidden>{tShared('webGithub.countMore', { count: rows })}</span>
      <span className="sr-only">{tShared('webGithub.countMoreLabel', { count: rows })}</span>
    </span>
  )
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
  older: readonly { loadingOlder: boolean; showOlder: () => Promise<void> }[]
  /** Said in place of the list; without it an empty group is left out. */
  empty?: string
  context: RowContext
}) {
  const id = useId()
  if (!tickets.length && !older.length && !empty) return null
  return (
    <section aria-labelledby={id} className="ghv-group">
      <h3 id={id} className="ghv-label">
        {title} <Count rows={tickets.length} more={older.length > 0} />
      </h3>
      {tickets.length ? (
        <ul role="list" className="ghv-list">
          {tickets.map((ticket) => (
            <TicketRow key={ticket.ticketId} ticket={ticket} context={context} />
          ))}
        </ul>
      ) : (
        <p className="ghv-note">{empty}</p>
      )}
      {older.length ? (
        <Older
          label={tShared('webGithub.olderIn', { group: title })}
          loading={older.some((query) => query.loadingOlder)}
          onClick={() => older.forEach((query) => void query.showOlder())}
        />
      ) : null}
    </section>
  )
}
