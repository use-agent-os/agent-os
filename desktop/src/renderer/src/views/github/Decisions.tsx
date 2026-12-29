import { useId } from 'react'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { eventThread, githubUrl } from '@/lib/github/logic'
import { Shown, ShownLines, spelled } from '@/lib/github/marks'
import type { useEvents } from '@/lib/github/use-work'
import { decisionText, reasonText } from '@/lib/github/words'
import type { WorkEvent } from '@/lib/protocol/work.generated'
import { Wait } from '~/views/workspace/parts'
import { GitHubLink, Older, ReadError, Untrusted, When } from './parts'

// What was decided on each comment, and why. "Would accept" is drawn apart from
// the rest and says "not run": nothing happened for such a comment.

/** Comments of the page's list per page. */
export const RECENT = 12

/** An allowed person mentioned the agent: most comments, so the page's list says no more. */
const ordinary = (event: WorkEvent) =>
  event.decision === 'accepted' && event.reason === 'direct_mention'

/** A comment in the page's list: its breaks and spaces as single spaces. */
const oneLine = (text: string) => text.replace(/[ \t\r\n]+/g, ' ')
/** In its ticket: as it was written, without a run of empty lines. */
const inLines = (text: string) => text.replace(/\r\n?/g, '\n').replace(/\n{3,}/g, '\n\n')

function Decision({
  event,
  now,
  repo,
  inThread,
}: {
  event: WorkEvent
  now: number
  repo: string | null
  inThread: boolean
}) {
  const login =
    event.reason === 'owner_note'
      ? tShared('webGithub.you')
      : event.actorLogin?.trim() || tShared('webGithub.unnamedAccount')
  const thread = inThread ? '' : ` ${eventThread(event.repoThread, repo)}`
  const name = (
    <span>
      <Untrusted>{login}</Untrusted>
      {thread}
    </span>
  )
  const text = event.excerpt.trim()
  return (
    <li className="ghv-decision">
      <div className="ghv-decision__head">
        <span className="ghv-decision__who">
          {githubUrl(event.url) ? (
            <GitHubLink
              url={event.url}
              label={tShared('webGithub.linkCommentLabel', { who: `${spelled(login)}${thread}` })}
            >
              {name}
            </GitHubLink>
          ) : (
            name
          )}
        </span>
        <When at={event.createdAt} now={now} />
      </div>
      <p className="ghv-decision__reason">
        <strong data-decision={event.decision}>{decisionText(event.decision)}</strong>
        {event.decision === 'would_accept' ? (
          <span className="ghv-not-run">{tShared('webGithub.notRun')}</span>
        ) : (
          '.'
        )}
        {inThread || !ordinary(event) ? ` ${reasonText(event.reason)}` : null}
      </p>
      <p className="ghv-excerpt" dir="auto">
        {!text ? (
          tShared('webGithub.noText')
        ) : inThread ? (
          <ShownLines>{inLines(text)}</ShownLines>
        ) : (
          <Shown>{oneLine(text)}</Shown>
        )}
      </p>
    </li>
  )
}

export function DecisionList({
  events,
  now,
  repo,
  inThread = false,
}: {
  events: readonly WorkEvent[]
  now: number
  repo: string | null
  /** One ticket's comments: the thread is said already. */
  inThread?: boolean
}) {
  return (
    <ol role="list" className="ghv-decisions" data-in-thread={inThread || undefined}>
      {events.map((event) => (
        <Decision key={event.eventId} event={event} now={now} repo={repo} inThread={inThread} />
      ))}
    </ol>
  )
}

export function Decisions({
  query,
  now,
  repo,
  observe,
}: {
  query: ReturnType<typeof useEvents>
  now: number
  repo: string | null
  /** Comments without a mention are listed too. */
  observe: boolean
}) {
  const id = useId()
  const rows = query.data?.rows
  return (
    <section aria-labelledby={id} className="ghv-rail" data-area="decisions">
      <h2 id={id} className="ghv-heading">
        {tShared('webGithub.decisionsTitle')}
      </h2>
      <p className="ghv-note">
        {observe ? tShared('webGithub.decisionsHint') : tShared('webGithub.decisionsHintOff')}
      </p>
      {query.isError ? (
        <ReadError title={tShared('webGithub.decisionsError')} query={query} />
      ) : null}
      {rows ? (
        rows.length ? (
          <DecisionList events={rows} now={now} repo={repo} />
        ) : (
          <p className="ghv-empty">{tShared('webGithub.decisionsEmpty')}</p>
        )
      ) : query.isError ? null : (
        <Wait label={tShared('webGithub.decisionsLoading')} />
      )}
      {query.data?.next ? (
        <Older
          label={tShared('webGithub.olderIn', { group: tShared('webGithub.decisionsTitle') })}
          loading={query.loadingOlder}
          onClick={() => void query.showOlder()}
        />
      ) : null}
    </section>
  )
}
