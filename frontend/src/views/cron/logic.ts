// Pure cron helpers, first ported 1:1 from the retired console's cron.js view
// (the line ranges cited below point into that source). RPC calls, event
// subscriptions and rendering live in the callers (the web console's
// Automations page and editor, the desktop's Jobs and trading desk views); this
// module owns the pure derivations (cron parse/humanize + next-run computation, schedule/kind
// labels, run-status derivation, list sorting, and the time/duration
// formatters).

/** A raw cron job row from cron.list (all fields optional; snake or camel). */
import { t } from '@/i18n'
import '@/i18n/en/cron'
import {
  normalizePermissionMode,
  permissionModeOf,
  type PermissionChoice,
  type PermissionMode,
} from '@/services/approval-monitor'

export interface RawJob {
  id?: string
  name?: string
  enabled?: boolean
  status?: string
  expression?: string
  schedule?: string
  scheduleKind?: string
  schedule_kind?: string
  scheduleRaw?: string | number
  schedule_raw?: string | number
  next_run?: string | number | null
  last_run?: string | number | null
  last_status?: string
  payloadKind?: string
  payload_kind?: string
  /** The file under ~/.agentos/scripts/ the scheduler runs, if the job has one. */
  script?: string
  /** Arguments passed to that script. */
  scriptArgs?: unknown
  /** The working directory the script runs in. */
  workdir?: string
  sessionTarget?: string
  session_target?: string
  message?: string
  prompt?: string
  agentId?: string
  tz?: string
  wakeMode?: string
  wake_mode?: string
  delivery?: RawDelivery | null
  originSessionKey?: string
  origin_session_key?: string
  targetSessionKey?: string
  target_session_key?: string
  sessionKey?: string
  session_key?: string
  creatorSessionKey?: string
  creator_session_key?: string
  createdFrom?: string
  created_from?: string
  /** The job's own permission mode (ask | auto | bypass); null when it has none. */
  permissionMode?: string | null
  /** The same mode as the token it is stored as. Read `permissionMode` instead. */
  elevated?: string | null
  effectiveElevated?: string | null
  [key: string]: unknown
}

/** A raw delivery block on a job (from the wire). */
export interface RawDelivery {
  mode?: string
  channelName?: string
  to?: string
  channelId?: string
  accountId?: string
  webhookUrl?: string
  bestEffort?: boolean
  failureDestination?: RawDelivery | null
  [key: string]: unknown
}

/** One recipient a channel can be pointed at, from `channels.deliveryTargets`. */
export interface DeliveryTarget {
  /** The value that goes on the wire as `channelId` — a Telegram chat id, say. */
  id: string
  /** What a human recognises: a display name, a username, or the id itself. */
  label: string
  kind: string
}

/**
 * Known recipients keyed by channel name. A channel is absent when the gateway
 * has no way to enumerate its chats — the caller must then let the operator
 * type an id rather than imply the list is exhaustive.
 */
export type DeliveryTargetMap = Record<string, DeliveryTarget[]>

/** The recipients on offer for `channel`, or none when we cannot enumerate them. */
export function targetsForChannel(
  targets: DeliveryTargetMap | undefined,
  channel: string,
): DeliveryTarget[] {
  const key = (channel || '').trim()
  if (!key || !targets) return []
  // A job saved by an older client may hold the channel's name lowercased.
  const folded = key.toLowerCase()
  const name = key in targets ? key : Object.keys(targets).find((n) => n.toLowerCase() === folded)
  return (name && targets[name]) || []
}

/** A raw run-history row from cron.runs (all fields optional; snake or camel). */
export interface RawRun {
  id?: string
  started_at?: string | number
  status?: string
  duration_ms?: number | null
  /** Preview only — cron.runs caps this. Full text comes from cron.runOutput. */
  summary?: string
  summaryTruncated?: boolean
  sessionKey?: string
  /** Whether sessionKey names a session that still exists and can be opened. */
  chatAvailable?: boolean
  deliveryStatus?: unknown
  delivery_status?: unknown
  [key: string]: unknown
}

// ── job-kind label / class ────────────────────────────────

/** — the human kind label for a job (reminder / system / agent). */
export function jobKindLabel(job: RawJob): string {
  const kind = job.payloadKind || job.payload_kind
  if (kind === 'reminder') return t('cron.kindReminder')
  if (kind === 'system_event') return t('cron.kindSystemEvent')
  if (kind === 'script') return t('cron.kindScript')
  return t('cron.kindAgentTask')
}

/**
 * reminder→is-reminder, everything else→is-agent. Script jobs
 * join the reminder bucket: both deliver without ever reaching a model.
 */
export function jobKindClass(job: RawJob): 'is-reminder' | 'is-agent' {
  const kind = job.payloadKind || job.payload_kind
  return kind === 'reminder' || kind === 'script' ? 'is-reminder' : 'is-agent'
}

/**
 * The job's elevation mode, or '' when it runs under the default read-only
 * cron tool surface. Read from the top-level wire field with a fallback to the
 * policy blob it is stored in, so a card renders correctly against either.
 */
export function jobElevated(job: RawJob | null | undefined): string {
  if (!job) return ''
  const direct = job.effectiveElevated || job.elevated
  if (typeof direct === 'string' && direct) return direct
  const policy = job.toolPolicy as { elevated?: unknown } | undefined
  const nested = policy?.elevated
  return typeof nested === 'string' ? nested : ''
}

/**
 * The job's own permission mode under its public name, or '' when it has
 * none. Read from the wire's `permissionMode`; a gateway that predates it only
 * sends the stored token, which is translated.
 */
export function jobPermissionMode(job: RawJob | null | undefined): PermissionMode | '' {
  if (!job) return ''
  return normalizePermissionMode(job.permissionMode) || permissionModeOf(jobElevated(job))
}

/** — the session-target display (camel|snake|—). */
export function jobTarget(job: RawJob): string {
  return String(job.sessionTarget || job.session_target || '—')
}

/** Return the session recorded as the job creation source. */
export function jobCreatedFrom(job: RawJob): string {
  return String(
    job.createdFrom || job.created_from || job.creatorSessionKey || job.creator_session_key || '',
  )
}

/** UUIDs are unreadable at card width; show head+tail, copy the full value. */
export function shortCronId(id: string): string {
  const s = String(id || '')
  return s.length > 16 ? `${s.slice(0, 8)}…${s.slice(-4)}` : s
}

