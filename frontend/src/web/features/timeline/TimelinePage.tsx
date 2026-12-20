import { useInfiniteQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Bell, CornerDownRight, History } from 'lucide-react'
import { useEffect, useId, useMemo, type ReactNode } from 'react'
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
  methodMissing,
  readPage,
  relativeTime,
  sessionShortName,
  stateLabel,
  timelineErrorText,
  timelineParams,
  timelineQueryKey,
  toolOutcome,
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
// Live: one session's view subscribes to that session's stream and reads
// the loaded pages again when a turn, tool call, error, compaction or child
// changes it; the runtime-wide view on `activity.changed`, `approval.*`,
// `tasks.changed` and `sessions.changed`. Reading the pages again follows
// the cursors of the fresh pages, so no event is shown twice or skipped.

/** A burst of frames (tool calls in a row) is read once per this long. */
const LIVE_SETTLE_MS = 750

/**
 * Read *queryKey* again without cancelling a read in flight; a change that
 * lands during one is read again once it settles. A burst is read once.
 */
function rereader(queryClient: QueryClient, queryKey: readonly unknown[]): () => void {
  let queued = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const run = (): void => {
    if (queryClient.isFetching({ queryKey }) === 0) {
      void queryClient.invalidateQueries({ queryKey }, { cancelRefetch: false })
      return
    }
    if (queued) return
    queued = true
    void queryClient.invalidateQueries({ queryKey }, { cancelRefetch: false }).finally(() => {
      queued = false
      run()
    })
  }
  return () => {
    if (timer) return
    timer = setTimeout(() => {
      timer = undefined
      run()
    }, LIVE_SETTLE_MS)
  }
}

/** Subscribe to one session's stream while mounted; *onChange* on frames that change it. */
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
      className="relative flex gap-3 py-2.5 pl-1"
    >
      <span
        aria-hidden
        className="absolute top-0 bottom-0 left-[0.6875rem] w-px bg-border group-last/day:bottom-auto"
      />
      <StatusGlyph
        state={glyphState(event)}
        label={state}
        title={state}
        className="relative z-[1] mt-1 shrink-0 rounded-full bg-surface-1"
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
          ) : (
            <span className="sr-only">{state}</span>
          )}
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
          {event.kind === 'tool' && !event.title ? (
            <span title={t('webTimeline.toolUnnamedHint')}>{t('webTimeline.toolUnnamedHint')}</span>
          ) : null}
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
  const sessionKey = search.get('session') || null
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
    // A coded answer (refused, unknown method) does not change by asking again.
    retry: (count, error) => !(error as { code?: unknown } | null)?.code && count < 2,
  })

  // Live: read the loaded pages again (each from the fresh one before it).
  const keyText = JSON.stringify(queryKey)
  const refresh = useMemo(
    () => rereader(queryClient, JSON.parse(keyText) as unknown[]),
    [queryClient, keyText],
  )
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
    content = (
      <div className="flex flex-col gap-5">
        <div role="feed" aria-label={t('webTimeline.listLabel')} aria-busy={query.isFetching}>
          {groups.map((group) => (
            <DaySection
              key={group.key}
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
          aria-label={t('webTimeline.sessionFilterLabel', { session: sessionKey })}
          role="region"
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
    <section aria-labelledby={id} className="mb-4">
      <h2
        id={id}
        className="sticky top-0 z-[2] -mx-1 mb-1 bg-surface-0/85 px-1 py-1.5 text-label font-medium text-text-muted backdrop-blur"
      >
        {heading}
      </h2>
      <ol
        role="list"
        aria-labelledby={id}
        className="group/day rounded-card border border-border bg-surface-1 px-3 shadow-card sm:px-4"
      >
        {events.map((event) => (
          <EventRow key={event.id} event={event} now={now} runtime={runtime} />
        ))}
      </ol>
    </section>
  )
}
