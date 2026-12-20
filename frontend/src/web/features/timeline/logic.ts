import { getLocale, t } from '@/i18n'
import '@/i18n/en/webTimeline'
import type { ActivityState } from '@/views/activity/StatusGlyph'
import { formatDuration } from '@/lib/session-panel/duration'
import type {
  ActivityTimelineParams,
  ActivityTimelineResult,
  TimelineEvent,
} from '@/lib/protocol/activity.generated'

export type { TimelineEvent }
export type TimelineKind = TimelineEvent['kind']

/** Events per page. */
export const PAGE_SIZE = 100
export const TIMELINE_QUERY_KEY = ['activity-timeline'] as const

/** One session's view lists every kind; the runtime-wide one no tool or compaction events. */
export const SESSION_KINDS: readonly TimelineKind[] = [
  'turn',
  'tool',
  'subagent',
  'cron',
  'compaction',
  'error',
  'approval',
]
export const RUNTIME_KINDS: readonly TimelineKind[] = [
  'turn',
  'subagent',
  'cron',
  'error',
  'approval',
]

/** An agent id as the gateway normalizes it (`normalize_agent_id`, 64 characters at most). */
function agentId(raw: string): string {
  const id = raw.trim()
  if (!id || id.toLowerCase() === 'default') return 'main'
  const normal = id
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '-')
    .replace(/^-+|-+$/g, '')
  const capped = normal ? normal.slice(0, 64) : 'default'
  return capped === 'default' ? 'main' : capped
}

/**
 * A `?session=` key as the gateway names it (`canonicalize_session_key`):
 * trimmed, the `webchat:default` and `subagent:agent:…` aliases resolved, the
 * agent id normalized. The session's stream frames carry that form. Kept
 * here, not imported from the chat's helpers, so the route stays a small
 * entry in the initial bundle's preload list.
 */
export function timelineSessionKey(raw: string): string {
  const key = raw.trim()
  if (key === 'webchat:default') return 'agent:main:webchat:default'
  if (key.startsWith('subagent:agent:')) {
    return 'subagent:' + timelineSessionKey(key.slice('subagent:'.length))
  }
  if (!key.startsWith('agent:')) return key
  const parts = key.split(':')
  parts[1] = agentId(parts[1] ?? '')
  return parts.join(':')
}

/** `1.5K`, `2.0M`: a count in the form the Usage page uses. */
function count(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K'
  return String(n)
}

export function kindsFor(sessionKey: string | null): readonly TimelineKind[] {
  return sessionKey ? SESSION_KINDS : RUNTIME_KINDS
}

export function timelineQueryKey(sessionKey: string | null, kinds: readonly TimelineKind[]) {
  return [...TIMELINE_QUERY_KEY, sessionKey ?? '', [...kinds].sort().join(',')] as const
}

/** The params of one page; every kind is the default, so it is not sent. */
export function timelineParams(
  sessionKey: string | null,
  kinds: readonly TimelineKind[],
  before: string | null,
): ActivityTimelineParams {
  const params: ActivityTimelineParams = { limit: PAGE_SIZE }
  if (sessionKey) params.sessionKey = sessionKey
  const all = kindsFor(sessionKey)
  if (kinds.length !== all.length) params.kinds = all.filter((k) => kinds.includes(k))
  if (before) params.before = before
  return params
}

export interface TimelinePage {
  events: TimelineEvent[]
  nextCursor: string | null
  truncated: boolean
  /** The gateway's clock minus this browser's when the page came (ms). */
  offset: number
}

/** A page of `activity.timeline`, tolerant of a partial answer. */
export function readPage(data: unknown, receivedAt: number = Date.now()): TimelinePage {
  const answer = data as Partial<ActivityTimelineResult> | null
  const now = answer?.now
  return {
    events: Array.isArray(answer?.events) ? answer.events : [],
    nextCursor: typeof answer?.nextCursor === 'string' ? answer.nextCursor : null,
    truncated: answer?.truncated === true,
    offset: typeof now === 'number' && Number.isFinite(now) ? now - receivedAt : 0,
  }
}

/** Every page's events in order, each once (a page read again may repeat one). */
export function flattenPages(pages: readonly TimelinePage[]): TimelineEvent[] {
  const seen = new Set<string>()
  const out: TimelineEvent[] = []
  for (const page of pages) {
    for (const event of page.events) {
      if (seen.has(event.id)) continue
      seen.add(event.id)
      out.push(event)
    }
  }
  return out
}

/** The parsed `?kinds=` of the URL: the view's kinds that it names, else all of them. */
export function kindsFromSearch(value: string | null, sessionKey: string | null): TimelineKind[] {
  const all = kindsFor(sessionKey)
  if (!value) return [...all]
  const named = value.split(',').filter((k): k is TimelineKind => all.includes(k as TimelineKind))
  return named.length ? all.filter((k) => named.includes(k)) : [...all]
}