/** — the schedule expression display (expression|schedule|—). */
export function jobSchedule(job: RawJob): string {
  return String(job.expression || job.schedule || '—')
}

// ── run-status derivation ──────────────

/**
 * a job's next run is "upcoming" when it is enabled, not
 * currently running, and its next_run parses to a future timestamp.
 */
export function isUpcomingRun(job: RawJob, now: number = Date.now()): boolean {
  if (!job || !job.enabled || !job.next_run) return false
  if (job.status === 'running') return false
  const ts = new Date(job.next_run as string | number)
  return !Number.isNaN(ts.getTime()) && ts.getTime() > now
}

/**
 * the status dot variant for a job row: off when
 * disabled, error on a failed last run, else on. Status color is expressed via
 * the --tone primitive by the caller; this returns the semantic bucket.
 */
export type CronDot = 'off' | 'error' | 'on'

export function jobDotState(job: RawJob): CronDot {
  if (!job.enabled) return 'off'
  const lastStatus = job.last_status || (job.last_run ? 'ok' : null)
  if (lastStatus === 'error' || lastStatus === 'fail') return 'error'
  return 'on'
}

/** — a last_status is "good" (ok/success) vs anything else. */
export function isOkStatus(status: string | undefined | null): boolean {
  return status === 'ok' || status === 'success'
}

// ── Job health + overlap policy (cron.list `health` / `concurrency`) ─────────

/** A job's recent-run health, as the card shows it. */
export interface JobRuntimeHealth {
  consecutiveFailures: number
  lastError: string
  /** The job keeps failing: the scheduler is backing it off, or gave up on it. */
  degraded: boolean
  /** Where it came from: the `health` block, or the older flat fields. */
  source: 'health' | 'legacy'
}

function failureCount(raw: unknown): number {
  const n = Number(raw ?? 0)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0
}

/** The streak at which the engine calls a job degraded (`job_health` in the scheduler). */
export const DEGRADED_FAILURE_THRESHOLD = 3

/**
 * The job's run health, normalised. Gateways from this release send a
 * `health` block (`consecutive_failures`, `last_error`, `degraded`; snake or
 * camel case) and it is used as is. Older ones send `consecutive_errors` and
 * `lastResult` (the last error) flat on the job; the same rule the engine
 * applies then decides `degraded` (a streak of 3, or a job the scheduler
 * gave up on). Null when the job carries neither, so nothing is shown
 * rather than a guessed "healthy".
 */
export function jobRuntimeHealth(job: RawJob): JobRuntimeHealth | null {
  const raw = job.health
  if (raw && typeof raw === 'object') {
    const h = raw as Record<string, unknown>
    const lastError = h.last_error ?? h.lastError
    return {
      consecutiveFailures: failureCount(h.consecutive_failures ?? h.consecutiveFailures),
      lastError: typeof lastError === 'string' ? lastError.trim() : '',
      degraded: h.degraded === true,
      source: 'health',
    }
  }
  const streak = job.consecutive_errors ?? job.consecutiveErrors
  const lastResult = typeof job.lastResult === 'string' ? job.lastResult.trim() : ''
  if (streak === undefined && !lastResult) return null
  const consecutiveFailures = failureCount(streak)
  return {
    consecutiveFailures,
    lastError: lastResult,
    degraded: consecutiveFailures >= DEGRADED_FAILURE_THRESHOLD || job.status === 'failed',
    source: 'legacy',
  }
}

export type ConcurrencyPolicy = 'forbid' | 'replace' | 'allow'

export const CONCURRENCY_POLICIES: readonly ConcurrencyPolicy[] = ['forbid', 'replace', 'allow']

/** The job's overlap policy, or null when the payload has no (known) `concurrency`. */
export function jobConcurrency(job: RawJob): ConcurrencyPolicy | null {
  const raw = job.concurrency
  return typeof raw === 'string' && (CONCURRENCY_POLICIES as readonly string[]).includes(raw)
    ? (raw as ConcurrencyPolicy)
    : null
}

export function concurrencyLabel(policy: ConcurrencyPolicy): string {
  if (policy === 'forbid') return t('cron.concurrencyForbid')
  if (policy === 'replace') return t('cron.concurrencyReplace')
  return t('cron.concurrencyAllow')
}

// ── next-run text derivations ─────────────────────────────

/**
 * the "next run" cell text: '—' when disabled/absent/invalid,
 * 'running' while running, 'awaiting update' when the timestamp is already in
 * the past, else a human countdown ("in 5m 0s").
 */
export function nextRunText(job: RawJob, now: number = Date.now()): string {
  if (!job || !job.enabled) return t('common.dash')
  if (job.status === 'running') return t('cron.nextRunning')
  if (!job.next_run) return t('common.dash')
  const ts = new Date(job.next_run as string | number)
  if (Number.isNaN(ts.getTime())) return t('common.dash')
  if (ts.getTime() <= now) return t('cron.nextAwaiting')
  return humanCountdown(ts, now)
}

/**
 * the absolute "next run" companion string ('' when
 * disabled/running/absent/past, else a friendly today/tomorrow/date+time).
 */
export function nextRunAbs(job: RawJob, now: number = Date.now()): string {
  if (!job || !job.enabled || job.status === 'running' || !job.next_run) return ''
  const ts = new Date(job.next_run as string | number)
  if (Number.isNaN(ts.getTime()) || ts.getTime() <= now) return ''
  return humanTime(ts, now)
}

// ── list sort ─────────────────────────────────────────────

export type SortCol =
  'name' | 'payloadKind' | 'sessionTarget' | 'expression' | 'last_run' | 'next_run'

/**
 * non-mutating sort. Date columns (next_run/last_run) compare
 * numerically, pushing missing timestamps to the far end (Infinity asc /
 * -Infinity desc); everything else compares as a lower-cased string. asc flag
 * flips the comparison.
 */
export function sortJobs<T extends RawJob>(list: T[], col: string, asc: boolean): T[] {
  return [...list].sort((a, b) => {
    let va: number | string = (a as Record<string, unknown>)[col] as number | string
    let vb: number | string = (b as Record<string, unknown>)[col] as number | string
    if (va == null) va = ''
    if (vb == null) vb = ''
    if (col === 'next_run' || col === 'last_run') {
      va = va ? new Date(va).getTime() : asc ? Infinity : -Infinity
      vb = vb ? new Date(vb).getTime() : asc ? Infinity : -Infinity
    } else {
      va = String(va).toLowerCase()
      vb = String(vb).toLowerCase()
    }
    const cmp = va < vb ? -1 : va > vb ? 1 : 0
    return asc ? cmp : -cmp
  })
}

