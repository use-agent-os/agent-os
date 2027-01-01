import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowUp,
  BarChart3,
  ChevronDown,
  Download,
  Info,
  MessageSquarePlus,
  RefreshCw,
} from 'lucide-react'
import {
  Fragment,
  useEffect,
  useId,
  useMemo,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react'
import { Link } from 'react-router'
import { useRpc } from '@/app/providers'
import { formatNumber, t, tPlural } from '@/i18n'
import '@/i18n/en/webPagesOverview'
import { blockedBecause, gate, requireConnection } from '@/lib/disabled-reason'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { retainSessionsSubscription } from '@/lib/session-panel/use-session-children'
import { cn } from '@/lib/utils'
import {
  buildCsv,
  chartRows,
  costSourceBadge,
  csvFilename,
  formatCost,
  formatRelTime,
  hasModelExpand,
  modelBreakdownGrid,
  modelDisplayLabel,
  normalizeRange,
  rangeHiddenHint,
  rowVal,
  sessionExpandRows,
  sessionTimestamp,
  sortSessions,
  usageMetrics,
  visibleSessions,
  type ChartMode,
  type CostSourceBadge,
  type ModelGrid,
  type SortColumn,
  type UsageMetrics,
  type UsageRange,
  type UsageRow,
} from '@/views/usage/logic'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { PageHeader } from '@/web/components/ui/page-header'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import {
  EmptyState,
  ErrorState,
  LoadingRegion,
  Skeleton,
  StaleBadge,
} from '@/web/components/ui/states'
import { useCountUp } from '@/web/components/ui/use-count-up'
import { PAGE_CLASS } from '@/web/features/home/overview-ui'
import { useDocumentVisible } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { Unfold } from '@/web/motion/Fold'
import { LONG_TABLE } from '@/web/motion/presets'
import { Steady } from '@/web/motion/Steady'
import '@/web/styles/page-usage.css'
import { QuotaCard } from '@/views/usage/QuotaCard'
import {
  agentSessionsPath,
  dailyAgentGrid,
  sessionAgentGrid,
  sortAgents,
  UNATTRIBUTED_AGENT,
  type AgentGrid,
  type AgentSortColumn,
} from './agents'
import { Bar, Donut, seriesAt, Swatch } from './charts'
import {
  dailyCoverage,
  dailyModelGrid,
  dailyParams,
  dayIncomplete,
  dayUnrecorded,
  fetchDailyUsage,
  missedDays,
  onUsageChanged,
  type DailyCoverage,
  type DailyUsage,
} from './daily'

// Usage, as an analytics view over `usage.status` for the sessions active in
// a range (each row is a session's lifetime total, so the range selects
// sessions): one lead figure (spend) with the range beside it and the token
// mix as one stacked bar; the top sessions as bars by tokens or cost beside
// the spend by model as a ring and a ranked list; then a sortable sessions
// table whose multi-model rows expand into their per-model breakdown, and CSV
// export of the rows in range. For a dated range the lead, the model split
// and a spend-by-day chart come from `usage.daily` instead (the gateway's
// per-call records, summed per local day), so they count only usage inside
// the range; days before the first record are shown as not recorded. A
// "By agent" panel splits the spend per agent the same way (per-call records
// for a dated range, the sessions' lifetime totals for All time). Refreshes
// when sessions change (a turn ends, a run starts or stops), at most every
// 5 s, and polls every 60 s as a fallback while the tab is visible; a failed
// refresh keeps the loaded figures under its error notice.

const USAGE_QUERY_KEY = ['usage', 'status'] as const
const DAILY_QUERY_KEY = ['usage', 'daily'] as const
const USAGE_POLL_MS = 60_000
const RANGE_KEY = 'agentos-usage-range'
const RANGES: readonly UsageRange[] = ['all', '7', '14', '30']

interface UsageStatus {
  sessions?: UsageRow[]
}

interface Column {
  key: SortColumn | 'cache_read_tokens' | 'cache_write_tokens' | 'cost_source'
  sortable: boolean
  numeric?: boolean
}

const COLUMNS: readonly Column[] = [
  { key: 'session', sortable: true },
  { key: 'updated_at', sortable: true },
  { key: 'input_tokens', sortable: true, numeric: true },
  { key: 'output_tokens', sortable: true, numeric: true },
  { key: 'cache_read_tokens', sortable: false, numeric: true },
  { key: 'cache_write_tokens', sortable: false, numeric: true },
  { key: 'cost_usd', sortable: true, numeric: true },
  { key: 'cost_source', sortable: false },
  { key: 'model', sortable: true },
]

function columnLabel(key: Column['key']): string {
  switch (key) {
    case 'session':
      return t('webPagesOverview.usageColSession')
    case 'updated_at':
      return t('webPagesOverview.usageColModified')
    case 'input_tokens':
      return t('webPagesOverview.usageColInput')
    case 'output_tokens':
      return t('webPagesOverview.usageColOutput')
    case 'cache_read_tokens':
      return t('webPagesOverview.usageColCacheRead')
    case 'cache_write_tokens':
      return t('webPagesOverview.usageColCacheWrite')
    case 'cost_usd':
      return t('webPagesOverview.usageColCost')
    case 'cost_source':
      return t('webPagesOverview.usageColSource')
    default:
      return t('webPagesOverview.usageColModel')
  }
}

function rangeLabel(range: UsageRange): string {
  return range === 'all'
    ? t('webPagesOverview.usageRangeAll')
    : t('webPagesOverview.usageRangeDays', { days: Number(range) })
}

/** The range as a segment label: "Last 7 days", shortened to "7 days" on a phone. */
function rangeOption(range: UsageRange): ReactNode {
  if (range === 'all') return rangeLabel(range)
  return (
    <>
      <span className="max-sm:hidden">{rangeLabel(range)}</span>
      <span className="sm:hidden">
        {t('webPagesOverview.usageRangeDaysShort', { days: Number(range) })}
      </span>
    </>
  )
}

function readRange(): UsageRange {
  try {
    return normalizeRange(localStorage.getItem(RANGE_KEY))
  } catch {
    return '7'
  }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

function rowKey(row: UsageRow): string {
  return String(rowVal(row as Record<string, unknown>, 'session', 'sessionKey', 'key') ?? '')
}

function rowNumber(row: UsageRow, ...keys: string[]): string {
  const value = rowVal(row as Record<string, unknown>, ...keys)
  return value == null || value === '' ? '—' : formatNumber(Number(value))
}

const SOURCE_TONE = {
  provider_billed: 'ok',
  provider_billed_prorated: 'ok',
  agentos_estimate: 'info',
  mixed: 'warn',
  unavailable: 'danger',
} as const

/**
 * Where the Spend figure's cost comes from, as a sentence per source:
 * "Estimated for 3 sessions · Actual for 1 session". Sessions with no cost
 * source recorded are left out; null when no session has one.
 */
function spendSourceHint(rows: UsageRow[]): string | null {
  const counts = new Map<string, number>()
  for (const row of rows) {
    const badge = costSourceBadge(row as Record<string, unknown>)
    if (badge.cls === 'none' && !badge.ephemeral) continue
    counts.set(badge.label, (counts.get(badge.label) ?? 0) + 1)
  }
  if (counts.size === 0) return null
  return [...counts]
    .map(([label, count]) => tPlural('webPagesOverview.usageSpendSource', count, { label }))
    .join(' · ')
}

function SourceBadge({ badge }: { badge: CostSourceBadge }) {
  const tone = badge.ephemeral
    ? 'neutral'
    : (SOURCE_TONE[badge.cls as keyof typeof SOURCE_TONE] ?? 'neutral')
  return (
    <Badge
      tone={tone}
      variant={badge.ephemeral ? 'outline' : 'soft'}
      title={badge.tooltip}
      className={badge.ephemeral ? 'border-dashed' : undefined}
    >
      {badge.label}
    </Badge>
  )
}

/** The per-model breakdown of a session that used more than one model. */
function ModelBreakdown({ row }: { row: UsageRow }) {
  const data = sessionExpandRows(row)
  return (
    <div className="flex flex-col gap-2 border-t border-border bg-well px-4 py-3">
      <p className="text-small text-text-muted">
        {tPlural('webPagesOverview.usageBreakdownModels', data.count, {
          tokens: formatNumber(data.totalTokens),
          cost: formatCost(data.totalCost),
        })}
      </p>
      {data.anyProrated ? (
        <p role="note" className="text-small text-warn">
          {t('webPagesOverview.usageBreakdownProrated')}
        </p>
      ) : null}
      <ul role="list" className="flex flex-col gap-1.5">
        {data.rows.map((m, i) => (
          <li key={`${m.model}:${i}`} className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="min-w-40 font-mono text-small" title={m.model}>
              {m.provider ? <span className="text-text-muted">{m.provider}/</span> : null}
              {m.name}
            </span>
            <span className="flex items-center gap-2">
              <Bar className="h-1.5 w-20" segments={[{ pct: m.sharePct, series: 's1' }]} />
              <span className="text-small tabular-nums">
                {t('webPagesOverview.usageShare', { share: m.sharePct.toFixed(1) })}
              </span>
            </span>
            <span className="text-small tabular-nums">
              {t('webPagesOverview.usageTokens', { tokens: m.tokens })}
            </span>
            <span className="text-small tabular-nums">{formatCost(m.cost)}</span>
            <SourceBadge badge={m.badge} />
          </li>
        ))}
      </ul>
    </div>
  )
}

// Cells carry data-col (the layout hooks in page-usage.css) and, for the
// narrow card layout, data-label (the column name shown above the value).
const CELL = 'px-2 py-2.5 first:pl-box last:pr-box'

const COL_ID: Record<Column['key'], string> = {
  session: 'session',
  updated_at: 'updated',
  input_tokens: 'input',
  output_tokens: 'output',
  cache_read_tokens: 'cache',
  cache_write_tokens: 'cache',
  cost_usd: 'cost',
  cost_source: 'source',
  model: 'model',
}

/** The layout hooks of one cell (see `.us-table` in page-usage.css). */
function cellProps(key: Column['key']) {
  return { 'data-col': COL_ID[key], 'data-label': columnLabel(key) }
}

function SessionsTable({ rows }: { rows: UsageRow[] }) {
  const [sortCol, setSortCol] = useState<SortColumn>('updated_at')
  const [sortAsc, setSortAsc] = useState(false)
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set())
  const sorted = useMemo(() => sortSessions(rows, sortCol, sortAsc), [rows, sortCol, sortAsc])

  const sortBy = (col: SortColumn) => {
    if (col === sortCol) setSortAsc((asc) => !asc)
    else {
      setSortCol(col)
      setSortAsc(false)
    }
  }
  const toggle = (key: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })

  return (
    <div className="us-table-wrap">
      {/* Scrolls on its own, so the header can stick while the rows move.
          The columns fit the card at desktop widths; a narrower card drops
          the cache columns, and a phone-width one turns rows into cards. */}
      <div className="scroll-contained relative max-h-[36rem] overflow-auto">
        <table className="us-table">
          <caption className="sr-only">{t('webPagesOverview.usageTable')}</caption>
          <thead className="text-small text-text-muted">
            <tr>
              {COLUMNS.map((col) => {
                const active = col.key === sortCol
                return (
                  <th
                    key={col.key}
                    scope="col"
                    data-col={COL_ID[col.key]}
                    data-sortable={col.sortable || undefined}
                    aria-sort={
                      col.sortable && active ? (sortAsc ? 'ascending' : 'descending') : undefined
                    }
                    className={cn(
                      'px-2 py-2 font-medium whitespace-nowrap first:pl-box last:pr-box',
                      col.numeric && 'text-right',
                    )}
                  >
                    {col.sortable ? (
                      <button
                        type="button"
                        className={cn(
                          'group target -mx-1 inline-flex items-center gap-1 rounded-sm px-1 transition-colors duration-[var(--duration-fast)] hover:text-text',
                          col.numeric && 'flex-row-reverse',
                          active && 'text-text',
                        )}
                        onClick={() => sortBy(col.key as SortColumn)}
                      >
                        {columnLabel(col.key)}
                        <ArrowUp
                          aria-hidden
                          className={cn(
                            'us-sort size-3.5',
                            active
                              ? 'text-accent opacity-100'
                              : 'opacity-0 group-hover:opacity-50 group-focus-visible:opacity-50',
                            (!active || !sortAsc) && 'rotate-180',
                          )}
                        />
                      </button>
                    ) : (
                      columnLabel(col.key)
                    )}
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody>
            {sorted.map((row, index) => {
              const key = rowKey(row)
              const ts = sessionTimestamp(row)
              const open = expanded.has(key)
              const canExpand = hasModelExpand(row)
              return (
                <Fragment key={key || `row-${index}`}>
                  <tr
                    className={cn(
                      'border-t border-border transition-colors duration-[var(--duration-fast)] first:border-t-0 hover:bg-well',
                      open && 'bg-well',
                    )}
                  >
                    <td className={CELL} {...cellProps('session')}>
                      {key ? (
                        <Link
                          to={sessionKeyToPath(key)}
                          title={t('webPagesOverview.usageOpenSession', { session: key })}
                          className="target flex items-center font-mono text-small text-accent underline-offset-2 hover:underline"
                        >
                          <KeyLabel value={key} />
                        </Link>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td
                      className={cn(CELL, 'whitespace-nowrap text-text-muted')}
                      {...cellProps('updated_at')}
                    >
                      {ts != null ? formatRelTime(ts) : '—'}
                    </td>
                    <td
                      className={cn(CELL, 'text-right tabular-nums')}
                      {...cellProps('input_tokens')}
                    >
                      {rowNumber(row, 'input_tokens', 'inputTokens')}
                    </td>
                    <td
                      className={cn(CELL, 'text-right tabular-nums')}
                      {...cellProps('output_tokens')}
                    >
                      {rowNumber(row, 'output_tokens', 'outputTokens')}
                    </td>
                    <td
                      className={cn(CELL, 'text-right text-text-muted tabular-nums')}
                      {...cellProps('cache_read_tokens')}
                    >
                      {rowNumber(row, 'cache_read_tokens', 'cacheReadTokens')}
                    </td>
                    <td
                      className={cn(CELL, 'text-right text-text-muted tabular-nums')}
                      {...cellProps('cache_write_tokens')}
                    >
                      {rowNumber(row, 'cache_write_tokens', 'cacheWriteTokens')}
                    </td>
                    <td
                      className={cn(CELL, 'text-right font-medium tabular-nums')}
                      {...cellProps('cost_usd')}
                    >
                      {formatCost(
                        Number(rowVal(row as Record<string, unknown>, 'cost_usd', 'costUsd') ?? 0),
                      )}
                    </td>
                    <td className={CELL} {...cellProps('cost_source')}>
                      <SourceBadge badge={costSourceBadge(row as Record<string, unknown>)} />
                    </td>
                    <td className={CELL} {...cellProps('model')}>
                      {canExpand ? (
                        <button
                          type="button"
                          aria-expanded={open}
                          title={modelDisplayLabel(row)}
                          onClick={() => toggle(key)}
                          className="press btn-ghost target -mx-2 inline-flex max-w-full items-center gap-1 rounded-full px-2 text-small"
                        >
                          <span className="truncate">{modelDisplayLabel(row)}</span>
                          <ChevronDown
                            className={cn(
                              'size-3.5 text-text-muted transition-transform duration-[var(--duration-base)] ease-[var(--ease-out)]',
                              open && 'rotate-180',
                            )}
                            aria-hidden
                          />
                        </button>
                      ) : (
                        <span
                          title={modelDisplayLabel(row)}
                          className="block truncate font-mono text-small"
                        >
                          {modelDisplayLabel(row)}
                        </span>
                      )}
                    </td>
                  </tr>
                  <Unfold
                    open={canExpand && open}
                    around={(fold) => (
                      <tr data-breakdown>
                        <td colSpan={COLUMNS.length} className="p-0">
                          {fold}
                        </td>
                      </tr>
                    )}
                  >
                    <ModelBreakdown row={row} />
                  </Unfold>
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

const CHART_MODES: readonly ChartMode[] = ['tokens', 'cost']

/** The colour key of the chart: what each fill colour stands for. */
function ChartLegend({ mode }: { mode: ChartMode }) {
  const item = (series: 's1' | 's2', label: string) => (
    <span className="inline-flex items-center gap-1.5">
      <Swatch series={series} />
      {label}
    </span>
  )
  return (
    <p className="flex items-center gap-4 text-small text-text-muted" aria-hidden>
      {mode === 'tokens' ? (
        <>
          {item('s1', t('webPagesOverview.usageChartInput'))}
          {item('s2', t('webPagesOverview.usageChartOutput'))}
        </>
      ) : (
        item('s1', t('webPagesOverview.usageChartCost'))
      )}
    </p>
  )
}

/**
 * A session key cut in the middle: keys share a long prefix
 * (`agent:main:webchat:`) and differ at the end, so the head truncates and
 * the tail always shows. Both halves are text, so the accessible name and
 * copy-paste are the whole key.
 */
function KeyLabel({ value }: { value: string }) {
  const cut = Math.max(0, value.length - 10)
  return (
    <>
      <span className="min-w-0 truncate">{value.slice(0, cut)}</span>
      <span className="shrink-0 whitespace-pre">{value.slice(cut)}</span>
    </>
  )
}

/** The sessions with the most usage in range, as bars, by tokens or by cost. */
function TopSessionsChart({ rows }: { rows: UsageRow[] }) {
  const [mode, setMode] = useState<ChartMode>('tokens')
  const chart = useMemo(() => chartRows(rows, mode), [rows, mode])
  if (chart.poolSize === 0) return null
  return (
    <section aria-labelledby="usage-chart-title" className="us-panel us-top">
      <header className="flex flex-wrap items-start gap-x-4 gap-y-3">
        <div className="min-w-0 flex-1">
          <h2 id="usage-chart-title" className="text-section">
            {t('webPagesOverview.usageChartTitle')}
          </h2>
          <p className="mt-0.5 text-small text-text-muted">
            {t('webPagesOverview.usageChartShown', { shown: chart.shown, total: chart.poolSize })}
          </p>
        </div>
        <SegmentedControl
          kind="toggle"
          size="sm"
          aria-label={t('webPagesOverview.usageChartMeasure')}
          value={mode}
          onChange={setMode}
          options={CHART_MODES.map((value) => ({
            value,
            label:
              value === 'tokens'
                ? t('webPagesOverview.usageChartTokens')
                : t('webPagesOverview.usageChartCost'),
          }))}
        />
      </header>
      <ChartLegend mode={mode} />
      <ol role="list" className="us-bars">
        {chart.bars.map((bar, i) => (
          <li
            key={bar.key}
            aria-label={t('webPagesOverview.usageChartBar', {
              session: bar.key,
              value: bar.valueLabel,
            })}
            className="us-bar-row"
          >
            <Link
              to={sessionKeyToPath(bar.key)}
              title={bar.key}
              className="target inline-flex min-w-0 items-center font-mono text-small text-text underline-offset-2 transition-colors duration-[var(--duration-fast)] hover:text-accent hover:underline"
            >
              <KeyLabel value={bar.key} />
            </Link>
            <span className="text-right text-small font-medium tabular-nums">{bar.valueLabel}</span>
            <Bar
              index={i}
              className="col-span-2 h-2"
              segments={[
                { pct: bar.inputPct, series: 's1' },
                { pct: bar.outputPct, series: 's2' },
              ]}
            />
          </li>
        ))}
      </ol>
    </section>
  )
}

/** A figure that counts up on arrival and on change. */
function Counted({ value, format }: { value: number; format: (n: number) => string }) {
  return <>{format(useCountUp(value))}</>
}

/**
 * Spend summed per model, as a ring and a ranked list: across the sessions in
 * range, or (from per-call records) across the usage inside it.
 */
function ModelsPanel({ grid }: { grid: ModelGrid }) {
  if (grid.models.length === 0) return null
  const top = grid.models[0]!
  return (
    <section aria-labelledby="usage-models-title" className="us-panel us-models">
      <header>
        <h2 id="usage-models-title" className="text-section">
          {t('webPagesOverview.usageModelsTitle')}
        </h2>
        <p className="mt-0.5 text-small text-text-muted">{t('webPagesOverview.usageModelsHint')}</p>
      </header>
      <div className="us-models-body">
        <Donut shares={grid.models.map((m, i) => ({ pct: m.sharePct, series: seriesAt(i) }))}>
          <span className="text-section tabular-nums">
            {grid.totalCost > 0 ? `${Math.round(top.sharePct)}%` : '—'}
          </span>
          <span className="max-w-[5.5rem] truncate text-small text-text-muted" title={top.model}>
            {top.name}
          </span>
        </Donut>
        <ol role="list" className="us-models-list">
          {grid.models.map((m, i) => (
            <li key={m.model} aria-label={m.model} className="us-model">
              <span className="flex min-w-0 items-center gap-2">
                <Swatch series={seriesAt(i)} />
                <span className="min-w-0 truncate font-mono text-small" title={m.model}>
                  {m.provider && m.name !== m.model ? (
                    <span className="text-text-muted">{m.provider}/</span>
                  ) : null}
                  {m.name}
                </span>
                <span className="ml-auto shrink-0 font-medium tabular-nums">
                  <Counted value={m.costUsd} format={formatCost} />
                </span>
              </span>
              <Bar
                index={i}
                className="h-1"
                segments={[{ pct: m.sharePct, series: seriesAt(i) }]}
              />
              <span className="flex flex-wrap gap-x-2 text-small text-text-muted tabular-nums">
                <span>{t('webPagesOverview.usageShare', { share: m.sharePct.toFixed(1) })}</span>
                <span aria-hidden>·</span>
                <span>{tPlural('webPagesOverview.usageModelSessions', m.sessions)}</span>
                <span aria-hidden>·</span>
                <span>
                  {t('webPagesOverview.usageTokens', { tokens: formatNumber(m.totalTokens) })}
                </span>
              </span>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}

const AGENT_COLUMNS: readonly { key: AgentSortColumn; numeric: boolean; narrow: boolean }[] = [
  { key: 'agent', numeric: false, narrow: true },
  { key: 'tokens', numeric: true, narrow: false },
  { key: 'sessions', numeric: true, narrow: false },
  { key: 'cost', numeric: true, narrow: true },
]

function agentColumnLabel(key: AgentSortColumn): string {
  switch (key) {
    case 'agent':
      return t('webPagesOverview.usageAgentsColAgent')
    case 'tokens':
      return t('webPagesOverview.usageAgentsColTokens')
    case 'sessions':
      return t('webPagesOverview.usageAgentsColSessions')
    default:
      return t('webPagesOverview.usageAgentsColCost')
  }
}

function agentName(agentId: string): string {
  return agentId === UNATTRIBUTED_AGENT ? t('webPagesOverview.usageAgentUnattributed') : agentId
}

/** The rows of the by-agent table, sortable by any column (spend, highest first, by default). */
function AgentsTable({ grid }: { grid: AgentGrid }) {
  const [sortCol, setSortCol] = useState<AgentSortColumn>('cost')
  const [sortAsc, setSortAsc] = useState(false)
  const rows = useMemo(() => sortAgents(grid.agents, sortCol, sortAsc), [grid, sortCol, sortAsc])
  // An agent keeps its colour whichever column sorts the rows: the colour
  // follows its place in the grid (costliest first), not the row it is on.
  const seriesOf = useMemo(
    () => new Map(grid.agents.map((a, index) => [a.agentId, seriesAt(index)] as const)),
    [grid],
  )
  const sortBy = (col: AgentSortColumn) => {
    if (col === sortCol) setSortAsc((asc) => !asc)
    else {
      setSortCol(col)
      // Names read A to Z; figures read largest first.
      setSortAsc(col === 'agent')
    }
  }
  const head = 'px-2 py-2 font-medium whitespace-nowrap first:pl-0 last:pr-0'
  const cell = 'px-2 py-2.5 first:pl-0 last:pr-0'
  return (
    <div className="scroll-contained -mx-1 overflow-x-auto px-1">
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{t('webPagesOverview.usageAgentsTable')}</caption>
        <thead className="text-small text-text-muted">
          <tr>
            {AGENT_COLUMNS.map((col, index) => {
              const active = col.key === sortCol
              return (
                <Fragment key={col.key}>
                  <th
                    scope="col"
                    aria-sort={active ? (sortAsc ? 'ascending' : 'descending') : undefined}
                    className={cn(
                      head,
                      col.numeric && 'text-right',
                      !col.narrow && 'max-sm:hidden',
                    )}
                  >
                    <button
                      type="button"
                      className={cn(
                        'group target -mx-1 inline-flex items-center gap-1 rounded-sm px-1 transition-colors duration-[var(--duration-fast)] hover:text-text',
                        col.numeric && 'flex-row-reverse',
                        active && 'text-text',
                      )}
                      onClick={() => sortBy(col.key)}
                    >
                      {agentColumnLabel(col.key)}
                      <ArrowUp
                        aria-hidden
                        className={cn(
                          'us-sort size-3.5',
                          active
                            ? 'text-accent opacity-100'
                            : 'opacity-0 group-hover:opacity-50 group-focus-visible:opacity-50',
                          (!active || !sortAsc) && 'rotate-180',
                        )}
                      />
                    </button>
                  </th>
                  {index === 0 ? (
                    <th scope="col" className={cn(head, 'w-[32%] max-sm:w-auto')}>
                      {t('webPagesOverview.usageAgentsColShare')}
                    </th>
                  ) : null}
                </Fragment>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((agent, i) => {
            const path = agentSessionsPath(agent.agentId)
            const name = agentName(agent.agentId)
            const series = seriesOf.get(agent.agentId) ?? seriesAt(i)
            return (
              <tr
                key={agent.agentId || 'unattributed'}
                data-agent={agent.agentId}
                className="border-t border-border transition-colors duration-[var(--duration-fast)] hover:bg-well"
              >
                <th scope="row" className={cn(cell, 'max-w-[14rem] font-normal')}>
                  <span className="flex min-w-0 items-center gap-2">
                    <Swatch series={series} className={path ? undefined : 'mt-1 self-start'} />
                    {path ? (
                      <Link
                        to={path}
                        title={t('webPagesOverview.usageAgentOpenSessions', { agent: name })}
                        className="target inline-flex min-w-0 items-center font-mono text-small text-accent underline-offset-2 hover:underline"
                      >
                        <span data-agent-name className="truncate">
                          {name}
                        </span>
                      </Link>
                    ) : (
                      // No link to follow, so the reason is written out, not hidden in a tooltip.
                      <span className="flex min-w-0 flex-col">
                        <span data-agent-name className="truncate text-small text-text-muted">
                          {name}
                        </span>
                        <span className="text-small text-text-muted">
                          {t('webPagesOverview.usageAgentUnattributedHint')}
                        </span>
                      </span>
                    )}
                  </span>
                </th>
                <td className={cell}>
                  <span className="flex items-center gap-2">
                    <Bar
                      index={i}
                      className="h-1.5 min-w-12 flex-1"
                      segments={[{ pct: agent.sharePct, series }]}
                    />
                    <span className="w-12 shrink-0 text-right text-small text-text-muted tabular-nums">
                      {grid.totalCost > 0 ? `${agent.sharePct.toFixed(1)}%` : '—'}
                    </span>
                  </span>
                </td>
                <td className={cn(cell, 'text-right text-small tabular-nums max-sm:hidden')}>
                  {formatNumber(agent.totalTokens)}
                </td>
                <td className={cn(cell, 'text-right text-small tabular-nums max-sm:hidden')}>
                  {formatNumber(agent.sessions)}
                </td>
                <td className={cn(cell, 'text-right font-medium tabular-nums')}>
                  <Counted value={agent.costUsd} format={formatCost} />
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/**
 * Spend and tokens summed per agent: inside the range from per-call records,
 * or across the sessions in range. A failed `usage.daily` keeps rows beneath
 * its notice (the last loaded split, or the sessions' one); no agent with
 * usage is an empty state, not an empty table.
 */
function AgentsPanel({
  grid,
  exact,
  error,
  onRetry,
  retrying,
}: {
  grid: AgentGrid
  exact: boolean
  error: unknown
  onRetry: () => void
  retrying: boolean
}) {
  const body =
    grid.agents.length === 0 ? (
      <EmptyState
        size="sm"
        icon={<BarChart3 />}
        title={t('webPagesOverview.usageAgentsEmpty')}
        description={t('webPagesOverview.usageAgentsEmptyHint')}
      />
    ) : (
      <AgentsTable grid={grid} />
    )
  return (
    <section aria-labelledby="usage-agents-title" className="us-panel">
      <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 id="usage-agents-title" className="text-section">
          {t('webPagesOverview.usageAgentsTitle')}
        </h2>
        <span className="text-small text-text-muted">
          {exact
            ? t('webPagesOverview.usageAgentsHintDaily')
            : t('webPagesOverview.usageAgentsHint')}
        </span>
        {grid.agents.length > 0 ? (
          <span className="ml-auto text-small text-text-muted tabular-nums">
            {tPlural('webPagesOverview.usageAgentsCount', grid.agents.length)}
          </span>
        ) : null}
      </header>
      {error ? (
        <ErrorState
          title={t('webPagesOverview.usageAgentsFailed')}
          message={errorText(error)}
          onRetry={onRetry}
          retrying={retrying}
        >
          {body}
        </ErrorState>
      ) : (
        body
      )}
    </section>
  )
}

/**
 * The lead: spend, large, with the range beside it; the sessions and the
 * average as secondary figures; the token mix as one stacked bar and its key.
 */
function Lead({
  rows,
  daily,
  range,
  onRange,
}: {
  rows: UsageRow[]
  daily: DailyUsage | null
  range: UsageRange
  onRange: (range: UsageRange) => void
}) {
  const titleId = useId()
  const metrics = useMemo(
    () => (daily?.totals ? dailyMetrics(daily.totals) : usageMetrics(rows)),
    [daily, rows],
  )
  const composition = useMemo(
    () =>
      daily?.totals
        ? tPlural('webPagesOverview.usageDailyCalls', daily.totals.modelCalls)
        : spendSourceHint(rows),
    [daily, rows],
  )
  const mix = [
    ['s1', t('webPagesOverview.usageInput'), metrics.input],
    ['s2', t('webPagesOverview.usageOutput'), metrics.output],
    ['s3', t('webPagesOverview.usageCacheRead'), metrics.cacheRead],
    ['s4', t('webPagesOverview.usageCacheWrite'), metrics.cacheWrite],
  ] as const
  const mixTotal = mix.reduce((sum, [, , value]) => sum + value, 0)

  return (
    <section aria-labelledby={titleId} className="us-lead">
      <div className="us-lead-top">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 id={titleId} className="us-eyebrow">
            {t('webPagesOverview.usageSpend')}
          </h2>
          <p className="us-lead-figure tabular-nums">
            <Counted value={metrics.cost} format={formatCost} />
          </p>
          <p className="text-small text-text-muted">
            {composition || t('webPagesOverview.usageNoCostSource')}
          </p>
        </div>
        <SegmentedControl
          kind="toggle"
          tone="accent"
          size="sm"
          className="us-range"
          aria-label={t('webPagesOverview.usageRange')}
          value={range}
          onChange={onRange}
          options={RANGES.map((value) => ({ value, label: rangeOption(value) }))}
        />
      </div>

      <dl className="us-lead-stats">
        <div>
          <dt>{t('webPagesOverview.usageTokensTitle')}</dt>
          <dd className="tabular-nums">
            <Counted value={metrics.totalTokens} format={formatNumber} />
          </dd>
        </div>
        <div>
          <dt>{t('webPagesOverview.usageSessions')}</dt>
          <dd className="tabular-nums">
            <Counted value={metrics.sessions} format={formatNumber} />
          </dd>
        </div>
        <div>
          <dt>{t('webPagesOverview.usageAverage')}</dt>
          <dd className="tabular-nums">
            {metrics.avgCost != null ? (
              <Counted value={metrics.avgCost} format={formatCost} />
            ) : (
              '—'
            )}
          </dd>
        </div>
      </dl>

      <div className="flex flex-col gap-2.5">
        <Bar
          className="us-mix"
          segments={mix.map(([series, , value]) => ({
            series,
            pct: mixTotal ? (value / mixTotal) * 100 : 0,
          }))}
        />
        <dl className="us-mix-key">
          {mix.map(([series, label, value]) => (
            <div key={series}>
              <dt>
                <Swatch series={series} />
                {label}
              </dt>
              <dd className="tabular-nums">{formatNumber(value)}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  )
}

/** The lead's figures from the range's per-call sums. */
function dailyMetrics(totals: NonNullable<DailyUsage['totals']>): UsageMetrics {
  return {
    input: totals.inputTokens,
    output: totals.outputTokens,
    totalTokens: totals.totalTokens,
    cost: totals.costUsd,
    cacheRead: totals.cacheReadTokens,
    cacheWrite: totals.cacheWriteTokens,
    sessions: totals.sessions,
    avgCost: totals.sessions > 0 ? totals.costUsd / totals.sessions : null,
  }
}

function shortDate(iso: string): string {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y!, m! - 1, d!).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
  })
}

/**
 * Spend per local day of the range, oldest on the left. A day before the
 * first per-call record, or whose calls could not be recorded, is drawn as an
 * outline: that is not the same as nothing spent. A day with only some of its
 * calls recorded is striped: its figures are too low.
 */
function DailyChart({ daily, coverage }: { daily: DailyUsage; coverage: DailyCoverage }) {
  const peak = Math.max(0, ...daily.days.map((d) => d.costUsd))
  const peakTokens = Math.max(1, ...daily.days.map((d) => d.totalTokens))
  const anyUnrecorded = daily.days.some((d) => dayUnrecorded(d, coverage))
  const anyIncomplete = daily.days.some(dayIncomplete)
  const first = daily.days[0]
  const last = daily.days[daily.days.length - 1]
  return (
    <section aria-labelledby="usage-daily-title" className="us-panel">
      <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 id="usage-daily-title" className="text-section">
          {t('webPagesOverview.usageDailyTitle')}
        </h2>
        <span className="text-small text-text-muted">
          {t('webPagesOverview.usageDailyZone', { zone: daily.timeZone })}
        </span>
      </header>
      <ol role="list" className="us-days">
        {daily.days.map((day, i) => {
          const unrecorded = dayUnrecorded(day, coverage)
          const incomplete = dayIncomplete(day)
          // Height by cost; by tokens when nothing in range was priced.
          const h = peak > 0 ? (day.costUsd / peak) * 100 : (day.totalTokens / peakTokens) * 100
          const figures = {
            date: shortDate(day.date),
            cost: formatCost(day.costUsd),
            tokens: formatNumber(day.totalTokens),
          }
          const label = unrecorded
            ? t('webPagesOverview.usageDailyUnrecordedBar', { date: figures.date })
            : incomplete
              ? t('webPagesOverview.usageDailyIncompleteBar', figures)
              : t('webPagesOverview.usageDailyBar', figures)
          return (
            <li
              key={day.date}
              aria-label={label}
              title={label}
              data-series="s1"
              data-unrecorded={unrecorded || undefined}
              data-incomplete={incomplete || undefined}
              className="us-day"
              style={{ '--h': h, '--bar-i': i } as CSSProperties}
            />
          )
        })}
      </ol>
      <div className="us-days-axis" aria-hidden>
        <span>{first ? shortDate(first.date) : ''}</span>
        <span>{last ? shortDate(last.date) : ''}</span>
      </div>
      <p className="flex items-center gap-4 text-small text-text-muted" aria-hidden>
        <span className="inline-flex items-center gap-1.5">
          <Swatch series="s1" />
          {t('webPagesOverview.usageDailyRecorded')}
        </span>
        {anyIncomplete ? (
          <span className="inline-flex items-center gap-1.5">
            <span className="us-day-swatch-incomplete" data-series="s1" />
            {t('webPagesOverview.usageDailyIncomplete')}
          </span>
        ) : null}
        {anyUnrecorded ? (
          <span className="inline-flex items-center gap-1.5">
            <span className="us-day-swatch-unrecorded" />
            {t('webPagesOverview.usageDailyUnrecorded')}
          </span>
        ) : null}
      </p>
    </section>
  )
}

/** What the per-call records do not cover in this range, as one sentence; null when they cover it all. */
function coverageNote(coverage: DailyCoverage): string | null {
  if (coverage.kind === 'partial') {
    return t('webPagesOverview.usageDailySince', {
      date: new Date(coverage.since).toLocaleString(undefined, {
        dateStyle: 'medium',
        timeStyle: 'short',
      }),
    })
  }
  if (coverage.kind === 'none') return t('webPagesOverview.usageDailyNone')
  return null
}

function UsageBody({
  all,
  daily,
  dailyError,
  onRetryDaily,
  retryingDaily,
  range,
  onRange,
}: {
  all: UsageRow[]
  daily: DailyUsage | null
  /** Why `usage.daily` failed for this dated range, or null. */
  dailyError: unknown
  onRetryDaily: () => void
  retryingDaily: boolean
  range: UsageRange
  onRange: (range: UsageRange) => void
}) {
  const visible = useMemo(() => visibleSessions(all, range), [all, range])
  const hidden = rangeHiddenHint(all, range)
  const coverage = daily ? dailyCoverage(daily) : null
  // Per-call figures replace the per-session ones once there is a record to
  // read; before the first one the page keeps the lifetime totals.
  const exact = daily && coverage && coverage.kind !== 'none' ? daily : null
  const grid = useMemo(
    () => (exact ? dailyModelGrid(exact.models) : modelBreakdownGrid(visible)),
    [exact, visible],
  )
  const agentsExact = !!exact?.agents
  const agents = useMemo(
    () => (exact?.agents ? dailyAgentGrid(exact.agents) : sessionAgentGrid(visible)),
    [exact, visible],
  )
  const missed = exact ? missedDays(exact) : 0
  const notes = [
    coverage ? coverageNote(coverage) : null,
    missed > 0 ? tPlural('webPagesOverview.usageDailyMissed', missed) : null,
  ].filter((note) => note !== null)

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-2">
        <Lead rows={visible} daily={exact} range={range} onRange={onRange} />
        <p className="flex items-start gap-1.5 px-1 text-small text-text-muted">
          <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {exact ? t('webPagesOverview.usageRangeNoteDaily') : t('webPagesOverview.usageRangeNote')}
        </p>
        {notes.map((note) => (
          <p key={note} role="note" className="flex items-start gap-1.5 px-1 text-small text-warn">
            <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            {note}
          </p>
        ))}
      </div>

      {exact && coverage ? <DailyChart daily={exact} coverage={coverage} /> : null}

      {visible.length === 0 ? (
        <div className="us-range-empty anim-fade-in">
          <p className="text-section">{t('webPagesOverview.usageRangeEmpty')}</p>
          <p className="text-text-muted">{t('webPagesOverview.usageRangeEmptyHint')}</p>
          {range !== 'all' ? (
            <Button variant="outline" size="sm" className="mt-2" onClick={() => onRange('all')}>
              {t('webPagesOverview.usageShowAll')}
            </Button>
          ) : null}
        </div>
      ) : (
        <>
          <div className="us-grid">
            <TopSessionsChart rows={visible} />
            <ModelsPanel grid={grid} />
          </div>

          <AgentsPanel
            grid={agents}
            exact={agentsExact}
            error={dailyError}
            onRetry={onRetryDaily}
            retrying={retryingDaily}
          />

          <section
            aria-labelledby="usage-sessions-title usage-sessions-count"
            className="flex flex-col gap-3"
          >
            <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h2 id="usage-sessions-title" className="text-section">
                {t('webPagesOverview.usageTable')}
              </h2>
              <span id="usage-sessions-count" className="text-small text-text-muted tabular-nums">
                {tPlural('webPagesOverview.usageSessionCount', visible.length)}
              </span>
              {hidden ? <span className="text-small text-text-muted">{hidden}</span> : null}
            </header>
            <Steady still={visible.length > LONG_TABLE}>
              <SessionsTable rows={visible} />
            </Steady>
          </section>
        </>
      )}
    </div>
  )
}

/** The loading layout: the same blocks in the same places, so nothing shifts. */
function UsageSkeleton() {
  return (
    <LoadingRegion label={t('webPagesOverview.usageLoading')} className="flex flex-col gap-5">
      <div className="us-lead">
        <div className="us-lead-top">
          <span className="flex flex-col gap-2">
            <Skeleton className="h-3.5 w-16" />
            <Skeleton className="h-12 w-48" />
            <Skeleton className="h-3.5 w-40" />
          </span>
          <Skeleton className="h-8 w-80 max-w-full" />
        </div>
        <Skeleton className="h-3 w-full rounded-full" />
      </div>
      <div className="us-grid">
        {[0, 1].map((i) => (
          <div key={i} className="us-panel">
            <Skeleton className="h-4 w-28" />
            {[92, 64, 40, 22].map((w) => (
              <Skeleton key={w} className="h-2 rounded-full" style={{ width: `${w}%` }} />
            ))}
          </div>
        ))}
      </div>
    </LoadingRegion>
  )
}

/**
 * No usage at all yet: heading, one line and the primary action on the
 * canvas, beside a ghosted preview of what the page shows once sessions run
 * (the shapes only, no figures).
 */
function UsageZero() {
  const titleId = useId()
  return (
    <section data-slot="empty-state" aria-labelledby={titleId} className="us-zero">
      <div className="us-zero-copy">
        <span aria-hidden className="us-zero-mark">
          <BarChart3 />
        </span>
        <h2 id={titleId} className="us-zero-title">
          {t('webPagesOverview.usageEmpty')}
        </h2>
        <p className="max-w-[30rem] text-pretty text-text-muted">
          {t('webPagesOverview.usageEmptyHint')}
        </p>
        <Button variant="primary" size="lg" className="mt-2" asChild>
          <Link to="/new">
            <MessageSquarePlus aria-hidden />
            {t('webPagesOverview.usageStartSession')}
          </Link>
        </Button>
      </div>
      <figure aria-hidden className="us-zero-preview">
        <figcaption className="text-small text-text-muted">
          {t('webPagesOverview.usageEmptyPreview')}
        </figcaption>
        <span className="us-ghost-figure" />
        <Bar
          className="us-mix"
          segments={[
            { pct: 58, series: 's1' },
            { pct: 14, series: 's2' },
            { pct: 22, series: 's3' },
            { pct: 6, series: 's4' },
          ]}
        />
        <span className="us-zero-preview-row">
          <span className="flex flex-1 flex-col gap-3">
            {[92, 64, 45, 28].map((w, i) => (
              <span key={w} className="flex flex-col gap-1.5">
                <span className="us-ghost-line" style={{ width: `${30 + i * 6}%` }} />
                <Bar
                  index={i + 1}
                  className="h-1.5"
                  segments={[
                    { pct: w * 0.8, series: 's1' },
                    { pct: w * 0.2, series: 's2' },
                  ]}
                />
              </span>
            ))}
          </span>
          <Donut
            className="us-zero-donut"
            shares={[
              { pct: 64, series: 's1' },
              { pct: 26, series: 's2' },
              { pct: 10, series: 's3' },
            ]}
          />
        </span>
      </figure>
    </section>
  )
}

export function UsagePage() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connection = useDisplayedConnection()
  const visibleTab = useDocumentVisible()
  const [range, setRange] = useState<UsageRange>(readRange)

  // Live: a session changing is when usage moves. Every session's
  // `sessions.changed` reaches only a connection that asked for them all, so
  // the page asks while it is on screen (on a gateway that offers it); the
  // poll below stays the fallback. A refresh never cancels one in flight: on
  // a large gateway `usage.status` can take longer than the throttle window,
  // and cancelling it would throw away every answer. So a visible tab costs
  // at most one `usage.status` and one `usage.daily` per 5 s while sessions
  // change.
  const methods = useGatewayMethods()
  const canSubscribe = !methods || methods.includes('sessions.subscribe')
  useEffect(() => {
    if (!visibleTab) return
    const release = canSubscribe ? retainSessionsSubscription(rpc) : null
    const off = onUsageChanged(rpc, () => {
      void queryClient.invalidateQueries({ queryKey: USAGE_QUERY_KEY }, { cancelRefetch: false })
      void queryClient.invalidateQueries({ queryKey: DAILY_QUERY_KEY }, { cancelRefetch: false })
    })
    return () => {
      off()
      release?.()
    }
  }, [rpc, queryClient, visibleTab, canSubscribe])

  const dated = range !== 'all'
  const params = dated ? dailyParams(Number(range)) : null
  const daily = useQuery({
    queryKey: [...DAILY_QUERY_KEY, params],
    queryFn: async () => {
      await rpc.waitForConnection()
      return fetchDailyUsage(rpc, params!)
    },
    enabled: dated,
    // A failure falls back to the per-session figures; the next poll tries again.
    retry: false,
    refetchInterval: visibleTab ? USAGE_POLL_MS : false,
    refetchIntervalInBackground: false,
  })

  const query = useQuery({
    queryKey: USAGE_QUERY_KEY,
    queryFn: async () => {
      await rpc.waitForConnection()
      const status = await rpc.call<UsageStatus>('usage.status', {})
      return status?.sessions ?? []
    },
    // The 60 s poll pauses while the document is hidden.
    refetchInterval: visibleTab ? USAGE_POLL_MS : false,
    refetchIntervalInBackground: false,
  })

  const all = query.data
  const nothing = !!all && all.length === 0
  const inRange = useMemo(() => (all ? visibleSessions(all, range) : []), [all, range])
  const refresh = gate(requireConnection(connection))
  const exportGate = gate(
    !all || inRange.length === 0 ? blockedBecause(t('webPagesOverview.usageExportEmpty')) : null,
  )

  const pickRange = (next: UsageRange) => {
    setRange(next)
    try {
      localStorage.setItem(RANGE_KEY, next)
    } catch {
      // Storage unavailable: the choice still holds for this page.
    }
  }

  const exportCsv = () => {
    const blob = new Blob([buildCsv(inRange)], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = csvFilename(range)
    a.click()
    URL.revokeObjectURL(url)
  }

  let content: ReactNode
  if (query.isPending || (dated && daily.isPending)) {
    content = <UsageSkeleton />
  } else if (nothing) {
    content = <UsageZero />
  } else if (all) {
    content = (
      <UsageBody
        all={all}
        daily={dated ? (daily.data ?? null) : null}
        dailyError={dated && daily.isError ? daily.error : null}
        onRetryDaily={() => void daily.refetch()}
        retryingDaily={daily.isFetching}
        range={range}
        onRange={pickRange}
      />
    )
  }

  return (
    <div className={PAGE_CLASS}>
      <PageHeader
        title={t('webPagesOverview.usageTitle')}
        badge={connection !== 'connected' && all ? <StaleBadge /> : null}
        description={t('webPagesOverview.usageSubtitle')}
        actions={
          <>
            <Button
              variant="outline"
              disabled={exportGate.disabled}
              title={exportGate.reason ?? undefined}
              onClick={exportCsv}
            >
              <Download aria-hidden />
              {t('webPagesOverview.usageExport')}
            </Button>
            <Button
              variant="outline"
              disabled={refresh.disabled || query.isFetching}
              title={refresh.reason ?? undefined}
              onClick={() => {
                void query.refetch()
                if (dated) void daily.refetch()
              }}
            >
              <RefreshCw className={query.isFetching ? 'animate-spin' : undefined} aria-hidden />
              {t('webPagesOverview.refresh')}
            </Button>
          </>
        }
        footer={
          refresh.reason || (all && !nothing && exportGate.reason) ? (
            <p className="text-small text-text-muted">{refresh.reason ?? exportGate.reason}</p>
          ) : null
        }
      />

      <QuotaCard pollMs={visibleTab ? USAGE_POLL_MS : 0} className="box px-box py-5" />

      {query.isError ? (
        <ErrorState
          title={t('webPagesOverview.usageFailed')}
          message={errorText(query.error)}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        >
          {content}
        </ErrorState>
      ) : (
        content
      )}
    </div>
  )
}