export function kindLabel(kind: TimelineKind): string {
  switch (kind) {
    case 'turn':
      return t('webTimeline.kindTurn')
    case 'tool':
      return t('webTimeline.kindTool')
    case 'subagent':
      return t('webTimeline.kindSubagent')
    case 'cron':
      return t('webTimeline.kindCron')
    case 'compaction':
      return t('webTimeline.kindCompaction')
    case 'error':
      return t('webTimeline.kindError')
    default:
      return t('webTimeline.kindApproval')
  }
}

/** An event's state as one of the shared glyph states. */
export function glyphState(event: Pick<TimelineEvent, 'state'>): ActivityState {
  switch (event.state) {
    case 'queued':
    case 'running':
      return 'working'
    case 'needs_you':
      return 'needs_you'
    case 'done':
      return 'done'
    case 'failed':
      return 'failed'
    default:
      return 'idle'
  }
}

export function stateLabel(state: TimelineEvent['state']): string {
  switch (state) {
    case 'queued':
      return t('webTimeline.stateQueued')
    case 'running':
      return t('webTimeline.stateRunning')
    case 'done':
      return t('webTimeline.stateDone')
    case 'failed':
      return t('webTimeline.stateFailed')
    case 'cancelled':
      return t('webTimeline.stateCancelled')
    case 'needs_you':
      return t('webTimeline.stateNeedsYou')
    default:
      return t('webTimeline.stateUnknown')
  }
}

function turnHeadline(event: TimelineEvent): string {
  const cron = event.kind === 'cron'
  if (event.ref.phase === 'queued') {
    if (event.state === 'queued')
      return cron ? t('webTimeline.cronQueued') : t('webTimeline.turnQueued')
    return cron ? t('webTimeline.cronNeverStarted') : t('webTimeline.turnNeverStarted')
  }
  if (event.ref.phase !== 'end') {
    return cron ? t('webTimeline.cronStarted') : t('webTimeline.turnStarted')
  }
  switch (event.state) {
    case 'done':
      return cron ? t('webTimeline.cronDone') : t('webTimeline.turnDone')
    case 'failed':
      return cron ? t('webTimeline.cronFailed') : t('webTimeline.turnFailed')
    case 'cancelled':
      return cron ? t('webTimeline.cronCancelled') : t('webTimeline.turnCancelled')
    default:
      return cron ? t('webTimeline.cronEnded') : t('webTimeline.turnEnded')
  }
}

/** What happened, in words. A tool's name is the only text from the gateway, kept as code. */
export function headline(event: TimelineEvent): string {
  switch (event.kind) {
    case 'turn':
    case 'cron':
      return turnHeadline(event)
    case 'tool':
      return event.title
        ? t('webTimeline.toolNamed', { tool: event.title })
        : t('webTimeline.toolUnnamed')
    case 'subagent': {
      const acp = event.ref.childKind === 'acp'
      if (event.ref.childSessionKey) {
        return acp ? t('webTimeline.acpStarted') : t('webTimeline.subagentStarted')
      }
      return acp ? t('webTimeline.acpRun') : t('webTimeline.subagentRun')
    }
    case 'compaction':
      return t('webTimeline.compacted')
    case 'error':
      return event.title
        ? t('webTimeline.errorNamed', { name: event.title })
        : t('webTimeline.errorUnnamed')
    default:
      return event.title
        ? t('webTimeline.approvalTool', { tool: event.title })
        : t('webTimeline.approvalWaiting')
  }
}

/** The tool's state in words, for a tool event. */
export function toolOutcome(event: TimelineEvent): string | null {
  if (event.kind !== 'tool') return null
  switch (event.state) {
    case 'running':
      return t('webTimeline.toolRunning')
    case 'done':
      return t('webTimeline.toolDone')
    case 'failed':
      return t('webTimeline.toolFailed')
    default:
      return t('webTimeline.toolUnknown')
  }
}

/** A short second line: a duration, the agent, a compaction's counts. */
export function detail(event: TimelineEvent): string[] {
  const parts: string[] = []
  const { ref } = event
  if (typeof ref.durationMs === 'number' && ref.phase === 'end') {
    parts.push(t('webTimeline.ranFor', { duration: formatDuration(ref.durationMs) }))
  }
  if (ref.agentId && (event.kind === 'subagent' || event.kind === 'turn')) {
    parts.push(t('webTimeline.agent', { agent: ref.agentId }))
  }
  if (event.kind === 'compaction' && typeof ref.removed === 'number') {
    parts.push(
      typeof ref.tokensBefore === 'number' && typeof ref.tokensAfter === 'number'
        ? t('webTimeline.compactedDetail', {
            removed: count(ref.removed),
            before: count(ref.tokensBefore),
            after: count(ref.tokensAfter),
          })
        : t('webTimeline.compactedRemoved', { removed: count(ref.removed) }),
    )
  }
  return parts
}