// ── search filter ─────────────────────────────────────────

/**
 * case-insensitive filter across name / message|prompt /
 * payloadKind / sessionTarget|session_target / creation source /
 * expression|schedule. Empty query keeps everything (returns a copy).
 */
export function filterJobs<T extends RawJob>(list: T[], search: string): T[] {
  const q = search.toLowerCase()
  if (!q) return [...list]
  return list.filter(
    (j) =>
      (j.name || '').toLowerCase().includes(q) ||
      (j.message || j.prompt || '').toLowerCase().includes(q) ||
      (j.payloadKind || '').toLowerCase().includes(q) ||
      String(j.sessionTarget || j.session_target || '')
        .toLowerCase()
        .includes(q) ||
      jobCreatedFrom(j).toLowerCase().includes(q) ||
      (j.expression || j.schedule || '').toLowerCase().includes(q),
  )
}

// ── run-history row derivation ────────────────────────────

export interface RunRow {
  timeLabel: string
  status: string
  statusOk: boolean
  duration: string
  delivery: string
  reply: string
  /**
   * The preview text, shown in the expanded view until (or unless) the full
   * output arrives from cron.runOutput. Empty when there was no output.
   */
  replyFull: string
  /** Run id used to fetch the full output; empty for rows the server sent without one. */
  runId: string
  /** True when the server preview is only part of the stored output. */
  truncated: boolean
  sessionKey: string
  /**
   * Whether a chat transcript actually exists for this run. Script jobs never
   * create a session and isolated agent sessions are reaped, so the key alone
   * does not mean there is anything to open.
   */
  chatAvailable: boolean
}

/**
 * derive one run-history table row. deliveryStatus may be an
 * object ({channel, ws}) rendered as "ch: …, ws: …", a bare string, or absent.
 * `relTime` is injected so the pure helper stays clock/format-agnostic.
 */
export function runRow(run: RawRun, relTime: (ts: string | number) => string): RunRow {
  const ds = run.deliveryStatus ?? run.delivery_status
  const delivery =
    ds && typeof ds === 'object'
      ? `ch: ${(ds as Record<string, unknown>).channel ?? '-'}, ws: ${(ds as Record<string, unknown>).ws ?? '-'}`
      : ds != null
        ? String(ds)
        : '—'
  const status = run.status || 'unknown'
  const summary = run.summary ? String(run.summary) : ''
  // A script job's stdout *is* its result and is routinely multi-line, so the
  // cell keeps a flattened preview while the full text stays reachable.
  const preview = summary.split('\n').join(' ').trim()
  return {
    timeLabel: run.started_at != null ? relTime(run.started_at) : '—',
    status,
    // Held back for a subscription quota window: nothing ran, nothing failed.
    statusOk: status === 'ok' || status === 'deferred',
    duration: run.duration_ms != null ? run.duration_ms + 'ms' : '—',
    delivery,
    reply: preview ? preview.substring(0, 120) : '—',
    replyFull: summary,
    runId: run.id ? String(run.id) : '',
    truncated: Boolean(run.summaryTruncated),
    sessionKey: run.sessionKey ? String(run.sessionKey) : '',
    // Absent means an older gateway that cannot tell us — keep the previous
    // behaviour there rather than hiding the button everywhere.
    chatAvailable: run.chatAvailable !== false,
  }
}

// ── time / duration formatters ──────────────────────────

/** — coarse duration: s / m+s / h+m / d+h. */
export function formatDuration(ms: number): string {
  const s = Math.floor(ms / 1000)
  if (s < 60) return t('cron.durationSeconds', { seconds: s })
  const m = Math.floor(s / 60)
  if (m < 60) return t('cron.durationMinutes', { minutes: m, seconds: s % 60 })
  const h = Math.floor(m / 60)
  if (h < 24) return t('cron.durationHours', { hours: h, minutes: m % 60 })
  const d = Math.floor(h / 24)
  return t('cron.durationDays', { days: d, hours: h % 24 })
}

/** — signed countdown: "now" / "in <dur>" / "<dur> ago". */
export function humanCountdown(date: Date, now: number = Date.now()): string {
  const diff = date.getTime() - now
  if (diff < 0) return t('cron.countdownAgo', { duration: formatDuration(-diff) })
  if (diff < 1000) return t('cron.countdownNow')
  return t('cron.countdownIn', { duration: formatDuration(diff) })
}

/** — past-facing: "just now" / "<dur> ago" / "in <dur>". */
export function humanCountdownPast(date: Date, now: number = Date.now()): string {
  const diff = now - date.getTime()
  if (diff < 0) return t('cron.countdownIn', { duration: formatDuration(-diff) })
  if (diff < 1000) return t('cron.countdownJustNow')
  return t('cron.countdownAgo', { duration: formatDuration(diff) })
}

/** — friendly clock: today/tomorrow HH:MM else weekday date. */
export function humanTime(date: Date, now: number = Date.now()): string {
  const today = new Date(now)
  today.setHours(0, 0, 0, 0)
  const tomorrow = new Date(today.getTime() + 86400000)
  const dayAfter = new Date(today.getTime() + 2 * 86400000)
  const clock = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (date >= today && date < tomorrow) return t('cron.timeToday', { time: clock })
  if (date >= tomorrow && date < dayAfter) return t('cron.timeTomorrow', { time: clock })
  return (
    date.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) + ' ' + clock
  )
}

// ── cron expression parser ──────────────────────────────

export interface CronField {
  all: boolean
  set?: Set<number>
}

export interface ParsedCron {
  minute: CronField
  hour: CronField
  dom: CronField
  month: CronField
  dow: CronField
  raw: string
}

function toNum(
  token: string | null | undefined,
  names: Record<string, number> | undefined,
): number | null {
  if (token == null) return null
  const t = String(token).trim().toLowerCase()
  if (t === '') return null
  if (names && names[t] !== undefined) return names[t]
  const n = parseInt(t, 10)
  if (Number.isNaN(n)) return null
  return n
}

