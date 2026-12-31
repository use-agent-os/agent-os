import { Check, CloudOff, GitPullRequest } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { useGatewayMethods } from '@/lib/gateway-methods'
import {
  errorCode,
  freshest,
  paceOf,
  plain,
  readErrorText,
  showFrom,
  type Group,
  type Show,
} from '@/lib/github/logic'
import { threadOf } from '@/lib/github/tickets'
import { useKeepFocus } from '@/lib/github/use-keep-focus'
import {
  isUnread,
  olderOf,
  rowsOf,
  useAllTickets,
  type TicketQuery,
} from '@/lib/github/use-tickets'
import { useEvents, useHeldChanges, useWorkLive, useWorkStatus } from '@/lib/github/use-work'
import { heldLabel } from '@/lib/github/waiting'
import { changeHoldText } from '@/lib/github/words'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { useNow } from '@/lib/useNow'
import type { HeldChanges } from '@/lib/waiting-tickets'
import { Badge } from '@/web/components/ui/badge'
import { Card } from '@/web/components/ui/card'
import { PageHeader } from '@/web/components/ui/page-header'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import {
  EmptyState,
  ErrorState,
  LoadingRegion,
  Skeleton,
  StaleBadge,
} from '@/web/components/ui/states'
import { PAGE_CLASS } from '@/web/features/home/overview-ui'
import { openUnlock } from '@/web/features/setup/unlock'
import { useDocumentVisible } from '@/web/shell/session-data'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import '@/web/styles/page-github.css'
import { Decisions, RECENT } from './Decisions'
import { Older, ReadError, Setting } from './parts'
import { Setup } from './Setup'
import { Source } from './Source'
import { StopDialog } from './StopDialog'
import { TicketGroup, TicketRow, type RowContext } from './Tickets'

// GitHub work: does something need me, is GitHub being read, what happened and
// why. Reads `work.status`, `work.tickets` (a list per stage, so "nothing needs
// you" is the gateway's answer and not a guess from the newest rows) and
// `work.events`; the only thing it changes is `work.stop`.
//
// Everything from GitHub is text: shown as one plain line, never as markup, and
// linked only when it leads to https://github.com/.

/** Times on the page are relative: how often they move. */
const TICK_MS = 5_000

/** What holds changes until the owner does something about it: said once, whatever waits. */
function Held({ held }: { held: HeldChanges }) {
  const why = changeHoldText(held.reason)
  return (
    <div data-hold={held.reason} className="gh-held">
      <p className="gh-notice-kicker">{heldLabel(held)}</p>
      <h3 className="gh-notice-title">{why.title}</h3>
      <p>{why.fix}</p>
      {why.setting ? <Setting name={why.setting} /> : null}
      {why.detail ? <code className="gh-command">{plain(why.detail)}</code> : null}
    </div>
  )
}

/** What needs you: the page's one raised surface, or one line saying nothing does. */
function NeedsYou({
  query,
  rows,
  hold,
  connected,
  reading,
  context,
}: {
  query: TicketQuery
  /** Its tickets; none before the first answer. */
  rows: readonly WorkTicket[] | undefined
  /** What waits for a hold that only the owner can end; null while there is no such hold. */
  hold: ReturnType<typeof useHeldChanges>
  connected: boolean
  /** GitHub is being read: what was asked by now is on the page. */
  reading: boolean
  context: RowContext
}) {
  const held = hold?.data
  const items = !!rows?.length || !!held
  // Of both reads it takes the answer to say that nothing needs the owner.
  const failed = [query, hold].find((read) => read?.isError)
  const title = (
    <h2 id="gh-needs" className={items ? 'gh-needs-title' : 'sr-only'}>
      {t('webGithub.needsTitle')}
    </h2>
  )
  if (!items && (!rows || failed || hold?.isPending)) {
    return (
      <section aria-labelledby="gh-needs" data-area="needs" data-state="unknown">
        {title}
        {failed ? (
          <ReadError title={t('webGithub.needsError')} query={failed} />
        ) : (
          <LoadingRegion label={t('webGithub.needsLoading')}>
            <Skeleton className="h-9 max-w-xs" />
          </LoadingRegion>
        )}
      </section>
    )
  }
  if (!items) {
    return (
      <section
        aria-labelledby="gh-needs"
        data-area="needs"
        data-state={connected ? 'clear' : 'stale'}
        data-ov-tone={!connected ? 'warn' : reading ? 'ok' : 'neutral'}
        className="gh-line"
      >
        {title}
        <span aria-hidden className="gh-mark">
          {connected ? <Check /> : <CloudOff />}
        </span>
        <p>
          {!connected ? (
            t('webGithub.needsStaleClear')
          ) : (
            <>
              <span className="font-semibold">
                {reading ? t('webGithub.needsClear') : t('webGithub.needsNoTicket')}
              </span>{' '}
              <span className="gh-line-hint">
                {reading ? t('webGithub.needsClearHint') : t('webGithub.needsNotReadHint')}
              </span>
            </>
          )}
        </p>
      </section>
    )
  }
  return (
    <Card asChild padding="none">
      <section
        aria-labelledby="gh-needs"
        data-area="needs"
        data-state="items"
        data-ov-tone="warn"
        className="gh-needs"
      >
        <header className="gh-needs-head">
          {title}
          {connected ? null : <p className="gh-note">{t('webGithub.needsStale')}</p>}
        </header>
        {failed ? <ReadError title={t('webGithub.needsError')} query={failed} /> : null}
        {held ? <Held held={held} /> : null}
        {rows?.length ? (
          <ul role="list" className="gh-list">
            {rows.map((ticket) => (
              <TicketRow key={ticket.ticketId} ticket={ticket} context={context} />
            ))}
          </ul>
        ) : null}
        {query.data?.next ? (
          <Older
            label={t('webGithub.olderIn', { group: t('webGithub.needsTitle') })}
            loading={query.loadingOlder}
            onClick={() => void query.showOlder()}
          />
        ) : null}
      </section>
    </Card>
  )
}