/** The last parts of a session key (`webchat:owner`), for "in …". */
export function sessionShortName(key: string): string {
  const parts = key.split(':')
  return parts.length > 2 ? parts.slice(2).join(':') : key
}

export function clockTime(at: number): string {
  return new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
    new Date(at),
  )
}

/** "3 min ago", "in 2 h" style, against the gateway's *now*. */
export function relativeTime(at: number, now: number): string {
  const seconds = Math.round((at - now) / 1000)
  const format = new Intl.RelativeTimeFormat(getLocale(), { numeric: 'auto', style: 'short' })
  const abs = Math.abs(seconds)
  if (abs < 45) return format.format(0, 'second')
  if (abs < 45 * 60) return format.format(Math.round(seconds / 60), 'minute')
  if (abs < 22 * 3600) return format.format(Math.round(seconds / 3600), 'hour')
  return format.format(Math.round(seconds / 86400), 'day')
}

function dayStart(at: number): number {
  const date = new Date(at)
  date.setHours(0, 0, 0, 0)
  return date.getTime()
}

/** The heading of the day *at* falls on: Today, Yesterday, or the date. */
export function dayHeading(at: number, now: number): string {
  const day = dayStart(at)
  const today = dayStart(now)
  if (day === today) return t('webTimeline.today')
  if (today - day <= 26 * 3600_000 && today - day > 0) return t('webTimeline.yesterday')
  return new Intl.DateTimeFormat(getLocale(), {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  }).format(new Date(at))
}

export interface DayGroup {
  key: number
  heading: string
  events: TimelineEvent[]
}

/** Events grouped by the day they fall on, in the order given. */
export function groupByDay(events: readonly TimelineEvent[], now: number): DayGroup[] {
  const groups: DayGroup[] = []
  for (const event of events) {
    const key = dayStart(event.ts)
    const last = groups[groups.length - 1]
    if (last && last.key === key) last.events.push(event)
    else groups.push({ key, heading: dayHeading(event.ts, now), events: [event] })
  }
  return groups
}

export type UnnamedReason = NonNullable<TimelineEvent['ref']['unnamed']>

/** Why some tool calls in *events* have no name, each reason once, in a fixed order. */
export function unnamedReasons(events: readonly TimelineEvent[]): UnnamedReason[] {
  const found = new Set<UnnamedReason>()
  for (const event of events) {
    if (event.kind === 'tool' && !event.title && event.ref.unnamed) found.add(event.ref.unnamed)
  }
  return (['acp', 'not_identifier', 'unregistered'] as const).filter((r) => found.has(r))
}

export function unnamedReasonText(reason: UnnamedReason): string {
  switch (reason) {
    case 'acp':
      return t('webTimeline.unnamedAcp')
    case 'not_identifier':
      return t('webTimeline.unnamedNotIdentifier')
    default:
      return t('webTimeline.unnamedUnregistered')
  }
}

export interface TimelineData {
  pages: TimelinePage[]
  pageParams: (string | null)[]
}

/**
 * Events of the history, as opposed to the pending approvals that lead the
 * first page whatever their time (they are not in time order with the rest).
 */
function history(page: TimelinePage): TimelineEvent[] {
  return page.events.filter((e) => e.kind !== 'approval')
}

/** The newest history event the loaded pages hold: where a fresh read must reach. */
function anchorOf(pages: readonly TimelinePage[]): TimelineEvent | undefined {
  for (const page of pages) {
    const first = history(page)[0]
    if (first) return first
  }
  return undefined
}

/** The oldest time the history of *pages* covers; none when they list no history. */
function oldestTs(pages: readonly TimelinePage[]): number | undefined {
  let oldest: number | undefined
  for (const page of pages) {
    for (const event of history(page)) {
      if (oldest === undefined || event.ts < oldest) oldest = event.ts
    }
  }
  return oldest
}

/**
 * Whether freshly read pages reach *anchor*: they cover down to its time (by
 * time, never by an id: an event that moved, a turn that changed, keeps its
 * id), or there is nothing older to read.
 */
function reaches(head: readonly TimelinePage[], anchor: TimelineEvent): boolean {
  if (head.at(-1)?.nextCursor == null) return true
  const oldest = oldestTs(head)
  return oldest !== undefined && oldest <= anchor.ts
}

