import './github.css'
import { Check, CloudOff, GitPullRequest } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { t as tShared, tPlural } from '@/i18n'
import '@/i18n/en/webGithub'
import { useGatewayMethods, usePageVisible } from '@/lib/gateway-methods'
import { freshest, paceOf, showFrom, type Group, type Show } from '@/lib/github/logic'
import { Shown, spelled } from '@/lib/github/marks'
import { useOwnerProof } from '@/lib/github/owner-proof'
import { threadOf } from '@/lib/github/tickets'
import { useKeepFocus } from '@/lib/github/use-keep-focus'
import {
  isUnread,
  olderOf,
  rowsOf,
  useAllTickets,
  type TicketQuery,
} from '@/lib/github/use-tickets'
import { useSlow } from '@/lib/github/use-slow'
import { useEvents, useHeldChanges, useWorkLive, useWorkStatus } from '@/lib/github/use-work'
import { heldLabel } from '@/lib/github/waiting'
import { changeHoldText } from '@/lib/github/words'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import type { HeldChanges } from '@/lib/waiting-tickets'
import { t } from '~/i18n'
import { useNow } from '~/lib/use-now'
import { useConnection } from '@/stores/connection'
import { useDeviceAccess } from '~/stores/device-access'
import { OfflineScreen, useWorkspaceOffline } from '~/views/workspace/offline'
import { Seg, Wait } from '~/views/workspace/parts'
import { Decisions, RECENT } from './Decisions'
import { WaitingToBePaired } from './owner'
import { Older, ReadError, Setting } from './parts'
import { Review } from './Review'
import { Setup } from './Setup'
import { Source } from './Source'
import {
  Connecting,
  Lost,
  NotOffered,
  SourceTrouble,
  Title,
  unreadableState,
  Whole,
} from './states'
import { StopDialog } from './StopDialog'
import { TicketGroup, TicketRow, type RowContext } from './Tickets'
import { useGitHubGateway, useGitHubOffered } from './use-github-sync'
import { HadKeyboard, useNoteKeyboard } from './use-hand-over'

// GitHub work: does something need me, is GitHub being read, what happened and
// why. Reads `work.status`, `work.tickets` (a list per stage, so "nothing needs
// you" is the gateway's answer and not a guess from the newest rows) and
// `work.events`; the only thing it changes is `work.stop`. With `?review=<ticket>` the
// change of that ticket takes its place (`Review.tsx`).
//
// Everything from GitHub is text: shown as it is, never as markup, with a mark
// for what does not show, and linked only when it leads to https://github.com/.

/** Times on the page are relative: how often they move. */
const TICK_MS = 5_000

/** `#/github`, in whatever state it is. */
export function GitHubView() {
  const { had, handlers } = useNoteKeyboard()
  return (
    <HadKeyboard value={had}>
      <div className="contents" {...handlers}>
        <State />
      </div>
    </HadKeyboard>
  )
}

/** Whether there is a gateway to ask, and which one; the page itself is `Work`. */
function State() {
  const [search, setSearch] = useSearchParams()
  const { epoch, awaited, checking } = useGitHubGateway()
  const review = search.get('review')
  /** The change that was read last, of which gateway: the page goes on at its ticket. */
  const [left, setLeft] = useState<{ epoch: number; review: string } | null>(null)
  if (review && (left?.review !== review || left.epoch !== epoch)) setLeft({ epoch, review })
  const seen = useRef(epoch)
  useEffect(() => {
    if (seen.current === epoch) return
    seen.current = epoch
    // The address names a ticket of the last gateway.
    setSearch({}, { replace: true })
  }, [epoch, setSearch])

  const offline = useWorkspaceOffline()
  const up = useConnection((s) => s.state === 'connected')
  const enroll = useDeviceAccess((s) => s.enroll)
  const methods = useGatewayMethods()
  const offered = useGitHubOffered()

  if (offline && offline !== 'disconnected') {
    return (
      <Whole>
        <OfflineScreen reason={offline} />
      </Whole>
    )
  }
  if (enroll && !offline) {
    return (
      <Whole>
        <WaitingToBePaired />
      </Whole>
    )
  }
  // So it is while the app waits for another gateway's hello: a dialog about a ticket
  // of the last one goes with the page.
  if (!offered) {
    // The client keeps the last list of methods while it has no connection.
    const known = methods && !awaited && up
    return <Whole>{offline ? <Lost /> : known ? <NotOffered /> : <Connecting />}</Whole>
  }
  // Another gateway is another page: a dialog about a ticket of the last one goes too.
  const at = { connected: !offline, checking }
  if (review) return <Review key={`${epoch}:${review}`} ticketId={review} {...at} />
  return (
    <Work
      key={epoch}
      {...at}
      from={left?.epoch === epoch ? left.review : null}
      onBack={() => setLeft(null)}
    />
  )
}