/**
 * parse one cron field (lists, ranges, steps, names), read the way the
 * scheduler's own parser does. A field whose `max` is 7 is the day of week:
 * Sunday is both 0 and 7 there, and the set holds it as 0.
 */
export function parseField(
  field: string,
  min: number,
  max: number,
  names?: Record<string, number>,
): CronField {
  if (field === '*' || field === '?') return { all: true }
  const out = new Set<number>()
  const isDow = max === 7
  field.split(',').forEach((part) => {
    let stepStr = '1'
    let core = part
    const slash = part.indexOf('/')
    if (slash >= 0) {
      core = part.slice(0, slash)
      stepStr = part.slice(slash + 1)
    }
    const step = Math.max(1, parseInt(stepStr, 10) || 1)
    let lo = min
    let hi = max
    if (core === '*' || core === '') {
      lo = min
      hi = max
    } else if (core.includes('-')) {
      const [a, b] = core.split('-')
      const na = toNum(a, names)
      const nb = toNum(b, names)
      lo = na as number
      hi = nb as number
      // "sat-sun": a range that ends on Sunday ends on 7.
      if (isDow && nb === 0 && na !== null && na > 0 && na < 7) hi = 7
    } else {
      const n = toNum(core, names)
      lo = hi = n as number
      if (slash >= 0 && n !== null) {
        // "5/15" has no end of its own: it steps on to the end of the field.
        hi = max
        if (isDow) {
          // Seven days, 0-6. Starting on the last one means the whole week.
          hi = 6
          if (n >= 6) lo = 0
        }
      }
    }
    if (lo === null || hi === null || lo > max || hi < min) return
    lo = Math.max(min, lo)
    hi = Math.min(max, hi)
    for (let v = lo; v <= hi; v += step) out.add(isDow && v === 7 ? 0 : v)
  })
  return { all: false, set: out }
}

/**
 * parse a 5-field cron expression; returns null on any
 * malformed input (wrong field count or a throwing field).
 */
export function parseCron(expr: string): ParsedCron | null {
  if (!expr) return null
  const parts = expr.trim().split(/\s+/)
  if (parts.length !== 5) return null
  const monthNames: Record<string, number> = {
    jan: 1,
    feb: 2,
    mar: 3,
    apr: 4,
    may: 5,
    jun: 6,
    jul: 7,
    aug: 8,
    sep: 9,
    oct: 10,
    nov: 11,
    dec: 12,
  }
  const dowNames: Record<string, number> = {
    sun: 0,
    mon: 1,
    tue: 2,
    wed: 3,
    thu: 4,
    fri: 5,
    sat: 6,
  }
  try {
    const minute = parseField(parts[0]!, 0, 59)
    const hour = parseField(parts[1]!, 0, 23)
    const dom = parseField(parts[2]!, 1, 31)
    const month = parseField(parts[3]!, 1, 12, monthNames)
    const dow = parseField(parts[4]!, 0, 7, dowNames)
    return { minute, hour, dom, month, dow, raw: expr }
  } catch {
    return null
  }
}

function matches(field: CronField, v: number): boolean {
  return field.all || field.set!.has(v)
}

/**
 * the next `count` fire times from `fromTs` (default now),
 * scanning minute-by-minute up to a year out. Vixie DOM/DOW semantics: when both
 * are restricted, match either.
 */
interface WallTime {
  minute: number
  hour: number
  dom: number
  month: number
  dow: number
}

function localWallTime(d: Date): WallTime {
  return {
    minute: d.getMinutes(),
    hour: d.getHours(),
    dom: d.getDate(),
    month: d.getMonth() + 1,
    dow: d.getDay(),
  }
}

/**
 * Wall time in an IANA zone, or null for a zone this browser does not know.
 * The zone's UTC offset is looked up once per hour of the scan.
 */
function zoneWallTime(timeZone: string): ((d: Date) => WallTime) | null {
  let format: Intl.DateTimeFormat
  try {
    format = new Intl.DateTimeFormat('en-US', {
      timeZone,
      hourCycle: 'h23',
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: 'numeric',
      minute: 'numeric',
    })
  } catch {
    return null
  }
  const offsets = new Map<number, number>()
  const offsetAt = (hourStart: number): number => {
    const parts: Record<string, number> = {}
    for (const part of format.formatToParts(new Date(hourStart))) {
      if (part.type !== 'literal') parts[part.type] = Number(part.value)
    }
    const wall = Date.UTC(
      parts.year!,
      parts.month! - 1,
      parts.day!,
      parts.hour! % 24,
      parts.minute!,
    )
    return wall - hourStart
  }
  return (d) => {
    const hourStart = Math.floor(d.getTime() / 3_600_000) * 3_600_000
    let offset = offsets.get(hourStart)
    if (offset === undefined) {
      offset = offsetAt(hourStart)
      offsets.set(hourStart, offset)
    }
    const z = new Date(d.getTime() + offset)
    return {
      minute: z.getUTCMinutes(),
      hour: z.getUTCHours(),
      dom: z.getUTCDate(),
      month: z.getUTCMonth() + 1,
      dow: z.getUTCDay(),
    }
  }
}

/**
 * The next `count` fire times of a cron expression. `timeZone` is the zone the
 * scheduler evaluates it in: an IANA name, or '' for UTC (the gateway's rule
 * for a job without one). Without it the browser's local time is used.
 */
export function nextRuns(
  parsed: ParsedCron | null,
  count: number,
  fromTs?: number,
  timeZone?: string,
): Date[] {
  if (!parsed) return []
  const wallTime = timeZone === undefined ? localWallTime : zoneWallTime(timeZone.trim() || 'UTC')
  if (!wallTime) return []
  const results: Date[] = []
  const now = fromTs ?? Date.now()
  // Minute steps on the absolute clock: the next whole minute after now.
  let t = Math.floor(now / 60_000) * 60_000 + 60_000
  const endLimit = now + 365 * 24 * 3600 * 1000
  while (results.length < count && t < endLimit) {
    const d = new Date(t)
    const { minute: m, hour: h, dom, month: mon, dow } = wallTime(d)
    const domAll = parsed.dom.all
    const dowAll = parsed.dow.all
    const dayOk =
      domAll && dowAll
        ? true
        : domAll
          ? matches(parsed.dow, dow)
          : dowAll
            ? matches(parsed.dom, dom)
            : matches(parsed.dom, dom) || matches(parsed.dow, dow)
    if (
      matches(parsed.minute, m) &&
      matches(parsed.hour, h) &&
      matches(parsed.month, mon) &&
      dayOk
    ) {
      results.push(d)
    }
    t += 60_000
  }
  return results
}