/**
 * The freshly read pages a live change needs: the first page, then as many
 * pages after it as it takes to reach the loaded pages' newest history event
 * (more than a page of news), at most as many as are loaded.
 */
export async function readLiveHead(
  old: TimelineData | undefined,
  fresh: TimelinePage,
  more: (cursor: string) => Promise<TimelinePage>,
): Promise<TimelinePage[]> {
  const head = [fresh]
  const anchor = old && old.pages.length > 1 ? anchorOf(old.pages) : undefined
  if (!anchor) return head
  for (let reads = 1; reads < old!.pages.length && !reaches(head, anchor); reads++) {
    const cursor = head.at(-1)!.nextCursor
    if (!cursor) break
    head.push(await more(cursor))
  }
  return head
}

/**
 * The loaded pages with freshly read ones in front.
 *
 * When the fresh pages reach the loaded pages' newest history event, the
 * older pages stay. Their events newer than the oldest one the fresh pages
 * list, and that the fresh pages no longer list, are dropped: a turn that
 * moved up, a row that went away. So is a pending approval the fresh pages
 * no longer list once they also list history (approvals come first, so they
 * listed every pending one). An event at exactly that oldest time stays: the
 * fresh page may have stopped in the middle of a group at one time.
 * Otherwise (more news than the pages read hold) only the fresh pages stay,
 * and "Load older" goes on from them.
 */
export function spliceLive(old: TimelineData | undefined, head: TimelinePage[]): TimelineData {
  const params: (string | null)[] = [null]
  for (const page of head.slice(0, -1)) params.push(page.nextCursor)
  const fresh = { pages: head, pageParams: params }
  if (!old || old.pages.length <= 1) return fresh
  const anchor = anchorOf(old.pages)
  const last = head.at(-1)!
  if (!anchor || last.nextCursor == null || !reaches(head, anchor)) return fresh
  const listed = new Set(head.flatMap((page) => page.events.map((e) => e.id)))
  const oldest = oldestTs(head)!
  const kept = old.pages.map((page) => ({
    ...page,
    events: page.events.filter((e) => {
      if (listed.has(e.id)) return false
      if (e.kind === 'approval') return false
      return e.ts <= oldest
    }),
  }))
  return rechunk([...head, ...kept], head[0]!.offset)
}

/**
 * *pages* as pages of ``PAGE_SIZE`` events again, in the same order, so a
 * splice adds a page only for a page's worth of news: a reconnect (which reads
 * every loaded page again) and the read-on bound then follow what is on
 * screen. The last page keeps the last page's ``nextCursor`` (and a last page
 * with no events stays, with its ``truncated``). TanStack v5 reads only
 * ``pageParams[0]`` (a refetch starts from it and follows each fresh page's
 * own cursor) and the last page's ``nextCursor``; the cursors in between
 * stand for the end of the list.
 */
export function rechunk(pages: readonly TimelinePage[], offset: number): TimelineData {
  const last = pages.at(-1)!
  const events = flattenPages(pages)
  const out: TimelinePage[] = []
  for (let start = 0; start < events.length || out.length === 0; start += PAGE_SIZE) {
    out.push({
      events: events.slice(start, start + PAGE_SIZE),
      nextCursor: last.nextCursor,
      truncated: false,
      offset,
    })
  }
  if (last.events.length === 0 && events.length > 0) {
    out.push({ ...last, offset })
  } else {
    out[out.length - 1] = { ...out[out.length - 1]!, truncated: last.truncated }
  }
  return { pages: out, pageParams: out.map((_, i) => (i === 0 ? null : last.nextCursor)) }
}

/** The frames of a session's stream that change its timeline. */
export function changesSessionTimeline(name: string): boolean {
  return (
    name.startsWith('task.') ||
    name === 'session.event.tool_use_start' ||
    name === 'session.event.tool_result' ||
    name === 'session.event.error' ||
    name === 'session.event.done' ||
    name === 'session.event.subagent_completion' ||
    name === 'session.event.compaction'
  )
}

/** The gateway events after which the runtime-wide timeline is read again. */
export const RUNTIME_EVENTS = [
  'activity.changed',
  'approval.requested',
  'approval.resolved',
  'tasks.changed',
] as const

/** Why the timeline was refused, in words; the error's own message for anything else. */
export function timelineErrorText(error: unknown): string {
  const code = (error as { code?: unknown } | null)?.code
  if (code === 'activity.operator_required') return t('webTimeline.refused')
  return error instanceof Error ? error.message : String(error ?? '')
}

/** A gateway from before `activity.timeline` answers METHOD_NOT_FOUND. */
export function methodMissing(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === 'METHOD_NOT_FOUND'
}
