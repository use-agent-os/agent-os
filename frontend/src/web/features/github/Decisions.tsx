import { useId } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { eventThread, githubUrl, plain } from '@/lib/github/logic'
import type { useEvents } from '@/lib/github/use-work'
import { decisionText, reasonText } from '@/lib/github/words'
import type { WorkEvent } from '@/lib/protocol/work.generated'
import { LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { GitHubLink, Older, ReadError, When } from './parts'

// What was decided on each comment, and why. "Would accept" is drawn apart from
// the rest and says "not run": nothing happened for such a comment.

/** Comments of the page's list per page. */
export const RECENT = 12

function Decided({ event }: { event: WorkEvent }) {
  return (
    <span className="gh-decided" data-decision={event.decision}>
      {decisionText(event.decision)}
      {event.decision === 'would_accept' ? (
        <span className="gh-not-run">{t('webGithub.notRun')}</span>
      ) : null}
    </span>
  )
}

/** An allowed person mentioned the agent: most comments, so the page's list says no more. */
const ordinary = (event: WorkEvent) =>
  event.decision === 'accepted' && event.reason === 'direct_mention'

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
    <ol role="list" className="gh-decisions" data-in-thread={inThread || undefined}>
      {events.map((event) => {
        // The owner's own words come from this console, not from an account on GitHub.
        const login =
          event.reason === 'owner_note'
            ? t('webGithub.you')
            : plain(event.actorLogin) || t('webGithub.unnamedAccount')
        const text = plain(event.excerpt)
        const who = inThread ? login : `${login} ${eventThread(event.repoThread, repo)}`
        const name = (
          <span>
            <bdi>{login}</bdi>
            {inThread ? null : ` ${eventThread(event.repoThread, repo)}`}
          </span>
        )
        return (
          <li key={event.eventId} className="gh-decision">
            <div className="gh-decision-head">
              <span className="gh-decision-who">
                {githubUrl(event.url) ? (
                  <GitHubLink url={event.url} label={t('webGithub.linkCommentLabel', { who })}>
                    {name}
                  </GitHubLink>
                ) : (
                  name
                )}
              </span>
              <When at={event.createdAt} now={now} className="gh-age" />
            </div>
            <p className="gh-reason">
              <Decided event={event} />{' '}
              {inThread || !ordinary(event) ? reasonText(event.reason) : null}
            </p>
            <p className="gh-excerpt">
              <bdi>{text || t('webGithub.noText')}</bdi>
            </p>
          </li>
        )
      })}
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
  /** Comments without a mention are listed too. */
  observe: boolean
  now: number
  repo: string | null
}) {
  const id = useId()
  const rows = query.data?.rows
  return (
    <section aria-labelledby={id} className="gh-rail" data-area="decisions">
      <h2 id={id} className="gh-heading">
        {t('webGithub.decisionsTitle')}
      </h2>
      <p className="gh-note">
        {observe ? t('webGithub.decisionsHint') : t('webGithub.decisionsHintOff')}
      </p>
      {query.isError ? <ReadError title={t('webGithub.decisionsError')} query={query} /> : null}
      {rows ? (
        rows.length ? (
          <DecisionList events={rows} now={now} repo={repo} />
        ) : (
          <p className="gh-empty">{t('webGithub.decisionsEmpty')}</p>
        )
      ) : query.isError ? null : (
        <LoadingRegion label={t('webGithub.decisionsLoading')} className="flex flex-col gap-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-16" />
          ))}
        </LoadingRegion>
      )}
      {query.data?.next ? (
        <Older
          label={t('webGithub.olderIn', { group: t('webGithub.decisionsTitle') })}
          loading={query.loadingOlder}
          onClick={() => void query.showOlder()}
        />
      ) : null}
    </section>
  )
}