// ── cron humanizer ──────────────────────────────────────

function humanizeFieldList(field: CronField, allLabel: string, names?: string[]): string {
  if (field.all) return allLabel
  const arr = [...field.set!].sort((a, b) => a - b)
  if (arr.length === 0) return t('common.dash')
  const display = arr.map((v) => (names ? names[v]! : String(v).padStart(2, '0')))
  if (display.length === 1) return display[0]!
  if (display.length <= 4) return display.join(', ')
  return t('cron.explainMore', {
    shown: display.slice(0, 3).join(', '),
    count: display.length - 3,
  })
}

/**
 * a best-effort English description of a cron expression;
 * '' when it does not parse. Covers the common patterns (every minute, hourly
 * at :mm, daily/weekday/weekend/date/month at HH:MM, every N minutes) and falls
 * back to a "at minute …, hour …" phrasing.
 */
export function explainCron(expr: string): string {
  const p = parseCron(expr)
  if (!p) return ''
  const dowNames = [
    t('cron.dowSun'),
    t('cron.dowMon'),
    t('cron.dowTue'),
    t('cron.dowWed'),
    t('cron.dowThu'),
    t('cron.dowFri'),
    t('cron.dowSat'),
  ]
  const monNames = [
    '',
    t('cron.monJan'),
    t('cron.monFeb'),
    t('cron.monMar'),
    t('cron.monApr'),
    t('cron.monMay'),
    t('cron.monJun'),
    t('cron.monJul'),
    t('cron.monAug'),
    t('cron.monSep'),
    t('cron.monOct'),
    t('cron.monNov'),
    t('cron.monDec'),
  ]

  if (p.minute.all && p.hour.all) return t('cron.explainEveryMinute')
  if (!p.minute.all && p.minute.set!.size === 1 && p.hour.all) {
    const m = [...p.minute.set!][0]!
    return t('cron.explainEveryHourAt', { minute: String(m).padStart(2, '0') })
  }
  if (!p.minute.all && p.minute.set!.size === 1 && !p.hour.all && p.hour.set!.size === 1) {
    const m = [...p.minute.set!][0]!
    const h = [...p.hour.set!][0]!
    const time = `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
    if (p.dom.all && p.dow.all && p.month.all) return t('cron.explainEveryDayAt', { time })
    if (!p.dow.all && p.dom.all && p.month.all) {
      const days = [...p.dow.set!].sort((a, b) => a - b).map((v) => dowNames[v]!)
      // Compared against the resolved names so the shape check still holds in
      // any locale — dowNames is the same array these were mapped from.
      if (days.length === 5 && days[0] === dowNames[1] && days[4] === dowNames[5])
        return t('cron.explainWeekdaysAt', { time })
      if (days.length === 2 && days.includes(dowNames[6]!) && days.includes(dowNames[0]!))
        return t('cron.explainWeekendsAt', { time })
      return t('cron.explainDaysAt', { days: days.join(', '), time })
    }
    if (!p.dom.all && p.dow.all && p.month.all) {
      const days = [...p.dom.set!].sort((a, b) => a - b).join(', ')
      return t('cron.explainDayOfMonthAt', { days, time })
    }
    if (!p.dom.all && p.dow.all && !p.month.all) {
      const months = [...p.month.set!]
        .sort((a, b) => a - b)
        .map((v) => monNames[v]!)
        .join(', ')
      const days = [...p.dom.set!].sort((a, b) => a - b).join(', ')
      return t('cron.explainMonthsDaysAt', { months, days, time })
    }
  }
  if (!p.minute.all && p.minute.set!.size > 1 && p.hour.all) {
    const arr = [...p.minute.set!].sort((a, b) => a - b)
    const diffs = arr.slice(1).map((v, i) => v - arr[i]!)
    if (diffs.length && diffs.every((d) => d === diffs[0]) && arr[0]! % diffs[0]! === 0) {
      return t('cron.explainEveryNMinutes', { count: diffs[0]! })
    }
  }

  const minPart = humanizeFieldList(p.minute, t('cron.explainAllMinutes'))
  const hourPart = humanizeFieldList(p.hour, t('cron.explainAllHours'))
  return t('cron.explainFallback', { minute: minPart, hour: hourPart })
}

// ═══════════════════════════════════════════════════════════════════════════
// Create / Edit panel — pure form seeding, validation, and payload assembly
// ported 1:1 from cron.js (_openPanel ~927, _populateDeliveryFields 1083,
// _buildDeliveryFromForm 1114, _buildFailureDestinationFromForm 1154,
// _saveJob 1180, session-key helpers 1485-1520). RPC and rendering stay in the
// editors that use them; everything decision-shaped lives here and is
// unit-tested.
// ═══════════════════════════════════════════════════════════════════════════

export type ScheduleKind = 'cron' | 'every' | 'at'
export type PayloadKind = 'reminder' | 'agent_turn' | 'system_event' | 'script'
export type SessionTarget = 'main' | 'current' | 'isolated' | 'session'
export type DeliveryMode = '' | 'none' | 'announce' | 'webhook'
export type FailureDestMode = '' | 'channel' | 'webhook'

/** The editable shape of the create/edit panel — one field per legacy DOM id. */
export interface CronForm {
  name: string
  message: string
  enabled: boolean
  agentId: string
  payloadKind: PayloadKind
  /** File under ~/.agentos/scripts/ this job runs (the job itself, or a pre-run collector). */
  script: string
  /** Arguments for that script, as one shell-style line. */
  scriptArgs: string
  /** Working directory for the script (blank → the script's own directory). */
  workdir: string
  sessionTarget: SessionTarget
  targetSessionKey: string
  scheduleKind: ScheduleKind
  cron: string
  every: string
  at: string
  tz: string
  wakeMode: string
  /** The job's permission mode; `default` gives it none of its own. */
  permissionMode: PermissionChoice
  // delivery
  deliveryMode: DeliveryMode
  deliveryChannel: string
  deliveryTo: string
  deliveryAccount: string
  deliveryWebhookUrl: string
  deliveryWebhookToken: string
  deliveryBestEffort: boolean
  // failure destination
  fdMode: FailureDestMode
  fdChannel: string
  fdTo: string
  fdAccount: string
  fdWebhookUrl: string
  fdWebhookToken: string
}

/** A blank create form — matches _openPanel's new-job defaults. */
export const EMPTY_CRON_FORM: CronForm = {
  name: '',
  message: '',
  enabled: true,
  agentId: 'main',
  payloadKind: 'reminder',
  script: '',
  scriptArgs: '',
  workdir: '',
  sessionTarget: 'isolated',
  targetSessionKey: '',
  scheduleKind: 'cron',
  cron: '',
  every: '',
  at: '',
  tz: '',
  wakeMode: 'now',
  permissionMode: 'default',
  deliveryMode: '',
  deliveryChannel: '',
  deliveryTo: '',
  deliveryAccount: '',
  deliveryWebhookUrl: '',
  deliveryWebhookToken: '',
  deliveryBestEffort: false,
  fdMode: '',
  fdChannel: '',
  fdTo: '',
  fdAccount: '',
  fdWebhookUrl: '',
  fdWebhookToken: '',
}

// ── session-key helpers ─────────────────────────────────

/** — normalize a session key to its canonical agent:main form. */
export function canonicalSessionKey(key: string | null | undefined): string {
  const value = (key || '').trim()
  if (!value) return ''
  if (value === 'default' || value === 'webchat:default') return 'agent:main:webchat:default'
  if (value.startsWith('agent:default:'))
    return 'agent:main:' + value.slice('agent:default:'.length)
  if (value.startsWith('sess-')) return 'agent:main:webchat:' + value.slice('sess-'.length)
  return value
}

/** — resolve a job's bound session key across the field aliases. */
export function jobSessionKey(job: RawJob | null | undefined): string {
  if (!job) return ''
  return String(
    job.originSessionKey ||
      job.origin_session_key ||
      job.targetSessionKey ||
      job.target_session_key ||
      job.sessionKey ||
      job.session_key ||
      '',
  )
}

/**
 * the active chat session key: the URL `?session=` param
 * (canonicalized) wins, else the `agentos_active_session` localStorage value.
 * The raw inputs are injected so the helper stays pure/testable; the caller
 * (the web console's Automations page) reads them and passes them in.
 */
export function activeChatSessionKey(urlSession: string, storedSession: string): string {
  const fromUrl = canonicalSessionKey(urlSession)
  if (fromUrl) return fromUrl
  return canonicalSessionKey(storedSession)
}

// ── seed the form from a job (edit) or template (create) — ──

/**
 * build the initial form state. `job` non-null → edit seed;
 * else a create seed from `template` (optional) + the active session key.
 */
export function seedForm(
  job: RawJob | null,
  template: Partial<RawJob> | null,
  activeSessionKey: string,
): CronForm {
  const tpl = (template || {}) as Record<string, unknown>
  const str = (v: unknown): string => (v == null ? '' : String(v))

  const payloadKind = (
    job ? job.payloadKind || 'agent_turn' : (tpl.payloadKind as string) || 'reminder'
  ) as PayloadKind
  const scheduleKind = (
    job
      ? job.scheduleKind || job.schedule_kind || 'cron'
      : (tpl.scheduleKind as string) || (tpl.schedule_kind as string) || 'cron'
  ) as ScheduleKind
  const sessionTarget = (
    job
      ? job.sessionTarget || job.session_target || 'isolated'
      : (tpl.sessionTarget as string) || (payloadKind === 'system_event' ? 'main' : 'isolated')
  ) as SessionTarget

  const delivery = deliveryFormFromJob(job)

  return {
    name: job ? str(job.name) : str(tpl.name),
    message: job ? str(job.message || job.prompt) : str(tpl.message),
    enabled: job ? !!job.enabled : true,
    agentId: job ? str(job.agentId) || 'main' : str(tpl.agentId) || 'main',
    payloadKind,
    script: job ? str(job.script) : str(tpl.script),
    scriptArgs: joinScriptArgs(job ? job.scriptArgs : tpl.scriptArgs),
    workdir: job ? str(job.workdir) : str(tpl.workdir),
    sessionTarget,
    // A job in a named session may have been made from another chat (its
    // origin): the field is the session it runs in, not the one it came from.
    targetSessionKey: job
      ? (sessionTarget === 'session' && str(job.targetSessionKey || job.target_session_key)) ||
        jobSessionKey(job)
      : str(tpl.targetSessionKey) || activeSessionKey || '',
    scheduleKind,
    cron: job ? str(job.expression) : str(tpl.expression),
    every:
      scheduleKind === 'every'
        ? job
          ? str(job.scheduleRaw || job.schedule_raw)
          : str(tpl.every_seconds)
        : '',
    at: scheduleKind === 'at' ? (job ? str(job.scheduleRaw || job.schedule_raw) : str(tpl.at)) : '',
    tz: job ? str(job.tz) : str(tpl.tz),
    wakeMode: job ? str(job.wakeMode || job.wake_mode) || 'now' : str(tpl.wakeMode) || 'now',
    // Never seeded from a template: the mode is always a deliberate choice on
    // the job in front of you, not something a preset can hand you silently.
    permissionMode: jobPermissionMode(job) || 'default',
    ...delivery,
  }
}

/**
 * map a job's delivery block onto the delivery/failure-dest
 * form fields. 'none' from the wire is a real user choice; ''/null means
 * "inferred". Webhook tokens are never echoed back (always blank).
 */
export function deliveryFormFromJob(
  job: RawJob | null,
): Pick<
  CronForm,
  | 'deliveryMode'
  | 'deliveryChannel'
  | 'deliveryTo'
  | 'deliveryAccount'
  | 'deliveryWebhookUrl'
  | 'deliveryWebhookToken'
  | 'deliveryBestEffort'
  | 'fdMode'
  | 'fdChannel'
  | 'fdTo'
  | 'fdAccount'
  | 'fdWebhookUrl'
  | 'fdWebhookToken'
> {
  const d = (job && job.delivery) || {}
  const mode = String(d.mode || '').toLowerCase()
  const deliveryMode: DeliveryMode =
    mode === 'webhook'
      ? 'webhook'
      : mode === 'announce' || mode === 'channel'
        ? 'announce'
        : mode === 'none'
          ? 'none'
          : ''

  const fd = d.failureDestination || {}
  const fdModeRaw = String(fd.mode || '').toLowerCase()
  const fdMode: FailureDestMode =
    fdModeRaw === 'webhook'
      ? 'webhook'
      : fdModeRaw === 'channel' || fdModeRaw === 'announce'
        ? 'channel'
        : ''

  return {
    deliveryMode,
    deliveryChannel: String(d.channelName || ''),
    deliveryTo: String(d.to || d.channelId || ''),
    deliveryAccount: String(d.accountId || ''),
    deliveryWebhookUrl: String(d.webhookUrl || ''),
    deliveryWebhookToken: '',
    deliveryBestEffort: !!d.bestEffort,
    fdMode,
    fdChannel: String(fd.channelName || ''),
    fdTo: String(fd.to || fd.channelId || ''),
    fdAccount: String(fd.accountId || ''),
    fdWebhookUrl: String(fd.webhookUrl || ''),
    fdWebhookToken: '',
  }
}

// ── field-visibility derivations ─────────────────────────

/**
 * the session-target select's effective value + whether it is
 * locked, plus the message label, given the current payload kind and target.
 * system_event → locked 'main'; reminder → locked 'isolated'; agent_turn → user
 * choice, but a stale 'main' is coerced to current|isolated (main is not a valid
 * agent-turn target). Returns the resolved target + lock + message label; the
 * component uses these to render disabled state and conditional rows.
 */
/**
 * Render a job's stored argv back into the single line the form edits. Args
 * that are empty or hold whitespace, quotes or backslashes are quoted so the
 * round trip through the backend's shell-style split is lossless.
 */
export function joinScriptArgs(value: unknown): string {
  if (typeof value === 'string') return value
  if (!Array.isArray(value)) return ''
  return value
    .map((arg) => {
      const text = String(arg)
      return !text || /[\s"'\\]/.test(text) ? `"${text.replace(/["\\]/g, '\\$&')}"` : text
    })
    .join(' ')
}

