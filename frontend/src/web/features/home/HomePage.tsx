import { useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  CalendarClock,
  ChevronRight,
  Coins,
  MessageSquare,
  Plus,
  RadioTower,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldQuestion,
  ShieldX,
} from 'lucide-react'
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { Link } from 'react-router'
import { useRpc } from '@/app/providers'
import { formatNumber, t, tPlural } from '@/i18n'
import '@/i18n/en/webPagesOverview'
import { useActivityInbox } from '@/lib/activity-inbox'
import { attentionCount } from '@/lib/attention-inbox'
import { refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import { gate, requireConnection } from '@/lib/disabled-reason'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { pendingProposals, useSetupProposals } from '@/lib/setup-proposals-store'
import { useAttentionInbox } from '@/lib/useAttentionInbox'
import { cn } from '@/lib/utils'
import { useConnection } from '@/stores/connection'
import {
  isUpcomingRun,
  jobSchedule,
  nextRunAbs,
  nextRunText,
  type RawJob,
} from '@/views/cron/logic'
import { findingGroupKind, type Finding } from '@/views/health/logic'
import {
  formatEventPayload,
  formatEventTs,
  formatUptime,
  readinessStatusLabel,
} from '@/views/overview/logic'
import {
  activeSinceCount,
  formatCost,
  startOfLocalDay,
  usageMetrics,
  type UsageRow,
} from '@/views/usage/logic'
import { Badge, StatusDot } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { PageHeader } from '@/web/components/ui/page-header'
import { ErrorState, LoadingRegion, Skeleton, StaleBadge } from '@/web/components/ui/states'
import { useCountUp } from '@/web/components/ui/use-count-up'
import { sessionsTotal } from '@/web/features/sessions/sessions-total'
import {
  dailyCoverage,
  dailyParams,
  fetchDailyUsage,
  missedDays,
  type DailyUsage,
} from '@/web/features/usage/daily'
import { useDocumentVisible, useSessionsList } from '@/web/shell/session-data'
import {
  sessionChannel,
  sessionIsRunning,
  sessionParent,
  sessionUpdatedMs,
  type SessionRow,
} from '@/web/shell/session-list'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { usePhone } from '@/web/shell/use-media-query'
import { Countdown, Ring, UsageBars, usageColumns } from './home-widgets'
import {
  NEEDS_ROWS,
  NEEDS_ROWS_PHONE,
  inboxRead,
  needsList,
  needsState,
  openFindings,
  unloadedCount,
  type NeedsState,
} from './needs-you'
import { NeedsYou } from './NeedsYou'
import { DetailsLink, PAGE_CLASS, staggerStyle, type OverviewTone } from './overview-ui'

// Home (shell spec "Home page"): what needs the operator, then how the runtime
// is doing, then what it is busy with. Every figure is its own query, so one
// that fails shows its own error and Retry while the others keep rendering,
// and each links to the page with the detail.
//
// Layout (page-home.css): "Needs you" is the page's one raised surface and
// shrinks to a line when there is nothing in it. Health is a quiet rail beside
// it (cells under it on a phone); Activity follows as ruled blocks, with the
// live gateway events last. Source order is reading order at every width.
// Things that tick (uptime, the countdown) are their own components, so a tick
// never re-runs an entrance or a count-up.

const POLL_MS = 30_000
const EVENT_LOG_CAP = 30

interface StatusPayload {
  uptime_ms?: number | null
  version?: string
  provider?: string | null
}

interface DoctorPayload {
  status?: string
  ready?: boolean
  summary?: string
  findings?: Finding[]
}

interface RouteConfig {
  llm?: { model?: string }
  agentos_router?: { enabled?: boolean }
}

interface UsagePayload {
  sessions?: UsageRow[]
}

interface EventEntry {
  id: number
  ts: string
  name: string
  payload: string
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

/**
 * The Usage card's figures. Usage rows are per-session lifetime totals and the
 * gateway keeps no per-day ledger, so the card sums all time and counts the
 * sessions active since local midnight rather than claiming "today's" spend.
 */
export function homeUsageFigures(rows: UsageRow[], now: number = Date.now()) {
  const all = usageMetrics(rows)
  return {
    tokens: all.totalTokens,
    cost: all.cost,
    activeToday: activeSinceCount(rows, startOfLocalDay(now)),
  }
}

/**
 * Today's figures from the gateway's per-call records (`usage.daily` for the
 * local day), or null where there are none to read: a gateway that predates
 * them, keeps none, or has not recorded a call yet. `since` is set when the
 * records began after local midnight, so the figure covers only part of today;
 * `missed` when calls made today could not be recorded, so it is too low.
 */
export function homeTodayFigures(daily: DailyUsage | null | undefined) {
  if (!daily?.totals) return null
  const coverage = dailyCoverage(daily)
  if (coverage.kind === 'none') return null
  return {
    tokens: daily.totals.totalTokens,
    cost: daily.totals.costUsd,
    since: coverage.kind === 'partial' ? coverage.since : null,
    missed: missedDays(daily) > 0,
  }
}

/** "Good morning" / "Good afternoon" / "Good evening" for the local hour. */
export function homeGreeting(hour: number): string {
  if (hour >= 5 && hour < 12) return t('webPagesOverview.homeMorning')
  if (hour >= 12 && hour < 18) return t('webPagesOverview.homeAfternoon')
  return t('webPagesOverview.homeEvening')
}

/** The enabled job whose next run comes first, or null when none is scheduled. */
function nextScheduledJob(jobs: RawJob[]): RawJob | null {
  const upcoming = jobs.filter((job) => isUpcomingRun(job))
  upcoming.sort(
    (a, b) =>
      new Date(a.next_run as string | number).getTime() -
      new Date(b.next_run as string | number).getTime(),
  )
  return upcoming[0] ?? null
}

function readinessTone(status?: string): OverviewTone {
  switch (String(status || '').toLowerCase()) {
    case 'ready':
      return 'ok'
    case 'degraded':
      return 'warn'
    case 'action_required':
    case 'unavailable':
      return 'danger'
    default:
      return 'neutral'
  }
}

/** The header's one pill: what needs the operator first, else the runtime's state. */
function StatusPill({
  state,
  waiting,
  more,
  review,
  status,
  stale,
}: {
  state: NeedsState
  waiting: number
  /** More wait than are counted. */
  more: boolean
  review: number
  status: string | undefined
  /** Offline with figures from before it. */
  stale: boolean
}) {
  if (stale) return <StaleBadge />
  const pill = (tone: OverviewTone, label: string, live = false) => (
    <Badge tone={tone} live={live} dot={!live} className="anim-fade-in">
      {label}
    </Badge>
  )
  if (waiting > 0) {
    return pill(
      'warn',
      more
        ? t('webPagesOverview.inboxWaitingAtLeast', { count: waiting })
        : tPlural('webPagesOverview.inboxWaiting', waiting),
    )
  }
  if (review > 0) {
    return pill('neutral', tPlural('webPagesOverview.homeNeedsReviewCount', review))
  }
  switch (state) {
    case 'clear':
      return pill('ok', t('webPagesOverview.homeStatusReady'), true)
    case 'checking':
      return pill('neutral', t('webPagesOverview.homeStatusChecking'))
    case 'offline':
      return pill('neutral', t('webPagesOverview.homeStatusOffline'))
    case 'unread':
    case 'failed':
      return pill('neutral', t('webPagesOverview.homeStatusUnknown'))
    default:
      return pill(readinessTone(status), statusPillLabel(status))
  }
}

function statusPillLabel(status: string | undefined): string {
  switch (String(status || '').toLowerCase()) {
    case 'degraded':
      return t('webPagesOverview.homeStatusDegraded')
    case 'unavailable':
      return t('webPagesOverview.homeStatusUnavailable')
    default:
      return t('webPagesOverview.homeStatusAction')
  }
}

const TONE_TEXT: Record<OverviewTone, string> = {
  neutral: 'text-text',
  accent: 'text-accent',
  ok: 'text-ok',
  warn: 'text-warn',
  danger: 'text-danger',
  info: 'text-info',
}

const READINESS_ICON: Record<OverviewTone, ReactNode> = {
  neutral: <ShieldQuestion />,
  accent: <ShieldQuestion />,
  info: <ShieldQuestion />,
  ok: <ShieldCheck />,
  warn: <ShieldAlert />,
  danger: <ShieldX />,
}

type FigureQuery = Pick<
  UseQueryResult,
  'data' | 'isPending' | 'isError' | 'error' | 'isFetching'
> & {
  refetch: () => unknown
}

/** A block's "Details" link: muted until pointed at, so the figures lead. */
const QUIET_LINK = 'text-text-muted hover:text-accent group-hover/details:text-accent'

/**
 * One figure, named by its title, with a link to its page. While its query is
 * pending it holds a skeleton; a failure shows the error and Retry in its
 * place and keeps a value it already had.
 *
 * `block` sits under a rule with a "Details" link; `cell` is compact and the
 * whole of it follows the link (an arrow marks it).
 */
function Tile({
  area,
  index,
  title,
  icon,
  to,
  linkLabel,
  query,
  variant = 'block',
  bodyClassName,
  children,
}: {
  area: string
  index: number
  title: string
  /** A block's; cells do without. */
  icon?: ReactNode
  to: string
  linkLabel: string
  query: FigureQuery
  variant?: 'block' | 'cell'
  bodyClassName?: string
  children: ReactNode
}) {
  const cell = variant === 'cell'
  const body = query.isPending ? (
    <LoadingRegion
      label={t('webPagesOverview.homeFigureLoading', { figure: title })}
      className="flex flex-col gap-2 pt-0.5"
    >
      <Skeleton className={cell ? 'h-6 w-24' : 'h-8 w-32'} />
      <Skeleton className="h-4 w-36" />
    </LoadingRegion>
  ) : (
    <div className={cn('anim-fade-in flex min-w-0 flex-col', cell && 'mt-auto', bodyClassName)}>
      {children}
    </div>
  )
  const header = cell ? (
    <header className="flex min-w-0 items-center gap-2 text-text-muted">
      <h3 className="line-clamp-2 min-w-0 flex-1 text-label">{title}</h3>
      <Link
        to={to}
        viewTransition
        aria-label={linkLabel}
        title={linkLabel}
        className="target -mr-1 touch:-mr-3.5 inline-flex size-6 shrink-0 items-center justify-center rounded-full text-text-muted transition-colors duration-[var(--duration-fast)] group-hover:text-accent after:absolute after:inset-0 after:rounded-[inherit] after:content-[''] hover:bg-accent-tint"
      >
        <ArrowUpRight
          aria-hidden
          className="size-3.5 transition-transform duration-[var(--duration-fast)] ease-[var(--ease-out)] group-hover:translate-x-px group-hover:-translate-y-px"
        />
      </Link>
    </header>
  ) : (
    <header className="flex min-w-0 items-center gap-2 text-text-muted">
      <span aria-hidden className="flex shrink-0 [&_svg]:size-3.5">
        {icon}
      </span>
      <h3 className="min-w-0 flex-1 truncate text-label">{title}</h3>
      <DetailsLink to={to} label={linkLabel} className={QUIET_LINK}>
        {t('webPagesOverview.homeDetails')}
      </DetailsLink>
    </header>
  )
  const content = (
    <>
      {header}
      {query.isError ? (
        // Above a cell's stretched link, so Retry stays clickable.
        <ErrorState
          className="relative z-10"
          title={t('webPagesOverview.homeFigureFailed')}
          message={errorText(query.error)}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        >
          {query.data === undefined ? null : body}
        </ErrorState>
      ) : (
        body
      )}
    </>
  )
  return (
    <section
      aria-label={title}
      data-area={area}
      className={
        cell
          ? 'hm-cell hm-rise group flex flex-col gap-2'
          : 'hm-block hm-rise flex min-w-0 flex-col gap-4'
      }
      style={staggerStyle(index)}
    >
      {content}
    </section>
  )
}

/** A whole number that counts up on arrival and on change. */
function Counted({ value, render }: { value: number; render: (n: number) => string }) {
  return <>{render(useCountUp(value))}</>
}

/** Wraps to two lines (a one-line ellipsis hid most of a hint). */
function Hint({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p
      title={typeof children === 'string' ? children : undefined}
      className={cn('line-clamp-2 text-small break-words text-text-muted', className)}
    >
      {children}
    </p>
  )
}

/** A compact cell's value: one line, section-sized. */
function CellValue({ children }: { children: ReactNode }) {
  return (
    <p
      title={typeof children === 'string' ? children : undefined}
      className="hm-cell-value line-clamp-2 font-semibold break-words tabular-nums"
    >
      {children}
    </p>
  )
}

/**
 * Uptime, ticking once a second from the last status reply while connected.
 * Its own component so the tick re-renders only this text.
 */
function UptimeValue({
  ms,
  at,
  live,
}: {
  ms: number | null | undefined
  at: number
  live: boolean
}) {
  const [now, setNow] = useState(() => Date.now())
  const ticking = live && ms != null
  useEffect(() => {
    if (!ticking) return
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [ticking])
  const shown = ticking ? ms + Math.max(0, now - at) : ms
  return <CellValue>{formatUptime(shown)}</CellValue>
}

/** Most findings the lead lists before it says how many more there are. */
const FINDINGS_SHOWN = 3

/**
 * The findings that keep the runtime from ready, in the report's order, each
 * a row that leads to the fix. A lone finding also shows its detail, which
 * usually names the fix.
 */
function FindingList({ findings, offline }: { findings: Finding[]; offline: boolean }) {
  const shown = findings.slice(0, FINDINGS_SHOWN)
  const more = findings.length - shown.length
  const single = findings.length === 1
  return (
    <ul
      role="list"
      aria-label={t('webPagesOverview.homeReadinessFindings')}
      className="flex flex-col overflow-hidden rounded-control border border-border bg-surface-inset text-small shadow-inset"
    >
      {shown.map((finding, i) => (
        <li key={finding.id || i} className="border-t border-border first:border-t-0">
          <Link
            to="/settings/health"
            viewTransition
            className="hm-finding group/finding flex min-w-0 items-start gap-2.5 px-3 py-2.5"
          >
            <StatusDot
              tone={
                offline ? 'neutral' : findingGroupKind(finding) === 'action' ? 'danger' : 'warn'
              }
              className="mt-1.5 size-2 shrink-0"
            />
            <span className="min-w-0 flex-1">
              <span className="block truncate font-medium" title={finding.title || finding.id}>
                {finding.title || finding.id}
              </span>
              {single && finding.detail ? (
                <span
                  title={finding.detail}
                  className="mt-0.5 line-clamp-2 break-words text-text-muted"
                >
                  {finding.detail}
                </span>
              ) : null}
            </span>
            {finding.surface ? (
              <span className="mt-px shrink-0 rounded-full border border-border px-1.5 font-mono text-text-muted">
                {finding.surface}
              </span>
            ) : null}
            <ChevronRight
              aria-hidden
              className="mt-0.5 size-3.5 shrink-0 text-text-muted transition-transform duration-[var(--duration-fast)] ease-[var(--ease-out)] group-hover/finding:translate-x-0.5"
            />
          </Link>
        </li>
      ))}
      {more > 0 ? (
        <li className="border-t border-border px-3 py-2 text-text-muted">
          {tPlural('webPagesOverview.homeReadinessMore', more)}
        </li>
      ) : null}
    </ul>
  )
}

function Readiness({
  doctor,
  listed,
  offline,
  index,
}: {
  doctor: FigureQuery & { data?: DoctorPayload }
  /** Findings "Needs you" already has, by id: not listed a second time. */
  listed: ReadonlySet<string>
  /** The report is from before the connection dropped: shown without its colours. */
  offline: boolean
  index: number
}) {
  const data = doctor.data
  const tone = readinessTone(data?.status)
  const needsFix = tone === 'warn' || tone === 'danger'
  const findings = data?.findings ?? []
  // What makes the runtime not ready, straight from the same report: listed
  // so this says what to fix, not only that something is wrong.
  const attention = needsFix ? openFindings(findings).filter((f) => !listed.has(f.id ?? '')) : []
  const total = findings.length
  const passed = findings.filter((f) => {
    const kind = findingGroupKind(f)
    return kind === 'ready' || kind === 'optional'
  }).length
  const fraction = total > 0 ? passed / total : tone === 'ok' ? 1 : 0

  return (
    <section
      aria-label={t('webPagesOverview.homeReadiness')}
      data-area="ready"
      className="hm-rise flex min-w-0 flex-col gap-3"
      style={staggerStyle(index)}
    >
      <header className="flex min-w-0 items-center gap-2 text-text-muted">
        <h3 className="min-w-0 flex-1 truncate text-label">
          {t('webPagesOverview.homeReadiness')}
        </h3>
        <DetailsLink
          to="/settings/health"
          label={t('webPagesOverview.homeReadinessLink')}
          className={QUIET_LINK}
        >
          {t('webPagesOverview.homeDetails')}
        </DetailsLink>
      </header>
      {doctor.isError ? (
        <ErrorState
          title={t('webPagesOverview.homeFigureFailed')}
          message={errorText(doctor.error)}
          onRetry={() => void doctor.refetch()}
          retrying={doctor.isFetching}
        />
      ) : null}
      {doctor.isPending ? (
        <LoadingRegion
          label={t('webPagesOverview.homeFigureLoading', {
            figure: t('webPagesOverview.homeReadiness'),
          })}
          className="flex items-center gap-4"
        >
          <Skeleton className="size-14 rounded-full" />
          <div className="flex flex-col gap-2">
            <Skeleton className="h-7 w-32" />
            <Skeleton className="h-4 w-40" />
          </div>
        </LoadingRegion>
      ) : data === undefined ? null : (
        <div className="anim-fade-in flex min-w-0 flex-col gap-3">
          <div className="flex min-w-0 items-center gap-4">
            {/* Passing checks in green; the rest of the ring in the state's tone. */}
            <Ring
              value={fraction}
              tone={offline ? 'neutral' : total > 0 || tone === 'ok' ? 'ok' : tone}
              restTone={needsFix && !offline ? tone : undefined}
              size="sm"
            >
              <span className={`flex ${offline ? 'text-text-muted' : TONE_TEXT[tone]}`}>
                {READINESS_ICON[tone]}
              </span>
            </Ring>
            <div className="min-w-0">
              <p className="hm-ready-value">{readinessStatusLabel(data?.status)}</p>
              <Hint>
                {total > 0
                  ? t('webPagesOverview.homeChecks', {
                      passed: formatNumber(passed),
                      total: formatNumber(total),
                    })
                  : data?.summary || t('webPagesOverview.homeReadinessHint')}
              </Hint>
            </div>
          </div>
          {attention.length > 0 ? <FindingList findings={attention} offline={offline} /> : null}
          {needsFix ? (
            <Button asChild size="sm" variant="outline" className="group/fix self-start">
              <Link to="/settings/health" viewTransition>
                {t('webPagesOverview.homeReadinessFix')}
                <ArrowRight
                  aria-hidden
                  className="transition-transform duration-[var(--duration-fast)] ease-[var(--ease-out)] group-hover/fix:translate-x-0.5"
                />
              </Link>
            </Button>
          ) : null}
        </div>
      )}
    </section>
  )
}

const DAY_MS = 86_400_000
/** Channels the split names before it folds the rest into "other". */
const CHANNELS_SHOWN = 4

/**
 * The sessions at a glance, without repeating the rail's list: how many,
 * how many run now, the split by channel and when each was last active over
 * the past day. Titles stay in the rail (and the Sessions page).
 */
export function sessionsPulse(rows: readonly SessionRow[], now: number = Date.now()) {
  const top = rows.filter((row) => !sessionParent(row))
  const counts = new Map<string, number>()
  for (const row of top) {
    const channel = sessionChannel(row)
    counts.set(channel, (counts.get(channel) ?? 0) + 1)
  }
  const ranked = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  const shown = ranked.slice(0, CHANNELS_SHOWN)
  const rest = ranked.slice(CHANNELS_SHOWN).reduce((n, [, c]) => n + c, 0)
  return {
    running: top.filter(sessionIsRunning).length,
    channels:
      rest > 0 ? [...shown, [t('webPagesOverview.homeSessionsOther'), rest] as const] : shown,
    // Position on the past-24-hours strip, 0 (a day ago) to 100 (now).
    day: top
      .map((row) => sessionUpdatedMs(row))
      .filter((ms) => ms > now - DAY_MS && ms <= now)
      .map((ms) => ((ms - (now - DAY_MS)) / DAY_MS) * 100),
  }
}

function SessionsPulse({ rows, figure }: { rows: SessionRow[]; figure: ReactNode }) {
  const pulse = sessionsPulse(rows)
  const total = pulse.channels.reduce((n, [, c]) => n + c, 0)
  if (total === 0) {
    // What the card will hold: a faint split and strip, then the way to start.
    return (
      <div className="flex flex-1 flex-col gap-4">
        <p className="text-stat text-text-muted tabular-nums">{figure}</p>
        <div aria-hidden className="flex flex-col gap-3">
          <span className="hm-split" data-ghost />
          <span className="hm-day" data-ghost />
        </div>
        <div className="mt-auto flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <div className="min-w-0">
            <p className="font-medium">{t('webPagesOverview.homeSessionsEmpty')}</p>
            <p className="text-small text-text-muted">
              {t('webPagesOverview.homeSessionsEmptyHint')}
            </p>
          </div>
          <Button asChild size="sm" variant="outline" className="group/start">
            <Link to="/new" viewTransition>
              {t('webPagesOverview.homeSessionsStart')}
              <ArrowRight
                aria-hidden
                className="transition-transform duration-[var(--duration-fast)] ease-[var(--ease-out)] group-hover/start:translate-x-0.5"
              />
            </Link>
          </Button>
        </div>
      </div>
    )
  }
  return (
    <div className="hm-pulse">
      <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
        {pulse.running > 0 ? (
          <p className="inline-flex items-center gap-2.5 text-stat tabular-nums">
            <StatusDot tone="accent" live className="size-2.5" />
            <span>{tPlural('webPagesOverview.homeSessionsRunning', pulse.running)}</span>
          </p>
        ) : null}
        <p
          className={pulse.running > 0 ? 'hm-second-figure tabular-nums' : 'text-stat tabular-nums'}
        >
          {figure}{' '}
          <span className="text-ui font-normal tracking-normal text-text-muted">
            {t('webPagesOverview.homeSessionsUnit')}
          </span>
        </p>
      </div>
      <div className="flex min-w-0 flex-col justify-end gap-2">
        <span aria-hidden className="hm-split">
          {pulse.channels.map(([channel, count], i) => (
            <span key={channel} data-c={i} style={{ flexGrow: count, '--i': i } as CSSProperties} />
          ))}
        </span>
        <ul
          role="list"
          aria-label={t('webPagesOverview.homeSessionsSplit')}
          className="flex flex-wrap gap-x-3.5 gap-y-1 text-small text-text-muted"
        >
          {pulse.channels.map(([channel, count], i) => (
            <li key={channel} className="inline-flex items-center gap-1.5">
              <span aria-hidden className="hm-key" data-c={i} />
              {channel}
              <span className="text-text tabular-nums">{formatNumber(count)}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="hm-pulse-day flex min-w-0 flex-col gap-2">
        <span aria-hidden className="hm-day">
          {pulse.day.map((pct, i) => (
            <span key={i} style={{ '--x': pct, '--i': Math.min(i, 13) } as CSSProperties} />
          ))}
        </span>
        <span className="flex justify-between text-small text-text-muted">
          <span>{t('webPagesOverview.homeSessionsDay')}</span>
          <span>{t('webPagesOverview.homeSessionsDayEnd')}</span>
        </span>
      </div>
    </div>
  )
}

const EVENT_TONE: readonly [RegExp, OverviewTone][] = [
  [/error|fail/i, 'danger'],
  [/approval|exec/i, 'warn'],
  [/^(chat|agent)/i, 'accent'],
  [/^(tick|health|presence|heartbeat)/i, 'neutral'],
]

function eventTone(name: string): OverviewTone {
  return EVENT_TONE.find(([re]) => re.test(name))?.[1] ?? 'info'
}

const EVENT_TEXT: Record<OverviewTone, string> = {
  neutral: 'text-text-muted',
  accent: 'text-accent',
  ok: 'text-ok',
  warn: 'text-warn',
  danger: 'text-danger',
  info: 'text-info',
}

/** The live feed of gateway events (every frame, newest first, capped at 30). */
function EventConsole({ live, index }: { live: boolean; index: number }) {
  const rpc = useRpc()
  const [events, setEvents] = useState<EventEntry[]>([])
  const seq = useRef(0)

  useEffect(
    () =>
      rpc.on('*', (name: unknown, payload: unknown) => {
        const entry: EventEntry = {
          id: seq.current++,
          ts: formatEventTs(new Date()),
          name: String(name),
          payload: formatEventPayload(payload),
        }
        setEvents((prev) => [entry, ...prev].slice(0, EVENT_LOG_CAP))
      }),
    [rpc],
  )

  return (
    <section
      aria-label={t('webPagesOverview.homeEvents')}
      data-area="events"
      className="hm-block hm-rise flex min-w-0 flex-col gap-4"
      style={staggerStyle(index)}
    >
      <header className="flex min-w-0 items-center gap-2 text-text-muted">
        <Activity aria-hidden className="size-3.5 shrink-0" />
        <h3 className="min-w-0 truncate text-label">{t('webPagesOverview.homeEvents')}</h3>
        <span className="flex-1 text-small">
          {live ? t('webPagesOverview.homeEventsLive') : t('webPagesOverview.homeEventsPaused')}
        </span>
        {events.length > 0 ? (
          <span className="hidden text-small text-text-muted tabular-nums sm:inline">
            {tPlural('webPagesOverview.homeEventsCount', events.length)}
          </span>
        ) : null}
        <DetailsLink
          to="/settings/debug"
          label={t('webPagesOverview.homeEventsLink')}
          className={QUIET_LINK}
        >
          {t('webPagesOverview.homeDetails')}
        </DetailsLink>
      </header>
      <div
        role="log"
        aria-live="polite"
        aria-label={t('webPagesOverview.homeEvents')}
        tabIndex={0}
        className={cn(
          'scroll-contained relative h-64 overflow-y-auto rounded-card border border-border bg-surface-inset font-mono text-small shadow-inset',
          events.length > 0 && 'hm-console',
        )}
      >
        {events.length === 0 ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center font-sans">
            <span className="hm-radar">
              <RadioTower aria-hidden />
              {live ? (
                <span className="absolute top-2 right-2 flex">
                  <StatusDot tone="accent" live className="size-2" />
                </span>
              ) : null}
            </span>
            <div>
              <p className="font-medium">{t('webPagesOverview.homeEventsEmpty')}</p>
              <p className="mt-0.5 max-w-xs text-small text-text-muted">
                {t('webPagesOverview.homeEventsEmptyHint')}
              </p>
            </div>
          </div>
        ) : (
          <ol role="list" className="py-2">
            {events.map((event) => (
              <li
                key={event.id}
                className="hm-log-row grid min-w-0 grid-cols-[4.75rem_7.5rem_minmax(0,1fr)] sm:grid-cols-[4.75rem_11rem_minmax(0,1fr)] items-baseline gap-x-5 px-4 py-[3px] leading-5 hover:bg-surface-2 sm:px-5"
              >
                <span className="text-text-muted tabular-nums">{event.ts}</span>
                <span
                  className={cn(
                    'inline-flex min-w-0 items-center gap-1.5 font-medium',
                    EVENT_TEXT[eventTone(event.name)],
                  )}
                >
                  <StatusDot className="size-1.5 shrink-0" />
                  <span className="truncate">{event.name}</span>
                </span>
                <span className="min-w-0 truncate text-text-muted">{event.payload}</span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  )
}

export function HomePage() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connection = useDisplayedConnection()
  const rpcState = useConnection((s) => s.state)
  const everConnected = useRuntimeSignals((s) => s.everConnected)
  const connectedAt = useRuntimeSignals((s) => s.connectedAt)
  const versionMismatch = useRuntimeSignals((s) => s.handshake?.kind === 'protocol_mismatch')
  const reads = useAttentionReads()
  const activity = useActivityInbox((s) => s.items)
  const setupWaiting = useSetupProposals((s) => pendingProposals(s.items).length)
  const { items: current, more } = useAttentionInbox()
  // The inbox follows the socket at once, the page after its two-second grace:
  // through that grace the list stays as it was, so a blip moves nothing.
  const blip = connection === 'connected' && rpcState !== 'connected'
  const [held, setHeld] = useState(current)
  if (!blip && held !== current) setHeld(current)
  const items = blip ? held : current
  const phone = usePhone()
  const visible = useDocumentVisible()
  const poll = visible ? POLL_MS : false
  // Read once: the greeting does not flip while the page is open.
  const [greeting] = useState(() => homeGreeting(new Date().getHours()))

  const doctor = useQuery({
    queryKey: ['home', 'doctor.status'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<DoctorPayload>('doctor.status', { agentId: 'main', deep: false })
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
  })
  const status = useQuery({
    queryKey: ['home', 'status'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<StatusPayload>('status', {})
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
  })
  const route = useQuery({
    queryKey: ['home', 'config.get'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<RouteConfig>('config.get')
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
  })
  const usage = useQuery({
    queryKey: ['home', 'usage.status'],
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<UsagePayload>('usage.status', {})
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
  })
  const todayParams = dailyParams(1)
  const daily = useQuery({
    queryKey: ['home', 'usage.daily', todayParams],
    queryFn: async () => {
      await rpc.waitForConnection()
      return fetchDailyUsage(rpc, todayParams)
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
    // A failure falls back to the all-time figures; the next poll tries again.
    retry: false,
  })
  const cron = useQuery({
    queryKey: ['home', 'cron.list'],
    queryFn: async () => {
      await rpc.waitForConnection()
      // cron.list answers with a bare array or `{jobs}`.
      const data = await rpc.call<RawJob[] | { jobs?: RawJob[] }>('cron.list', {})
      return Array.isArray(data) ? data : (data?.jobs ?? [])
    },
    refetchInterval: poll,
    refetchOnWindowFocus: false,
  })
  const sessions = useSessionsList()

  const refreshing =
    doctor.isFetching ||
    status.isFetching ||
    route.isFetching ||
    usage.isFetching ||
    cron.isFetching ||
    sessions.isFetching
  const refresh = gate(requireConnection(connection))
  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ['home'] })
    void sessions.refetch()
    // What "Needs you" is made of: the runtime's issues and every inbox source.
    useRuntimeSignals.getState().refresh()
    refreshAttention()
  }
  const offline = connection !== 'connected'
  const anyData = Boolean(doctor.data || status.data || usage.data || cron.data || sessions.data)

  const usageRows = usage.data?.sessions ?? []
  const usageFigures = usage.data ? homeUsageFigures(usageRows) : null
  const today = homeTodayFigures(daily.data)
  const shownTokens = today ? today.tokens : (usageFigures?.tokens ?? 0)
  const shownCost = today ? today.cost : (usageFigures?.cost ?? 0)
  // Hold the card's skeleton until today's figures have settled, so it does
  // not show all-time numbers first and then swap them.
  const usageQuery = { ...usage, isPending: usage.isPending || daily.isPending }
  const totals = sessionsTotal(sessions.data?.rows.length ?? 0, sessions.data?.total ?? null)
  const nextJob = cron.data ? nextScheduledJob(cron.data) : null
  const routeLabel = route.data
    ? route.data.agentos_router?.enabled === true
      ? t('webPagesOverview.homeRoutePilot')
      : route.data.llm?.model || t('webPagesOverview.homeRouteUnset')
    : null
  const needs = needsList(items, phone ? NEEDS_ROWS_PHONE : NEEDS_ROWS)
  const inbox = inboxRead(reads, connectedAt)
  const unloaded = unloadedCount(activity, items, reads, connectedAt)
  const needsNow = needsState({
    rpcState,
    displayed: connection,
    everConnected,
    // The setup list reaches the inbox a render later than its store.
    inbox: setupWaiting > items.filter((item) => item.kind === 'setup').length ? 'pending' : inbox,
    doctorCurrent: doctor.dataUpdatedAt >= (connectedAt ?? 0),
    doctor,
    total: needs.waitingCount + needs.reviewCount,
  })
  const listed = new Set(
    [...needs.waiting, ...needs.review].map((item) => item.issue?.findingId ?? '').filter(Boolean),
  )
  const columns = usageColumns(usageRows)
  const tokensShown = (n: number) => formatNumber(n)

  // The one-line system summary under the greeting, from figures already
  // loaded (nothing in it ticks).
  const summary = [
    status.data
      ? status.data.provider
        ? t('webPagesOverview.homeSummaryProvider', { provider: status.data.provider })
        : t('webPagesOverview.homeSummaryNoProvider')
      : null,
    sessions.data
      ? tPlural('webPagesOverview.homeSummarySessions', totals.total ?? totals.listed)
      : null,
    usageFigures ? tPlural('webPagesOverview.homeActiveToday', usageFigures.activeToday) : null,
  ].filter(Boolean)

  return (
    <div className={PAGE_CLASS}>
      <PageHeader
        title={greeting}
        badge={
          <StatusPill
            state={needsNow}
            waiting={needs.waitingCount + unloaded}
            more={more}
            review={needs.reviewCount}
            status={doctor.data?.status}
            stale={offline && anyData}
          />
        }
        description={summary.length > 0 ? summary.join(' · ') : t('webPagesOverview.homeSubtitle')}
        actions={
          <Button variant="primary" asChild>
            <Link to="/new">
              <Plus aria-hidden />
              {t('webPagesOverview.homeNewSession')}
            </Link>
          </Button>
        }
      />

      <div className="hm-bento">
        <div className="hm-grid">
          <NeedsYou
            state={needsNow}
            list={needs}
            total={attentionCount(items)}
            more={more}
            findings={openFindings(doctor.data?.findings).length}
            offline={offline}
            versionMismatch={versionMismatch}
            partial={inbox === 'failed'}
            unloaded={unloaded}
          />

          <section aria-labelledby="home-health" data-area="health" className="hm-health">
            <div className="hm-heading">
              <h2 id="home-health">{t('webPagesOverview.homeHealth')}</h2>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={t('webPagesOverview.refresh')}
                title={refresh.reason ?? t('webPagesOverview.refresh')}
                disabled={refresh.disabled || refreshing}
                onClick={refreshAll}
                className="-mr-1.5 text-text-muted hover:text-text touch:-mr-3.5"
              >
                <RefreshCw className={refreshing ? 'animate-spin' : undefined} aria-hidden />
              </Button>
            </div>
            <Readiness doctor={doctor} listed={listed} offline={offline} index={1} />
            <Tile
              area="prov"
              index={1}
              variant="cell"
              title={t('webPagesOverview.homeProvider')}
              to="/settings/models"
              linkLabel={t('webPagesOverview.homeProviderLink')}
              query={status}
            >
              <CellValue>
                {status.data?.provider || t('webPagesOverview.homeProviderNone')}
              </CellValue>
              <Hint className="line-clamp-1">
                {routeLabel
                  ? t('webPagesOverview.homeRoute', { route: routeLabel })
                  : route.isError
                    ? t('webPagesOverview.homeRouteFailed')
                    : t('webPagesOverview.homeRouteLoading')}
              </Hint>
            </Tile>

            <Tile
              area="up"
              index={2}
              variant="cell"
              title={t('webPagesOverview.homeUptime')}
              to="/settings/gateway"
              linkLabel={t('webPagesOverview.homeUptimeLink')}
              query={status}
            >
              <UptimeValue
                ms={status.data?.uptime_ms}
                at={status.dataUpdatedAt}
                live={!offline && !status.isError}
              />
              <Hint className="line-clamp-1">
                {status.data?.version
                  ? t('webPagesOverview.homeVersion', { version: status.data.version })
                  : t('webPagesOverview.homeVersionUnknown')}
              </Hint>
            </Tile>
          </section>

          <section aria-labelledby="home-activity" className="hm-activity">
            <h2 id="home-activity" data-area="activity" className="hm-heading">
              {t('webPagesOverview.homeActivity')}
            </h2>
            <Tile
              area="sess"
              index={3}
              title={t('webPagesOverview.homeSessions')}
              icon={<MessageSquare />}
              to="/sessions"
              linkLabel={t('webPagesOverview.homeSessionsLink')}
              query={sessions}
              bodyClassName="flex-1 gap-3"
            >
              {totals.truncated && totals.total === null ? (
                <Hint>
                  {t('webPagesOverview.homeSessionsPartialHint', {
                    count: formatNumber(totals.listed),
                  })}
                </Hint>
              ) : null}
              <SessionsPulse
                rows={sessions.rows}
                figure={
                  totals.total !== null ? (
                    <Counted value={totals.total} render={formatNumber} />
                  ) : (
                    t('webPagesOverview.homeSessionsAtLeast', {
                      count: formatNumber(totals.listed),
                    })
                  )
                }
              />
            </Tile>

            <Tile
              area="next"
              index={4}
              title={t('webPagesOverview.homeNextRun')}
              icon={<CalendarClock />}
              to="/automations"
              linkLabel={t('webPagesOverview.homeNextRunLink')}
              query={cron}
              bodyClassName="flex-row items-center gap-5"
            >
              {nextJob ? (
                <>
                  <Countdown job={nextJob} awaiting={nextRunText(nextJob)} />
                  <p className="sr-only">{nextRunText(nextJob)}</p>
                  <div className="flex max-w-full min-w-0 flex-col items-start gap-1">
                    <p
                      title={nextJob.name || nextJob.id || ''}
                      className="line-clamp-2 font-medium break-words"
                    >
                      {nextJob.name || nextJob.id || ''}
                    </p>
                    <p className="text-small text-text-muted">{nextRunAbs(nextJob)}</p>
                    <code className="mt-1 rounded-sm bg-surface-2 px-1.5 py-px font-mono text-small text-text-muted">
                      {jobSchedule(nextJob)}
                    </code>
                  </div>
                </>
              ) : (
                <>
                  <Ring value={0} dashed>
                    <CalendarClock className="text-text-muted" />
                  </Ring>
                  <div className="flex min-w-0 flex-col items-start gap-1">
                    <p className="font-medium">{t('webPagesOverview.homeNextRunNone')}</p>
                    <Hint>{t('webPagesOverview.homeNextRunNoneHint')}</Hint>
                    <Button asChild size="sm" variant="outline" className="mt-1">
                      <Link to="/automations" viewTransition>
                        {t('webPagesOverview.homeNextRunCreate')}
                        <ArrowRight aria-hidden />
                      </Link>
                    </Button>
                  </div>
                </>
              )}
            </Tile>

            <Tile
              area="usage"
              index={5}
              title={t(today ? 'webPagesOverview.homeUsageToday' : 'webPagesOverview.homeUsage')}
              icon={<Coins />}
              to="/usage"
              linkLabel={t('webPagesOverview.homeUsageLink')}
              query={usageQuery}
              bodyClassName="gap-4"
            >
              <div className="flex flex-wrap items-baseline gap-x-8 gap-y-2">
                <div className="min-w-0">
                  <p className="text-stat tabular-nums">
                    <Counted value={shownTokens} render={tokensShown} />{' '}
                    <span className="text-ui font-normal tracking-normal text-text-muted">
                      {t('webPagesOverview.homeTokensUnit')}
                    </span>
                  </p>
                </div>
                <p className="text-[1.25rem] leading-8 font-semibold tracking-[-0.015em] tabular-nums">
                  {formatCost(shownCost, { decimals: 2 })}{' '}
                  <span className="text-ui font-normal tracking-normal text-text-muted">
                    {t('webPagesOverview.homeSpentUnit')}
                  </span>
                </p>
              </div>
              <div className="relative flex flex-col gap-2">
                <UsageBars
                  columns={columns}
                  ghost={columns.length === 0}
                  label={(c) =>
                    t('webPagesOverview.homeBarLabel', {
                      session: c.key,
                      input: formatNumber(c.input),
                      output: formatNumber(c.output),
                    })
                  }
                />
                {columns.length === 0 ? (
                  <div className="hm-chart-empty absolute inset-x-0 top-0 flex h-[5.5rem] flex-col items-center justify-center text-center">
                    <p className="font-medium">{t('webPagesOverview.homeUsageEmpty')}</p>
                    <p className="text-small text-text-muted">
                      {t('webPagesOverview.homeUsageEmptyHint')}
                    </p>
                  </div>
                ) : null}
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-small text-text-muted">
                  {columns.length > 0 ? (
                    <>
                      <span className="inline-flex items-center gap-1.5">
                        <span aria-hidden className="ov-swatch" />
                        {t('webPagesOverview.homeLegendInput')}
                      </span>
                      <span className="inline-flex items-center gap-1.5">
                        <span aria-hidden className="ov-swatch" data-series="output" />
                        {t('webPagesOverview.homeLegendOutput')}
                      </span>
                      <span className="hidden sm:inline">
                        {t('webPagesOverview.homeBarsCaption')}
                      </span>
                    </>
                  ) : null}
                  <span className="ml-auto">
                    {tPlural('webPagesOverview.homeActiveToday', usageFigures?.activeToday ?? 0)}
                  </span>
                  {today?.since != null ? (
                    <span className="basis-full">
                      {t('webPagesOverview.homeUsageSince', {
                        time: new Date(today.since).toLocaleTimeString(undefined, {
                          hour: 'numeric',
                          minute: '2-digit',
                        }),
                      })}
                    </span>
                  ) : daily.data?.recording && !today ? (
                    <span className="basis-full">{t('webPagesOverview.homeUsageNoRecords')}</span>
                  ) : null}
                  {today?.missed ? (
                    <span className="basis-full text-warn">
                      {t('webPagesOverview.homeUsageMissed')}
                    </span>
                  ) : null}
                </div>
              </div>
            </Tile>

            <EventConsole live={!offline} index={5} />
          </section>
        </div>
      </div>
    </div>
  )
}
