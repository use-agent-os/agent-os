import type { WsRpcClient } from '@/lib/ws-rpc'
import type { ModelGrid } from '@/views/usage/logic'
import { onSessionsChanged } from '@/web/shell/session-data'

// `usage.daily`: usage summed per day from the gateway's per-call records,
// with days cut at the browser's local midnight. Usage from before the first
// record (an upgrade from a gateway without them) has no time of its own, so
// it is reported as not recorded rather than spread over days.

export interface DailySums {
  inputTokens: number
  outputTokens: number
  cacheReadTokens: number
  cacheWriteTokens: number
  totalTokens: number
  costUsd: number
  modelCalls: number
}

export interface DailyDay extends DailySums {
  date: string
  /** Calls were made on this day that could not be recorded (absent from an older gateway). */
  missedCalls?: boolean
}

export interface DailyModel extends DailySums {
  model: string
  provider: string
  sessions: number
}

export interface DailyAgent extends DailySums {
  /** The agent the calls ran under; `''` for usage recorded with no agent id. */
  agentId: string
  sessions: number
}

export interface DailyUsage {
  /** False when the gateway keeps no per-call records (in-memory store). */
  recording: boolean
  timeZone: string
  startDate: string
  endDate: string
  days: DailyDay[]
  models: DailyModel[]
  /** The same window split by agent, costliest first (absent from an older gateway). */
  agents?: DailyAgent[]
  totals: (DailySums & { sessions: number }) | null
  /** When the first record was written (epoch ms), or null before any. */
  recordedSince: number | null
  /** Local midnight of `startDate`, epoch ms. */
  rangeStartMs?: number
}

export interface DailyParams {
  startDate: string
  endDate: string
  timeZone: string
  /** Now's offset east of UTC, used where the gateway cannot resolve `timeZone`. */
  utcOffsetMinutes: number
}

/** The browser's IANA time zone, or UTC when it does not say. */
export function localTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

/** `YYYY-MM-DD` of a moment in the browser's local calendar. */
export function localIsoDate(ms: number): string {
  const d = new Date(ms)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** The last `days` local days, today included. */
export function dailyParams(days: number, now: number = Date.now()): DailyParams {
  const end = new Date(now)
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - (days - 1))
  return {
    startDate: localIsoDate(start.getTime()),
    endDate: localIsoDate(now),
    timeZone: localTimeZone(),
    utcOffsetMinutes: -end.getTimezoneOffset(),
  }
}

function isMethodNotFound(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    (error as { code?: unknown }).code === 'METHOD_NOT_FOUND'
  )
}

/** `usage.daily`, or null from a gateway that predates it. */
export async function fetchDailyUsage(
  rpc: { call<T>(method: string, params?: Record<string, unknown>): Promise<T> },
  params: DailyParams,
): Promise<DailyUsage | null> {
  try {
    return await rpc.call<DailyUsage>('usage.daily', { ...params })
  } catch (error) {
    if (isMethodNotFound(error)) return null
    throw error
  }
}

/**
 * How much of the range the records cover: all of it; only from `since` on
 * (records began inside the range, so earlier usage in it is not counted);
 * or none (no records yet, or the gateway keeps none).
 */
export type DailyCoverage = { kind: 'full' } | { kind: 'partial'; since: number } | { kind: 'none' }

export function dailyCoverage(daily: DailyUsage): DailyCoverage {
  if (!daily.recording || daily.recordedSince == null) return { kind: 'none' }
  const start = daily.rangeStartMs ?? Date.parse(`${daily.startDate}T00:00:00`)
  if (daily.recordedSince > start) return { kind: 'partial', since: daily.recordedSince }
  return { kind: 'full' }
}

/**
 * Whether nothing on a day of the range was recorded: it ends before the first
 * record, or none of the calls made on it could be recorded.
 */
export function dayUnrecorded(
  day: Pick<DailyDay, 'date' | 'modelCalls' | 'missedCalls'>,
  coverage: DailyCoverage,
): boolean {
  if (coverage.kind === 'none') return true
  if (day.missedCalls && day.modelCalls === 0) return true
  if (coverage.kind === 'full') return false
  return day.date < localIsoDate(coverage.since)
}

/** Whether a day has figures that leave out calls made on it: they are too low. */
export function dayIncomplete(day: Pick<DailyDay, 'modelCalls' | 'missedCalls'>): boolean {
  return !!day.missedCalls && day.modelCalls > 0
}

/** On how many days of the range calls were lost: with any, its totals are too low. */
export function missedDays(daily: DailyUsage): number {
  return daily.days.filter((day) => day.missedCalls).length
}

/** The Usage page's by-model grid, from the range's per-model sums. */
export function dailyModelGrid(models: readonly DailyModel[]): ModelGrid {
  const totalCost = models.reduce((sum, m) => sum + m.costUsd, 0)
  return {
    totalCost,
    models: [...models]
      .sort((a, b) => b.costUsd - a.costUsd || b.totalTokens - a.totalTokens)
      .map((m) => {
        const model = m.model || 'unknown'
        return {
          model,
          // As the per-session grid does: the model id's own prefix.
          provider: model.split('/')[0] ?? '',
          name: model.split('/').slice(1).join('/') || model,
          inputTokens: m.inputTokens,
          outputTokens: m.outputTokens,
          cacheReadTokens: m.cacheReadTokens,
          cacheWriteTokens: m.cacheWriteTokens,
          costUsd: m.costUsd,
          sessions: m.sessions,
          totalTokens: m.inputTokens + m.outputTokens,
          sharePct: totalCost > 0 ? (m.costUsd / totalCost) * 100 : 0,
        }
      }),
  }
}

/**
 * The least time between two refreshes the live listener starts. A session
 * changing (a turn ending, a run starting or stopping) is when its usage
 * moves; the Usage queries are heavier than the session list, so a busy
 * gateway refreshes them at most this often, and the 60 s poll stays the
 * fallback for a connection that misses the events.
 */
export const USAGE_LIVE_THROTTLE_MS = 5_000

/**
 * Run `run` when sessions change, at most once per `throttleMs`: the first
 * change runs it at once, and the changes inside the next window collapse
 * into one trailing run when it closes. Built on `onSessionsChanged`, which
 * already folds a burst of events into one. Returns the unsubscribe, which
 * also drops a pending run.
 */
export function onUsageChanged(
  rpc: WsRpcClient,
  run: () => void,
  throttleMs: number = USAGE_LIVE_THROTTLE_MS,
): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined
  let pending = false
  const tick = () => {
    timer = pending ? setTimeout(tick, throttleMs) : undefined
    if (pending) run()
    pending = false
  }
  const off = onSessionsChanged(rpc, () => {
    pending = true
    if (!timer) tick()
  })
  return () => {
    off()
    clearTimeout(timer)
  }
}