/**
 * Mirror of the backend's script-path rule (scheduler/scripts.py): a script is
 * named by a path relative to ~/.agentos/scripts/, so absolute, home-relative,
 * and traversal paths are refused before the RPC round trip. Returns an error
 * string, or '' when the path is usable.
 */
export function validateScriptPath(raw: string): string {
  const script = (raw || '').trim()
  if (!script) return t('cron.scriptRequired')
  if (/^[/~\\]/.test(script) || /^[A-Za-z]:/.test(script)) {
    return t('cron.scriptMustBeRelative')
  }
  if (script.split(/[/\\]/).includes('..')) {
    return t('cron.scriptMustStayInside')
  }
  return ''
}

export interface TargetResolution {
  target: SessionTarget
  locked: boolean
  messageLabel: string
  showTargetSessionRow: boolean
}

export function resolveTarget(
  payloadKind: PayloadKind,
  rawTarget: SessionTarget,
  activeSessionKey: string,
): TargetResolution {
  if (payloadKind === 'system_event') {
    return {
      target: 'main',
      locked: true,
      messageLabel: t('cron.messageLabelEvent'),
      showTargetSessionRow: false,
    }
  }
  if (payloadKind === 'reminder') {
    return {
      target: 'isolated',
      locked: true,
      messageLabel: t('cron.messageLabelReminder'),
      showTargetSessionRow: false,
    }
  }
  if (payloadKind === 'script') {
    // The script is the job; there is no prompt and no session to continue.
    return {
      target: 'isolated',
      locked: true,
      messageLabel: t('cron.messageLabelNote'),
      showTargetSessionRow: false,
    }
  }
  // agent_turn — a stale 'main' becomes current (with a session key) or isolated.
  let target = rawTarget
  if (target === 'main') target = activeSessionKey ? 'current' : 'isolated'
  return {
    target,
    locked: false,
    messageLabel: t('cron.messageLabelTask'),
    showTargetSessionRow: target === 'current' || target === 'session',
  }
}