/** What holds changes until the owner does something about it: said once, whatever waits. */
function Held({ held }: { held: HeldChanges }) {
  const why = changeHoldText(held.reason)
  return (
    <div data-hold={held.reason} className="ghv-held">
      <p className="ghv-held__kicker">{heldLabel(held)}</p>
      <h3 className="ghv-trouble__title">{why.title}</h3>
      <p>{why.fix}</p>
      {why.setting ? <Setting name={why.setting} /> : null}
      {why.detail ? (
        <code className="ghv-held__word">
          <Shown name>{why.detail}</Shown>
        </code>
      ) : null}
    </div>
  )
}

/** What needs you: the page's one raised surface, or one line saying nothing does. */
function NeedsYou({
  query,
  rows,
  hold,
  reading,
  context,
}: {
  query: TicketQuery
  /** Its tickets; none before the first answer. */
  rows: readonly WorkTicket[] | undefined
  /** What waits for a hold that only the owner can end; null while there is no such hold. */
  hold: ReturnType<typeof useHeldChanges>
  /** GitHub is being read: what was asked by now is on the page. */
  reading: boolean
  context: RowContext
}) {
  const connected = !context.stale
  const held = hold?.data
  const items = !!rows?.length || !!held
  // Of both reads it takes the answer to say that nothing needs the owner.
  const failed = [query, hold].find((read) => read?.isError)
  const title = (
    <h2 id="ghv-needs" className={items ? 'ghv-heading' : 'sr-only'}>
      {tShared('webGithub.needsTitle')}
    </h2>
  )
  if (!items && (!rows || failed || hold?.isPending)) {
    return (
      <section aria-labelledby="ghv-needs" data-area="needs" data-state="unknown">
        {title}
        {failed ? (
          <ReadError title={tShared('webGithub.needsError')} query={failed} />
        ) : (
          <Wait label={tShared('webGithub.needsLoading')} />
        )}
      </section>
    )
  }
  if (!items) {
    const Icon = connected ? Check : CloudOff
    return (
      <section
        aria-labelledby="ghv-needs"
        data-area="needs"
        data-state={connected ? 'clear' : 'stale'}
        data-reading={reading || undefined}
        className="ghv-clear"
      >
        {title}
        <Icon size={16} strokeWidth={2} aria-hidden />
        {connected ? (
          <p>
            <strong>
              {reading ? tShared('webGithub.needsClear') : tShared('webGithub.needsNoTicket')}
            </strong>{' '}
            <span className="ghv-muted">
              {reading
                ? tShared('webGithub.needsClearHint')
                : tShared('webGithub.needsNotReadHint')}
            </span>
          </p>
        ) : (
          <p>{tShared('webGithub.needsStaleClear')}</p>
        )}
      </section>
    )
  }
  return (
    <section aria-labelledby="ghv-needs" data-area="needs" data-state="items" className="ghv-needs">
      <header className="ghv-needs__head">
        {title}
        {connected ? null : <p className="ghv-note">{tShared('webGithub.needsStale')}</p>}
      </header>
      {failed ? <ReadError title={tShared('webGithub.needsError')} query={failed} /> : null}
      {held ? <Held held={held} /> : null}
      {rows?.length ? (
        <ul role="list" className="ghv-list">
          {rows.map((ticket) => (
            <TicketRow key={ticket.ticketId} ticket={ticket} context={context} />
          ))}
        </ul>
      ) : null}
      {query.data?.next ? (
        <Older
          label={tShared('webGithub.olderIn', { group: tShared('webGithub.needsTitle') })}
          loading={query.loadingOlder}
          onClick={() => void query.showOlder()}
        />
      ) : null}
    </section>
  )
}

