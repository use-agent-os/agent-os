import { Check, CloudOff, GitPullRequest } from 'lucide-react'
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { useGatewayMethods } from '@/lib/gateway-methods'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { useNow } from '@/lib/useNow'
import { useWantUnlock } from '@/lib/useWantUnlock'
import { unlockState, useOperatorStanding } from '@/lib/operator-standing'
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
import { useDocumentVisible } from '@/web/shell/session-data'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import '@/web/styles/page-github.css'
import { Decisions, RECENT } from './Decisions'
import {
  errorCode,
  freshest,
  paceOf,
  plain,
  readErrorText,
  showFrom,
  type Group,
  type Show,
} from './logic'
import { Older, ReadError } from './parts'
import { Setup } from './Setup'
import { Source } from './Source'
import { StopDialog } from './StopDialog'
import { threadOf, TicketGroup, TicketRow, type RowContext } from './Tickets'
import { useEvents, useTickets, useWorkLive, useWorkStatus } from './use-work'

// GitHub work: does something need me, is GitHub being read, what happened and
// why. Reads `work.status`, `work.tickets` (a list per stage, so "nothing needs
// you" is the gateway's answer and not a guess from the newest rows) and
// `work.events`; the only thing it changes is `work.stop`.
//
// Everything from GitHub is text: shown as one plain line, never as markup, and
// linked only when it leads to https://github.com/.

/** Tickets per page. What needs you is read a whole gateway page at a time. */
const NEEDS_SIZE = 100
const WORKING_SIZE = 50
const ANSWERED_SIZE = 20
const STOPPED_SIZE = 10
/** Times on the page are relative: how often they move. */
const TICK_MS = 5_000

type TicketQuery = ReturnType<typeof useTickets>

const rowsOf = (queries: readonly TicketQuery[]) =>
  queries.flatMap((query) => query.data?.rows ?? [])
const olderOf = (queries: readonly TicketQuery[]) => queries.filter((query) => query.data?.next)

/** *all*: read every list, also those the filter leaves out. */
function useAllTickets(show: Show, all: boolean) {
  const shown = (group: Group) => all || show === 'all' || show === group
  return {
    needs: useTickets('needs_you', NEEDS_SIZE),
    running: useTickets('running', WORKING_SIZE, shown('working')),
    replying: useTickets('replying', WORKING_SIZE, shown('working')),
    queued: useTickets('queued', WORKING_SIZE, shown('working')),
    answered: useTickets('answered', ANSWERED_SIZE, shown('answered')),
    stopped: useTickets('stopped', STOPPED_SIZE, shown('stopped')),
  }
}