// ── delivery / failure-destination payload builders ─────

/** Discriminates a validation failure from "no delivery block" in the builders. */
export type DeliveryBuild =
  { ok: true; delivery: Record<string, unknown> | null } | { ok: false; error: string }

/**
 * assemble the failureDestination block. Returns null when
 * disabled, an error when a required field is missing, else the block.
 */
export function buildFailureDest(form: CronForm): DeliveryBuild {
  const mode = form.fdMode
  if (!mode) return { ok: true, delivery: null }
  if (mode === 'webhook') {
    const url = form.fdWebhookUrl.trim()
    if (!url) return { ok: false, error: t('cron.errFailureWebhookUrl') }
    const out: Record<string, unknown> = { mode: 'webhook', webhookUrl: url }
    const tok = form.fdWebhookToken.trim()
    if (tok) out.webhookToken = tok
    return { ok: true, delivery: out }
  }
  // channel mode
  const ch = form.fdChannel.trim()
  const to = form.fdTo.trim()
  const acct = form.fdAccount.trim()
  if (!ch) return { ok: false, error: t('cron.errFailureChannel') }
  const out: Record<string, unknown> = { mode: 'channel' }
  if (ch) out.channelName = ch
  if (to) out.to = to
  if (acct) out.accountId = acct
  return { ok: true, delivery: out }
}

/**
 * assemble the delivery block. Returns null when nothing is
 * set, an error when a required field is missing (webhook URL, or a nested
 * failure-dest error), else the delivery block (which may carry failureDestination).
 */
export function buildDelivery(form: CronForm): DeliveryBuild {
  const mode = form.deliveryMode
  const fdMode = form.fdMode
  const bestEffort = form.deliveryBestEffort
  if (!mode && !fdMode) return { ok: true, delivery: null }

  const fdResult = buildFailureDest(form)
  if (!fdResult.ok) return fdResult
  const fd = fdResult.delivery

  if (mode === 'none') {
    const out: Record<string, unknown> = { mode: 'none' }
    if (fd) out.failureDestination = fd
    return { ok: true, delivery: out }
  }
  if (mode === 'webhook') {
    const url = form.deliveryWebhookUrl.trim()
    if (!url) return { ok: false, error: t('cron.errWebhookUrl') }
    const out: Record<string, unknown> = { mode: 'webhook', webhookUrl: url }
    const tok = form.deliveryWebhookToken.trim()
    if (tok) out.webhookToken = tok
    if (bestEffort) out.bestEffort = true
    if (fd) out.failureDestination = fd
    return { ok: true, delivery: out }
  }
  if (mode === 'announce') {
    const out: Record<string, unknown> = { mode: 'announce' }
    const ch = form.deliveryChannel.trim()
    const to = form.deliveryTo.trim()
    const acct = form.deliveryAccount.trim()
    if (ch) out.channelName = ch
    if (to) out.to = to
    if (acct) out.accountId = acct
    if (bestEffort) out.bestEffort = true
    if (fd) out.failureDestination = fd
    return { ok: true, delivery: out }
  }
  // mode empty but fd set → standalone failure-destination patch.
  if (fd) return { ok: true, delivery: { failureDestination: fd } }
  return { ok: true, delivery: null }
}