export function GitHubPage() {
  const visible = useDocumentVisible()
  const connected = useDisplayedConnection() === 'connected'
  const methods = useGatewayMethods()
  const [search, setSearch] = useSearchParams()
  const show = showFrom(search.get('show'))
  const open = search.get('ticket')

  useWorkLive(visible)
  const status = useWorkStatus()
  const hold = useHeldChanges(status.data)
  const [stopping, setStopping] = useState<WorkTicket | null>(null)
  // The dialog says what a stop does to the ticket as it is now, so it needs the
  // list the ticket is in, whatever the filter shows.
  const tickets = useAllTickets(show, stopping !== null)
  const events = useEvents(null, RECENT)
  const now = useNow(TICK_MS, visible)
  const filterId = useId()

  const settled = !Object.values(tickets).some((query) => query.isFetching)
  const { root, onFocus, onBlur, focusTicket } = useKeepFocus({
    settled,
    row: '.gh-ticket',
    lists: '#gh-tickets',
  })
  // Back from reading its change: the keyboard goes on at the ticket.
  const returned = useRef(useLocation().state?.from === 'review')
  useEffect(() => {
    if (!returned.current || !settled || !open) return
    returned.current = false
    if (document.activeElement !== document.body) return
    focusTicket(open, true)
    document.activeElement.scrollIntoView({ block: 'center' })
  }, [settled, open, focusTicket])
  const unlocking = useRef(false)

  const setParam = (name: string, value: string | null) =>
    setSearch(
      (before) => {
        const next = new URLSearchParams(before)
        if (value) next.set(name, value)
        else next.delete(name)
        return next
      },
      { replace: true, preventScrollReset: true },
    )

  const repo = status.data?.repo ?? null
  const context: RowContext = {
    now,
    status: status.data,
    repo,
    open,
    onToggle: (ticketId) => setParam('ticket', open === ticketId ? null : ticketId),
    onStop: (ticket) => {
      unlocking.current = false
      setStopping(ticket)
    },
  }

  const working = [tickets.running, tickets.replying, tickets.queued]
  const groups: Record<Group, readonly TicketQuery[]> = {
    working,
    answered: [tickets.answered],
    stopped: [tickets.stopped],
  }
  const shown = (['working', 'answered', 'stopped'] as const).filter(
    (group) => show === 'all' || show === group,
  )
  const names: Record<Group, { title: string; none: string }> = {
    working: { title: t('webGithub.groupWorking'), none: t('webGithub.noneWorking') },
    answered: { title: t('webGithub.groupAnswered'), none: t('webGithub.noneAnswered') },
    stopped: { title: t('webGithub.groupStopped'), none: t('webGithub.noneStopped') },
  }
  const latest = freshest(rowsOf(Object.values(tickets)))
  const shownRows = (queries: readonly TicketQuery[]) =>
    rowsOf(queries).filter((row) => latest.get(row.ticketId) === row)
  const needs = shownRows([tickets.needs])
  const listed = shown.flatMap((group) => groups[group])
  const failed = listed.find((query) => query.isError)
  const noOthers = listed.every((query) => query.data && !query.data.rows.length)
  // "No tickets yet" speaks for those that need you too.
  const loading = listed.some(isUnread) || (noOthers && show === 'all' && isUnread(tickets.needs))
  // Could not be read: a ticket may be there that nothing here knows of.
  const needsUnread = tickets.needs.isError
  // Opened by a link, or left out by the filter since. Said once every list answered.
  const missing =
    !!open &&
    [tickets.needs, ...listed].every((query) => query.data && !query.isError) &&
    ![...needs, ...shownRows(listed)].some((ticket) => ticket.ticketId === open)

  const count = needs.length + (hold?.data ? 1 : 0)
  const code = errorCode(status.error)
  const header = (
    <PageHeader
      title={t('webGithub.title')}
      description={t('webGithub.subtitle')}
      badge={
        <>
          {count ? (
            <Badge tone="warn" dot>
              {tickets.needs.data?.next
                ? t('webGithub.needCountMore', { count })
                : tPlural('webGithub.needCount', count)}
            </Badge>
          ) : null}
          {!connected && status.data ? <StaleBadge /> : null}
        </>
      }
    />
  )

  if ((methods && !methods.includes('work.status')) || code === 'METHOD_NOT_FOUND') {
    return (
      <div className={PAGE_CLASS}>
        {header}
        <EmptyState
          icon={<GitPullRequest />}
          title={t('webGithub.unsupportedTitle')}
          description={t('webGithub.unsupportedBody')}
        />
      </div>
    )
  }
  // Refused or not running at all: every other read would say the same.
  if (code && !status.data) {
    return (
      <div className={PAGE_CLASS}>
        {header}
        <ErrorState
          title={t('webGithub.sourceError')}
          message={readErrorText(status.error)}
          onRetry={() => void status.refetch()}
          retrying={status.isFetching}
        />
      </div>
    )
  }

  const off = status.data?.state === 'off'
  // Turned off again after it was in use: what happened stays readable.
  const history = !off || latest.size > 0 || (events.data?.rows.length ?? 0) > 0
  const pace = status.data ? paceOf(status.data, connected && !status.isError, now) : 'unknown'
  const current = stopping ? freshest([...latest.values(), stopping]).get(stopping.ticketId)! : null
  const login = status.data?.accountLogin

  let list
  if (loading) {
    list = (
      <LoadingRegion label={t('webGithub.ticketsLoading')} className="flex flex-col gap-3">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-12" />
        ))}
      </LoadingRegion>
    )
  } else if (noOthers && show === 'all' && (needs.length || needsUnread)) {
    list = <p className="gh-empty">{t('webGithub.ticketsNoOthers')}</p>
  } else if (noOthers && show === 'all') {
    list = (
      <div className="gh-empty">
        <p className="font-medium text-text">{t('webGithub.ticketsEmpty')}</p>
        <p>
          {login
            ? t('webGithub.ticketsEmptyMention', { login: plain(login) })
            : t('webGithub.ticketsEmptyBody')}
        </p>
      </div>
    )
  } else {
    list = shown.map((group) => (
      <TicketGroup
        key={group}
        title={names[group].title}
        tickets={shownRows(groups[group])}
        older={olderOf(groups[group])}
        empty={show === 'all' ? undefined : names[group].none}
        context={context}
      />
    ))
  }

  return (
    <div ref={root} onFocus={onFocus} onBlur={onBlur} className={PAGE_CLASS}>
      {header}
      {status.data ? (
        <Source status={status.data} pace={pace} now={now} />
      ) : status.isError ? (
        <ReadError title={t('webGithub.sourceError')} query={status} />
      ) : (
        <Skeleton className="h-5 max-w-md" />
      )}
      {status.isError && status.data ? (
        <ReadError title={t('webGithub.sourceError')} query={status} />
      ) : null}
      {off ? <Setup /> : null}
      {history && (status.data || status.isError) ? (
        <div className="gh-page">
          <div className="gh-grid">
            <div className="gh-main">
              {off && !needs.length ? null : (
                <NeedsYou
                  query={tickets.needs}
                  rows={tickets.needs.data && needs}
                  hold={hold}
                  connected={connected}
                  reading={status.data?.state === 'ready' && pace === 'reading'}
                  context={context}
                />
              )}
              <section aria-labelledby="gh-tickets" data-area="tickets" className="gh-tickets">
                <header className="gh-tickets-head">
                  <h2 id="gh-tickets" tabIndex={-1} className="gh-heading">
                    {t('webGithub.ticketsTitle')}
                  </h2>
                  {noOthers && show === 'all' ? null : (
                    <>
                      <span id={filterId} className="sr-only">
                        {t('webGithub.showLabel')}
                      </span>
                      <SegmentedControl<Show>
                        size="sm"
                        aria-labelledby={filterId}
                        value={show}
                        onChange={(next) => setParam('show', next === 'all' ? null : next)}
                        options={[
                          { value: 'all', label: t('webGithub.showAll') },
                          { value: 'working', label: names.working.title },
                          { value: 'answered', label: names.answered.title },
                          { value: 'stopped', label: names.stopped.title },
                        ]}
                      />
                    </>
                  )}
                </header>
                {failed ? <ReadError title={t('webGithub.ticketsError')} query={failed} /> : null}
                {missing ? <p className="gh-note">{t('webGithub.ticketNotShown')}</p> : null}
                {list}
              </section>
            </div>
            <Decisions
              query={events}
              now={now}
              repo={repo}
              observe={status.data?.acceptMode !== 'off'}
            />
          </div>
        </div>
      ) : null}
      {current ? (
        <StopDialog
          ticket={current}
          thread={threadOf(current, repo)}
          onClose={() => setStopping(null)}
          onUnlock={() => {
            unlocking.current = true
            setStopping(null)
            openUnlock({ back: () => focusTicket(current.ticketId, true) })
          }}
          onCloseAutoFocus={(event) => {
            // The Stop button is gone with the ticket's stage: back to its row.
            event.preventDefault()
            if (!unlocking.current) focusTicket(current.ticketId, true)
          }}
        />
      ) : null}
    </div>
  )
}