/** What needs you: the page's one raised surface, or one line saying nothing does. */
function NeedsYou({
  query,
  rows,
  connected,
  reading,
  context,
}: {
  query: TicketQuery
  /** Its tickets; none before the first answer. */
  rows: readonly WorkTicket[] | undefined
  connected: boolean
  /** GitHub is being read: what was asked by now is on the page. */
  reading: boolean
  context: RowContext
}) {
  const title = (
    <h2 id="gh-needs" className={rows?.length ? 'gh-needs-title' : 'sr-only'}>
      {t('webGithub.needsTitle')}
    </h2>
  )
  if (!rows || (query.isError && !rows.length)) {
    return (
      <section aria-labelledby="gh-needs" data-area="needs" data-state="unknown">
        {title}
        {query.isError ? (
          <ReadError title={t('webGithub.needsError')} query={query} />
        ) : (
          <LoadingRegion label={t('webGithub.needsLoading')}>
            <Skeleton className="h-9 max-w-xs" />
          </LoadingRegion>
        )}
      </section>
    )
  }
  if (!rows.length) {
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
        {query.isError ? <ReadError title={t('webGithub.needsError')} query={query} /> : null}
        <ul role="list" className="gh-list">
          {rows.map((ticket) => (
            <TicketRow key={ticket.ticketId} ticket={ticket} context={context} />
          ))}
        </ul>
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

/**
 * Keeps the keyboard's place while rows move: a ticket that changes its stage
 * leaves one list and enters another, and the focused element goes with it. One
 * that left every list shown leaves the keyboard at the heading of the lists.
 */
function useKeepFocus(settled: boolean) {
  const root = useRef<HTMLDivElement>(null)
  const last = useRef<string | null>(null)
  /** To the ticket's row; when it is in no list shown, *orLists*, to their heading. */
  const focusTicket = useCallback((ticketId: string, orLists: boolean) => {
    const buttons = root.current?.querySelectorAll<HTMLElement>('button[data-ticket]') ?? []
    const row = [...buttons].find((el) => el.dataset.ticket === ticketId)
    const target = row ?? (orLists ? root.current?.querySelector<HTMLElement>('#gh-tickets') : null)
    target?.focus({ preventScroll: true })
  }, [])
  useLayoutEffect(() => {
    if (last.current && document.activeElement === document.body) focusTicket(last.current, settled)
  })
  const onFocus = useCallback((event: React.FocusEvent) => {
    const row = event.target.closest('.gh-ticket')
    last.current = row?.querySelector<HTMLElement>('button[data-ticket]')?.dataset.ticket ?? null
  }, [])
  const onBlur = useCallback((event: React.FocusEvent) => {
    const left = event.target
    window.setTimeout(() => {
      const now = document.activeElement
      // On nothing, with what was left still there: the user moved away, the row
      // did not. On something outside the page: it is not ours to take back.
      const away = now === document.body ? left.isConnected : !root.current?.contains(now)
      if (away) last.current = null
    }, 0)
  }, [])
  return { root, onFocus, onBlur, focusTicket }
}

/** Bring up the shell's unlock bar and move to it. */
function useUnlockBar() {
  const proved = unlockState(useOperatorStanding()) === 'proved'
  const [wanted, setWanted] = useState(false)
  if (wanted && proved) setWanted(false)
  useWantUnlock(wanted)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearInterval(timer.current), [])
  const ask = useCallback(() => {
    setWanted(true)
    window.clearInterval(timer.current)
    let tries = 0
    // The bar loads when it is first asked for.
    timer.current = window.setInterval(() => {
      const bar = document.getElementById('sp-unlock-bar')
      if (!bar && ++tries < 60) return
      window.clearInterval(timer.current)
      bar?.scrollIntoView({ block: 'center' })
      bar?.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true })
    }, 50)
  }, [])
  return ask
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
  const [stopping, setStopping] = useState<WorkTicket | null>(null)
  // The dialog says what a stop does to the ticket as it is now, so it needs the
  // list the ticket is in, whatever the filter shows.
  const tickets = useAllTickets(show, stopping !== null)
  const events = useEvents(null, RECENT)
  const now = useNow(TICK_MS, visible)
  const filterId = useId()

  const settled = !Object.values(tickets).some((query) => query.isFetching)
  const { root, onFocus, onBlur, focusTicket } = useKeepFocus(settled)
  const askUnlock = useUnlockBar()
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
  const loading = listed.some((query) => !query.data && !query.isError)
  const failed = listed.find((query) => query.isError)
  const noOthers = listed.every((query) => query.data && !query.data.rows.length)
  // Opened by a link, or left out by the filter since. Said once every list answered.
  const missing =
    !!open &&
    ![tickets.needs, ...listed].some((query) => !query.data && !query.isError) &&
    ![...needs, ...shownRows(listed)].some((ticket) => ticket.ticketId === open)

  const code = errorCode(status.error)
  const header = (
    <PageHeader
      title={t('webGithub.title')}
      description={t('webGithub.subtitle')}
      badge={
        <>
          {needs.length ? (
            <Badge tone="warn" dot>
              {tickets.needs.data?.next
                ? t('webGithub.needCountMore', { count: needs.length })
                : tPlural('webGithub.needCount', needs.length)}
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
  } else if (noOthers && show === 'all' && needs.length) {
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
            askUnlock()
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
