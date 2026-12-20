import { keepPreviousData, useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Bell, CornerDownRight, History } from 'lucide-react'
import { useCallback, useEffect, useId, useMemo, useRef, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webTimeline'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { retainSessionsSubscription } from '@/lib/session-panel/use-session-children'
import { useNow } from '@/lib/useNow'
import { cn } from '@/lib/utils'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { PageHeader } from '@/web/components/ui/page-header'
import {
  EmptyState,
  ErrorState,
  LoadingRegion,
  Skeleton,
  StaleBadge,
} from '@/web/components/ui/states'
import { PAGE_CLASS } from '@/web/features/home/overview-ui'
import { onSessionsChanged, useDocumentVisible } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import {
  RUNTIME_EVENTS,
  changesSessionTimeline,
  clockTime,
  detail,
  flattenPages,
  glyphState,
  groupByDay,
  headline,
  kindLabel,
  kindsFor,
  kindsFromSearch,
  readLiveHead,
  spliceLive,
  methodMissing,
  readPage,
  relativeTime,
  sessionShortName,
  stateLabel,
  timelineErrorText,
  timelineParams,
  timelineQueryKey,
  timelineSessionKey,
  toolOutcome,
  unnamedReasonText,
  unnamedReasons,
  type TimelineData,
  type TimelineEvent,
  type TimelineKind,
  type TimelinePage,
} from './logic'

// Activity timeline: what happened, the latest first (`activity.timeline`).
// Without `?session=` it lists every session's turns, child runs, errors and
// pending approvals; with it, one session's turns, tool calls (name and
// outcome only), children, compactions, errors and approvals. "Load older"
// follows the gateway's opaque cursor.
//
// Live: one session's view subscribes to that session's stream and reads the
// first page again when a turn, tool call, error, compaction or child changes
// it; the runtime-wide view on `activity.changed`, `approval.*`,
// `tasks.changed` and `sessions.changed`. Both read it again when the tab is
// shown again; after a reconnect the shell's cache sync reads every loaded
// page again (`use-gateway-cache-sync`). A change reads the first page, and
// the pages after it only while it does not yet reach the loaded pages'
// newest event (`readLiveHead`, at most as many reads as pages are loaded);
// `spliceLive` then puts the fresh pages in front of the loaded ones.

/** A burst of frames (tool calls in a row) is read once per this long. */
export const LIVE_SETTLE_MS = 750

interface LiveReader {
  schedule: () => void
  cancel: () => void
}

/**
 * Runs *read* once per burst of changes; a change that lands while a read is
 * in flight is read again once it settles.
 */
function liveReader(read: () => Promise<void>): LiveReader {
  let timer: ReturnType<typeof setTimeout> | undefined
  let running = false
  let again = false
  let cancelled = false
  const run = async (): Promise<void> => {
    if (cancelled) return
    if (running) {
      again = true
      return
    }
    running = true
    try {
      await read()
    } catch {
      /* the next change, or a reconnect, reads again */
    } finally {
      running = false
    }
    if (again) {
      again = false
      void run()
    }
  }
  return {
    schedule() {
      if (timer || cancelled) return
      timer = setTimeout(() => {
        timer = undefined
        void run()
      }, LIVE_SETTLE_MS)
    },
    cancel() {
      cancelled = true
      clearTimeout(timer)
    },
  }
}

/** Subscribe to one session's stream while *enabled*; *onChange* on frames that change it. */
function useSessionStream(
  rpc: WsRpcClient,
  sessionKey: string | null,
  enabled: boolean,
  onChange: () => void,
): void {
  useEffect(() => {
    if (!sessionKey || !enabled) return
    const key = sessionKey
    const subscribe = async () => {
      try {
        await rpc.waitForConnection()
        await rpc.call('sessions.messages.subscribe', { key })
      } catch {
        /* the next hello subscribes again */
      }
    }
    const offFrame = rpc.on('*', (...args: unknown[]) => {
      const [name, payload] = args as [string, Record<string, unknown> | undefined]
      if (typeof name !== 'string' || !changesSessionTimeline(name)) return
      const frameKey = payload?.session_key ?? payload?.key ?? payload?.sessionKey
      if (frameKey !== key) return
      onChange()
    })
    // A reconnect drops the subscription; the shell's cache sync reads again.
    const offHello = rpc.on('_hello', () => void subscribe())
    void subscribe()
    return () => {
      offFrame()
      offHello()
      void rpc.call('sessions.messages.unsubscribe', { key }).catch(() => {})
    }
  }, [rpc, sessionKey, enabled, onChange])
}

function KindFilter({
  kinds,
  all,
  onChange,
}: {
  kinds: readonly TimelineKind[]
  all: readonly TimelineKind[]
  onChange: (kinds: TimelineKind[]) => void
}) {
  const label = useId()
  return (
    <div className="flex flex-col gap-2">
      <span id={label} className="sr-only">
        {t('webTimeline.kindsLabel')}
      </span>
      <div role="group" aria-labelledby={label} className="flex flex-wrap gap-1.5">
        {all.map((kind) => {
          const on = kinds.includes(kind)
          return (
            <Button
              key={kind}
              size="sm"
              variant={on ? 'secondary' : 'ghost'}
              aria-pressed={on}
              data-kind={kind}
              className={cn(!on && 'text-text-muted')}
              onClick={() => {
                const next = on ? kinds.filter((k) => k !== kind) : [...kinds, kind]
                // Turning the last kind off shows them all again.
                onChange(next.length ? all.filter((k) => next.includes(k)) : [...all])
              }}
            >
              {kindLabel(kind)}
            </Button>
          )
        })}
      </div>
    </div>
  )
}

function EventRow({
  event,
  now,
  runtime,
}: {
  event: TimelineEvent
  now: number
  runtime: boolean
}) {
  const titleId = useId()
  const title = headline(event)
  const state = stateLabel(event.state)
  const outcome = toolOutcome(event)
  const details = detail(event)
  const { ref } = event
  const failed = event.state === 'failed'
  let action: ReactNode = null
  if (event.kind === 'approval') {
    action = (
      <Link
        to="/inbox"
        className="target inline-flex items-center gap-1 text-accent underline-offset-2 hover:underline"
      >
        <Bell className="size-3.5" aria-hidden />
        {t('webTimeline.openInbox')}
      </Link>
    )
  } else if (ref.childSessionKey) {
    action = (
      <Link
        to={`/timeline?session=${encodeURIComponent(ref.childSessionKey)}`}
        className="target inline-flex min-w-0 items-center gap-1 text-accent underline-offset-2 hover:underline"
        title={t('webTimeline.openChild')}
      >
        <CornerDownRight className="size-3.5 shrink-0" aria-hidden />
        <span className="truncate">{sessionShortName(ref.childSessionKey)}</span>
      </Link>
    )
  }
  return (
    <li
      aria-labelledby={titleId}
      data-event-id={event.id}
      data-kind={event.kind}
      data-state={event.state}
      className="flex gap-3 py-2.5 pl-1"
    >
      {/* A tool row says how it went in words; the glyph names any other row's state. */}
      <StatusGlyph
        state={glyphState(event)}
        label={outcome ? undefined : state}
        title={state}
        className="mt-1 shrink-0"
      />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span id={titleId} className={cn('font-medium', failed && 'text-danger')}>
            {event.kind === 'tool' && event.title ? (
              <>
                {t('webTimeline.toolCalled')}{' '}
                <code className="font-mono text-[0.8125rem]">{event.title}</code>
              </>
            ) : (
              title
            )}
          </span>
          {outcome ? (
            <span className={cn('text-small', failed ? 'text-danger' : 'text-text-muted')}>
              {outcome}
            </span>
          ) : null}
          <Badge tone="neutral" className="ml-auto">
            {kindLabel(event.kind)}
          </Badge>
        </div>
        <p className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-small text-text-muted">
          <time
            dateTime={new Date(event.ts).toISOString()}
            title={new Date(event.ts).toLocaleString()}
            className="tabular-nums"
          >
            {clockTime(event.ts)} · {relativeTime(event.ts, now)}
          </time>
          {details.map((part) => (
            <span key={part} className="tabular-nums">
              {part}
            </span>
          ))}
          {runtime && event.sessionKey ? (
            <Link
              to={`/timeline?session=${encodeURIComponent(event.sessionKey)}`}
              className="target inline-flex min-w-0 items-center gap-1 text-accent underline-offset-2 hover:underline"
              title={t('webTimeline.timelineOf')}
            >
              <History className="size-3.5 shrink-0" aria-hidden />
              <span className="truncate">
                {t('webTimeline.inSession', { session: sessionShortName(event.sessionKey) })}
              </span>
            </Link>
          ) : null}
          {action}
        </p>
      </div>
    </li>
  )
}

function TimelineSkeleton() {
  return (
    <LoadingRegion label={t('webTimeline.loading')} className="flex flex-col gap-3">
      {[0, 1, 2, 3, 4].map((i) => (
        <Skeleton key={i} className="h-12" />
      ))}
    </LoadingRegion>
  )
}

export function TimelinePage() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connection = useDisplayedConnection()
  const visibleTab = useDocumentVisible()
  const methods = useGatewayMethods()
  const [search, setSearch] = useSearchParams()
  const rawSession = search.get('session')
  // The gateway's frames carry the canonical key; a hand-typed one is made so.
  const sessionKey = rawSession ? timelineSessionKey(rawSession) : null
  const all = kindsFor(sessionKey)
  const kinds = kindsFromSearch(search.get('kinds'), sessionKey)
  const supported = !methods || methods.includes('activity.timeline')
  const canSubscribe = !methods || methods.includes('sessions.subscribe')
  const queryKey = timelineQueryKey(sessionKey, kinds)

  const query = useInfiniteQuery({
    queryKey,
    queryFn: async ({ pageParam }): Promise<TimelinePage> => {
      await rpc.waitForConnection()
      const answer = await rpc.call(
        'activity.timeline',
        timelineParams(sessionKey, kinds, pageParam ?? null),
      )
      return readPage(answer)
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    enabled: supported,
    // A kind toggle keeps the events on screen until the new ones come.
    placeholderData: keepPreviousData,
    // A tab shown again reads the first page itself (below); TanStack's own
    // focus refetch would read every loaded page again on top of it.
    refetchOnWindowFocus: false,
    // A coded answer (refused, unknown method) does not change by asking again.
    retry: (count, error) => !(error as { code?: unknown } | null)?.code && count < 2,
  })

  // Live: read the first page again and put it in front of the older pages.
  const latest = useRef({ queryKey, sessionKey, kinds })
  useEffect(() => {
    latest.current = { queryKey, sessionKey, kinds }
  })
  const reader = useRef<LiveReader | null>(null)
  useEffect(() => {
    const created = liveReader(async () => {
      const { queryKey: key, sessionKey: session, kinds: shown } = latest.current
      if (!queryClient.getQueryData(key)) return // the first read is under way
      await rpc.waitForConnection()
      const fresh = readPage(
        await rpc.call('activity.timeline', timelineParams(session, shown, null)),
      )
      const head = await readLiveHead(
        queryClient.getQueryData<TimelineData>(key),
        fresh,
        async (cursor) => {
          // The view changed: stop reading on for the old one.
          if (JSON.stringify(latest.current.queryKey) !== JSON.stringify(key)) {
            throw new Error('the view changed')
          }
          return readPage(
            await rpc.call('activity.timeline', timelineParams(session, shown, cursor)),
          )
        },
      )
      // The view changed meanwhile: its own read is under way.
      if (JSON.stringify(latest.current.queryKey) !== JSON.stringify(key)) return
      queryClient.setQueryData<TimelineData>(key, (old) => spliceLive(old, head))
    })
    reader.current = created
    return () => created.cancel()
  }, [rpc, queryClient])
  const refresh = useCallback(() => reader.current?.schedule(), [])
  // Back on screen: what changed while the tab was hidden is read once.
  const hidden = useRef(false)
  useEffect(() => {
    if (!visibleTab) hidden.current = true
    else if (hidden.current) {
      hidden.current = false
      refresh()
    }
  }, [visibleTab, refresh])
  useSessionStream(rpc, sessionKey, supported && visibleTab, refresh)
  useEffect(() => {
    if (sessionKey || !supported || !visibleTab) return
    const release = canSubscribe ? retainSessionsSubscription(rpc) : null
    const offs = [
      ...RUNTIME_EVENTS.map((name) => rpc.on(name, refresh)),
      onSessionsChanged(rpc, refresh),
    ]
    return () => {
      for (const off of offs) off()
      release?.()
    }
  }, [rpc, sessionKey, supported, visibleTab, canSubscribe, refresh])

  const pages = query.data?.pages
  const events = useMemo(() => (pages ? flattenPages(pages) : undefined), [pages])
  const offset = pages?.[0]?.offset ?? 0
  // Relative times on the gateway's clock; a minute's resolution is plenty.
  const now = useNow(30_000, visibleTab) + offset
  const lastPage = pages?.[pages.length - 1]

  const setKinds = (next: TimelineKind[]) => {
    const params = new URLSearchParams(search)
    if (next.length === all.length) params.delete('kinds')
    else params.set('kinds', next.join(','))
    setSearch(params, { replace: true })
  }

  let content: ReactNode
  if (!supported || (query.isError && methodMissing(query.error))) {
    content = (
      <EmptyState
        icon={<History />}
        title={t('webTimeline.unsupportedTitle')}
        description={t('webTimeline.unsupportedBody')}
      />
    )
  } else if (query.isError && !events) {
    content = (
      <ErrorState
        title={t('webTimeline.errorTitle')}
        message={timelineErrorText(query.error)}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    )
  } else if (!events) {
    content = <TimelineSkeleton />
  } else if (events.length === 0 && !lastPage?.nextCursor) {
    const filtered = kinds.length !== all.length
    content = (
      <EmptyState
        icon={<History />}
        title={filtered ? t('webTimeline.emptyFilteredTitle') : t('webTimeline.emptyTitle')}
        description={filtered ? t('webTimeline.emptyFilteredBody') : t('webTimeline.emptyBody')}
      />
    )
  } else {
    const groups = groupByDay(events, now)
    const unnamed = unnamedReasons(events)
    content = (
      <div className="flex flex-col gap-5">
        {unnamed.length ? (
          <ul className="flex flex-col gap-0.5 text-small text-text-muted" data-unnamed-hint>
            {unnamed.map((reason) => (
              <li key={reason}>{unnamedReasonText(reason)}</li>
            ))}
          </ul>
        ) : null}
        <div aria-busy={query.isFetching} data-timeline-events>
          {groups.map((group, index) => (
            <DaySection
              key={`${index}:${group.key}`}
              heading={group.heading}
              events={group.events}
              now={now}
              runtime={!sessionKey}
            />
          ))}
        </div>
        {lastPage?.nextCursor ? (
          <div className="flex flex-col items-start gap-2">
            {lastPage.truncated && lastPage.events.length === 0 ? (
              <p className="text-small text-text-muted">{t('webTimeline.partialPage')}</p>
            ) : null}
            <Button
              variant="outline"
              size="sm"
              disabled={query.isFetchingNextPage}
              onClick={() => void query.fetchNextPage()}
            >
              {query.isFetchingNextPage
                ? t('webTimeline.loadingOlder')
                : t('webTimeline.loadOlder')}
            </Button>
          </div>
        ) : (
          <p className="text-small text-text-muted">{t('webTimeline.end')}</p>
        )}
        {query.isError ? (
          <ErrorState
            title={t('webTimeline.errorTitle')}
            message={timelineErrorText(query.error)}
            onRetry={() => void query.refetch()}
            retrying={query.isFetching}
          />
        ) : null}
      </div>
    )
  }

  const badge =
    connection !== 'connected' && events ? (
      <StaleBadge />
    ) : supported && events ? (
      <Badge tone="ok" dot live title={t('webTimeline.liveHint')}>
        {t('webTimeline.live')}
      </Badge>
    ) : null

  return (
    <div className={PAGE_CLASS}>
      <PageHeader
        title={t('webTimeline.title')}
        badge={badge}
        description={sessionKey ? t('webTimeline.sessionSubtitle') : t('webTimeline.subtitle')}
      />
      {sessionKey ? (
        <div
          className="flex flex-wrap items-center gap-2 rounded-card border border-border bg-surface-1 px-3 py-2 text-small"
          data-session-filter
        >
          <span className="text-text-muted">{t('webTimeline.sessionFilter')}</span>
          <code className="min-w-0 truncate font-mono text-[0.8125rem]">{sessionKey}</code>
          <span className="ml-auto flex flex-wrap gap-1.5">
            <Button asChild size="sm" variant="ghost">
              <Link to={sessionKeyToPath(sessionKey)}>
                <ArrowUpRight aria-hidden />
                {t('webTimeline.openChat')}
              </Link>
            </Button>
            <Button asChild size="sm" variant="outline">
              <Link to="/timeline">{t('webTimeline.allSessions')}</Link>
            </Button>
          </span>
        </div>
      ) : null}
      {supported ? <KindFilter kinds={kinds} all={all} onChange={setKinds} /> : null}
      {!sessionKey && supported ? (
        <p className="text-small text-text-muted">{t('webTimeline.runtimeNote')}</p>
      ) : null}
      {content}
    </div>
  )
}

function DaySection({
  heading,
  events,
  now,
  runtime,
}: {
  heading: string
  events: readonly TimelineEvent[]
  now: number
  runtime: boolean
}) {
  const id = useId()
  return (
    <div className="mb-4">
      <h2
        id={id}
        className="sticky top-0 z-[2] -mx-1 mb-1 bg-surface-0/85 px-1 py-1.5 text-label font-medium text-text-muted backdrop-blur"
      >
        {heading}
      </h2>
      <ol
        role="list"
        aria-labelledby={id}
        className="rounded-card border border-border bg-surface-1 px-3 shadow-card sm:px-4"
      >
        {events.map((event) => (
          <EventRow key={event.id} event={event} now={now} runtime={runtime} />
        ))}
      </ol>
    </div>
  )
}