function Work({
  connected,
  checking,
  from,
  onBack,
}: {
  connected: boolean
  checking: boolean
  /** The ticket whose change was on the page before this. */
  from: string | null
  /** The page has gone on there. */
  onBack: () => void
}) {
  // What is on the page may be another gateway's while that is being checked.
  const stale = !connected || checking
  const late = useSlow(connected && checking)
  const visible = usePageVisible()
  const [search, setSearch] = useSearchParams()
  const show = showFrom(search.get('show'))
  const open = search.get('ticket')
  const proof = useOwnerProof()

  useWorkLive(visible)
  const status = useWorkStatus()
  const hold = useHeldChanges(status.data)
  const [stopping, setStopping] = useState<WorkTicket | null>(null)
  // The dialog says what a stop does to the ticket as it is now, so it needs the
  // list the ticket is in, whatever the filter shows.
  const tickets = useAllTickets(show, stopping !== null)
  const events = useEvents(null, RECENT)
  const now = useNow(visible ? TICK_MS : 0)

  const settled = !Object.values(tickets).some((query) => query.isFetching)
  const { root, onFocus, onBlur, goOnAt } = useKeepFocus({
    settled,
    row: '.ghv-ticket',
    lists: '#ghv-tickets',
  })
  // After the dialog: the button it was opened from is gone with the ticket's stage.
  const closed = useRef<string | null>(null)
  useEffect(() => {
    if (stopping || !closed.current) return
    goOnAt(closed.current)
    closed.current = null
  }, [stopping, goOnAt])
  const [origin] = useState(from)
  useEffect(() => {
    if (!origin || from !== origin) return
    onBack()
    goOnAt(origin)
    document.activeElement?.closest('.ghv-ticket')?.scrollIntoView?.({ block: 'nearest' })
  }, [origin, from, onBack, goOnAt])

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

  const unreadable = unreadableState(status, proof.busy, connected)
  if (unreadable) return unreadable

  const repo = status.data?.repo ?? null
  const context: RowContext = {
    now,
    status: status.data,
    repo,
    open,
    noChanges: status.data?.change.reason === 'not_available',
    unproved: proof.unproved,
    stale,
    checking: connected && checking,
    onToggle: (ticketId) => setParam('ticket', open === ticketId ? null : ticketId),
    onStop: setStopping,
  }

  const groups: Record<Group, readonly TicketQuery[]> = {
    working: [tickets.running, tickets.replying, tickets.queued],
    answered: [tickets.answered],
    stopped: [tickets.stopped],
  }
  const names: Record<Group, { title: string; none: string }> = {
    working: { title: tShared('webGithub.groupWorking'), none: tShared('webGithub.noneWorking') },
    answered: {
      title: tShared('webGithub.groupAnswered'),
      none: tShared('webGithub.noneAnswered'),
    },
    stopped: { title: tShared('webGithub.groupStopped'), none: tShared('webGithub.noneStopped') },
  }
  const shown = (['working', 'answered', 'stopped'] as const).filter(
    (group) => show === 'all' || show === group,
  )
  const latest = freshest(rowsOf(Object.values(tickets)))
  const shownRows = (queries: readonly TicketQuery[]) =>
    rowsOf(queries).filter((row) => latest.get(row.ticketId) === row)
  const needs = shownRows([tickets.needs])
  const count = needs.length + (hold?.data ? 1 : 0)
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

  const off = status.data?.state === 'off'
  // Turned off again after it was in use: what happened stays readable.
  const history = !off || latest.size > 0 || (events.data?.rows.length ?? 0) > 0
  const pace = status.data ? paceOf(status.data, !stale && !status.isError, now) : 'unknown'
  const current = stopping ? freshest([...latest.values(), stopping]).get(stopping.ticketId)! : null
  const login = status.data?.accountLogin

  let list
  if (loading) {
    list = <Wait label={tShared('webGithub.ticketsLoading')} />
  } else if (noOthers && show === 'all' && (needs.length || needsUnread)) {
    list = <p className="ghv-empty">{tShared('webGithub.ticketsNoOthers')}</p>
  } else if (noOthers && show === 'all') {
    list = (
      <div className="ghv-empty">
        <p className="ghv-empty__title">{tShared('webGithub.ticketsEmpty')}</p>
        <p>
          {login
            ? tShared('webGithub.ticketsEmptyMention', { login: spelled(login) })
            : tShared('webGithub.ticketsEmptyBody')}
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
    <div ref={root} onFocus={onFocus} onBlur={onBlur} className="ghv" data-selectable>
      <header className="ghv-head">
        <span className="ghv-head__glyph" aria-hidden>
          <GitPullRequest size={20} strokeWidth={1.75} />
        </span>
        <div className="ghv-head__text">
          <Title handOver={!origin}>{tShared('webGithub.title')}</Title>
          <p>{tShared('webGithub.subtitle')}</p>
        </div>
        <div className="ghv-head__state" role="status">
          {count ? (
            <span className="mac-chip" data-tone="warn">
              {tickets.needs.data?.next
                ? tShared('webGithub.needCountMore', { count })
                : tPlural('webGithub.needCount', count)}
            </span>
          ) : null}
          {connected ? null : <span className="mac-chip">{t('github.notConnected')}</span>}
        </div>
      </header>

      {status.data ? (
        <Source status={status.data} pace={pace} now={now} />
      ) : status.isError ? null : (
        <Wait label={t('github.loading')} />
      )}
      <SourceTrouble
        status={status}
        checking={checking}
        late={late}
        rest={t('github.check.late.rest')}
      />
      {off ? <Setup /> : null}

      {history && (status.data || status.isError) ? (
        <div className="ghv-columns">
          <div className="ghv-main">
            {off && !needs.length ? null : (
              <NeedsYou
                query={tickets.needs}
                rows={tickets.needs.data && needs}
                hold={hold}
                reading={status.data?.state === 'ready' && pace === 'reading'}
                context={context}
              />
            )}
            <section aria-labelledby="ghv-tickets" data-area="tickets" className="ghv-tickets">
              <header className="ghv-tickets__head">
                <h2 id="ghv-tickets" tabIndex={-1} className="ghv-heading">
                  {tShared('webGithub.ticketsTitle')}
                </h2>
                {noOthers && show === 'all' ? null : (
                  <Seg<Show>
                    label={tShared('webGithub.showLabel')}
                    value={show}
                    onChange={(next) => setParam('show', next === 'all' ? null : next)}
                    options={[
                      { value: 'all', label: tShared('webGithub.showAll') },
                      { value: 'working', label: names.working.title },
                      { value: 'answered', label: names.answered.title },
                      { value: 'stopped', label: names.stopped.title },
                    ]}
                  />
                )}
              </header>
              {failed ? (
                <ReadError title={tShared('webGithub.ticketsError')} query={failed} />
              ) : null}
              {missing ? <p className="ghv-note">{tShared('webGithub.ticketNotShown')}</p> : null}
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
      ) : null}

      {current ? (
        <StopDialog
          ticket={current}
          thread={threadOf(current, repo)}
          checking={checking}
          onClose={() => {
            closed.current = current.ticketId
            setStopping(null)
          }}
        />
      ) : null}
    </div>
  )
}