// ── save payload assembly ───────────────────────────────

/** A save is either a validation error or a resolved {method, payload}. */
export type SaveBuild =
  | { ok: true; method: 'cron.create' | 'cron.update'; payload: Record<string, unknown> }
  | { ok: false; error: string }

/**
 * validate the form and assemble the cron.create/update
 * payload. `editingJob` non-null → cron.update (payload carries {id}). Every
 * legacy guard is preserved: name required; interval must be a positive
 * integer; ISO time required for 'at'; current/named session-key required;
 * delivery/failure-dest validation. `activeSessionKey` binds current/reminder
 * origins the way the legacy _activeChatSessionKey did.
 */
export function buildSavePayload(
  form: CronForm,
  editingJob: RawJob | null,
  activeSessionKey: string,
): SaveBuild {
  const name = form.name.trim()
  if (!name) return { ok: false, error: t('cron.errName') }

  const message = form.message.trim()
  const enabled = form.enabled
  const payloadKind = form.payloadKind
  const agentId = form.agentId.trim() || 'main'
  const sessionTarget: SessionTarget =
    payloadKind === 'system_event'
      ? 'main'
      : payloadKind === 'reminder' || payloadKind === 'script'
        ? 'isolated'
        : form.sessionTarget
  const targetSessionKey = form.targetSessionKey.trim()

  const payload: Record<string, unknown> = {
    name,
    enabled,
    payloadKind,
    agentId,
    sessionTarget,
    text: message,
  }

  // A script job's script IS the job; an agent turn may carry one as a pre-run
  // collector, where blank means "no collector". The keys are always sent for
  // both kinds — an omitted `script` on update means "keep what you had", so
  // clearing the field has to travel as an explicit empty string.
  if (payloadKind === 'script' || payloadKind === 'agent_turn') {
    if (payloadKind === 'script' || form.script.trim()) {
      const scriptError = validateScriptPath(form.script)
      if (scriptError) return { ok: false, error: scriptError }
    }
    payload.script = form.script.trim()
    payload.workdir = form.workdir.trim()
    payload.scriptArgs = form.scriptArgs.trim()
  }

  if (form.scheduleKind === 'cron') {
    payload.schedule = { kind: 'cron', expr: form.cron.trim() }
  } else if (form.scheduleKind === 'every') {
    const everySeconds = Number(form.every)
    if (!Number.isInteger(everySeconds) || everySeconds < 1) {
      return { ok: false, error: t('cron.errInterval') }
    }
    payload.schedule = { kind: 'every', every_seconds: everySeconds }
  } else if (form.scheduleKind === 'at') {
    const at = form.at.trim()
    if (!at) return { ok: false, error: 'ISO time is required' }
    payload.schedule = { kind: 'at', at }
  }

  // On edit the tz is always sent, empty included: an omitted tz means
  // "keep the old zone" to the gateway, so clearing a zone back to UTC
  // (the editors preview an empty tz as UTC) has to travel as an explicit
  // empty string. A create with no zone still omits it.
  const tz = form.tz.trim()
  if (tz || editingJob) {
    payload.tz = tz
    const sched = payload.schedule as { kind?: string } | undefined
    if (sched && sched.kind === 'cron') (sched as Record<string, unknown>).tz = tz
  }

  // An omitted wake mode is kept on edit too, so going back to "now" is sent.
  const wakeMode = form.wakeMode
  if (wakeMode && (wakeMode !== 'now' || editingJob)) payload.wakeMode = wakeMode

  const permissionMode = normalizePermissionMode(form.permissionMode) || 'default'
  if (permissionMode !== 'default' && payloadKind !== 'agent_turn') {
    return {
      ok: false,
      error: t('cron.errPermissionModeNeedsTurn'),
    }
  }
  // Always sent under its public name, so the choice is authoritative on edit:
  // the backend merges this one key and leaves any allow/deny list on the job
  // alone. `default` on a job that has a mode sets it back to your own (never
  // above Auto); on a job without one it changes nothing.
  payload.permissionMode = permissionMode

  const deliveryResult = buildDelivery(form)
  if (!deliveryResult.ok) return deliveryResult
  if (deliveryResult.delivery !== null) payload.delivery = deliveryResult.delivery
  // Left out, the block keeps what the job has: an alert switched off is said.
  else if (deliveryFormFromJob(editingJob).fdMode) payload.delivery = { failureDestination: null }

  if (sessionTarget === 'current') {
    const boundSessionKey = targetSessionKey || activeSessionKey || jobSessionKey(editingJob)
    if (!boundSessionKey) return { ok: false, error: t('cron.errCurrentSessionKey') }
    payload.sessionKey = boundSessionKey
    payload.targetSessionKey = boundSessionKey
    payload.originSessionKey = boundSessionKey
  }
  // A reminder goes to the chat it was made in. Editing one from another chat
  // must not move it; only a job without a chat that becomes one takes this one.
  const keepsChat =
    !!editingJob &&
    ((editingJob.payloadKind || editingJob.payload_kind) === 'reminder' ||
      !!(editingJob.originSessionKey || editingJob.origin_session_key))
  if (payloadKind === 'reminder' && activeSessionKey && !keepsChat) {
    payload.originSessionKey = activeSessionKey
  }
  if (sessionTarget === 'session') {
    if (!targetSessionKey) return { ok: false, error: t('cron.errNamedSessionKey') }
    payload.targetSessionKey = targetSessionKey
  }

  const isEdit = !!editingJob
  if (isEdit) payload.id = editingJob!.id

  return { ok: true, method: isEdit ? 'cron.update' : 'cron.create', payload }
}
