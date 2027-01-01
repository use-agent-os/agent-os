import '@/test/web'
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { startOfLocalDay } from '@/views/usage/logic'
import { homeTodayFigures } from '@/web/features/home/HomePage'
import {
  dailyCoverage,
  dailyModelGrid,
  dailyParams,
  dayIncomplete,
  dayUnrecorded,
  localIsoDate,
  type DailyDay,
  type DailyUsage,
} from './daily'

const DAY_MS = 86_400_000

/** Matches the element whose whole text (children included) matches `text`. */
const fullText = (text: RegExp) => (_: string, el: Element | null) =>
  el?.tagName === 'P' && text.test(el.textContent ?? '')

function sums(costUsd: number, inputTokens: number, modelCalls = 1) {
  return {
    inputTokens,
    outputTokens: 0,
    cacheReadTokens: 0,
    cacheWriteTokens: 0,
    totalTokens: inputTokens,
    costUsd,
    modelCalls,
  }
}

/** `usage.daily`'s answer for the last `n` local days, oldest first. */
function daily(n: number, perDay: number[], extra: Partial<DailyUsage> = {}): DailyUsage {
  const { startDate, endDate } = dailyParams(n, NOW)
  const days: DailyDay[] = perDay.map((cost, i) => ({
    date: localIsoDate(startOfLocalDay(NOW) - (n - 1 - i) * DAY_MS + 3_600_000),
    ...sums(cost, cost * 100, cost > 0 ? 1 : 0),
  }))
  const total = perDay.reduce((a, b) => a + b, 0)
  return {
    recording: true,
    timeZone: 'Europe/Berlin',
    startDate,
    endDate,
    days,
    models: [
      { model: 'openai/gpt', provider: 'openrouter', ...sums(total, total * 100), sessions: 2 },
    ],
    totals: { ...sums(total, total * 100, perDay.filter(Boolean).length), sessions: 2 },
    recordedSince: startOfLocalDay(NOW) - 60 * DAY_MS,
    rangeStartMs: startOfLocalDay(NOW) - (n - 1) * DAY_MS,
    ...extra,
  }
}

const sessions = [
  {
    session: 'agent:main:webchat:a',
    inputTokens: 5000,
    outputTokens: 0,
    costUsd: 40,
    model: 'anthropic/claude',
    updatedAt: NOW,
  },
]

beforeEach(() => {
  resetShellState()
})

describe('usage.daily helpers', () => {
  it('asks for the last n local days in the browser zone', () => {
    const now = new Date(2026, 11, 2, 0, 30).getTime()
    expect(dailyParams(7, now)).toMatchObject({ startDate: '2026-11-26', endDate: '2026-12-02' })
    expect(dailyParams(1, now)).toMatchObject({ startDate: '2026-12-02', endDate: '2026-12-02' })
    expect(dailyParams(1, now).timeZone).toBeTruthy()
  })

  it('says how much of the range the records cover', () => {
    const start = Date.UTC(2026, 11, 1)
    const base = { ...daily(1, [0]), rangeStartMs: start }
    expect(dailyCoverage({ ...base, recordedSince: start - 1 })).toEqual({ kind: 'full' })
    expect(dailyCoverage({ ...base, recordedSince: start + 5 })).toEqual({
      kind: 'partial',
      since: start + 5,
    })
    expect(dailyCoverage({ ...base, recordedSince: null })).toEqual({ kind: 'none' })
    expect(dailyCoverage({ ...base, recording: false })).toEqual({ kind: 'none' })
  })

  it('marks only the days before the first record as not recorded', () => {
    const since = new Date(2026, 11, 2, 15, 0).getTime()
    const coverage = { kind: 'partial', since } as const
    const quiet = (date: string) => ({ date, modelCalls: 0 })
    expect(dayUnrecorded(quiet('2026-12-01'), coverage)).toBe(true)
    expect(dayUnrecorded(quiet('2026-12-02'), coverage)).toBe(false)
    expect(dayUnrecorded(quiet('2026-12-01'), { kind: 'full' })).toBe(false)
  })

  it('marks a day whose calls were all missed, not one with some recorded or none made', () => {
    const day = { date: '2026-12-01', modelCalls: 0, missedCalls: true }
    expect(dayUnrecorded(day, { kind: 'full' })).toBe(true)
    expect(dayUnrecorded({ ...day, modelCalls: 2 }, { kind: 'full' })).toBe(false)
    expect(dayUnrecorded({ ...day, missedCalls: false }, { kind: 'full' })).toBe(false)
    expect(dayIncomplete(day)).toBe(false)
    expect(dayIncomplete({ ...day, modelCalls: 2 })).toBe(true)
    expect(dayIncomplete({ modelCalls: 2 })).toBe(false)
  })

  it('builds the by-model grid from the per-model sums', () => {
    const grid = dailyModelGrid([
      { model: 'openai/gpt', provider: 'openrouter', ...sums(1, 10), sessions: 1 },
      { model: 'anthropic/claude', provider: 'openrouter', ...sums(3, 5), sessions: 2 },
    ])
    expect(grid.totalCost).toBe(4)
    expect(grid.models.map((m) => [m.model, m.provider, m.name, m.sharePct])).toEqual([
      ['anthropic/claude', 'anthropic', 'claude', 75],
      ['openai/gpt', 'openai', 'gpt', 25],
    ])
  })

  it('gives Home a today figure only where there are records', () => {
    expect(homeTodayFigures(null)).toBeNull()
    expect(homeTodayFigures(daily(1, [2], { recordedSince: null }))).toBeNull()
    expect(homeTodayFigures(daily(1, [2]))).toEqual({
      tokens: 200,
      cost: 2,
      since: null,
      missed: false,
    })
    const since = startOfLocalDay(NOW) + 60_000
    expect(homeTodayFigures(daily(1, [2], { recordedSince: since }))?.since).toBe(since)
  })
})

describe('Home today', () => {
  it("shows today's tokens and spend from the per-call records", async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(1, [1.25]))
    renderShell('/home', rpc)
    const usage = await screen.findByRole('region', { name: 'Usage today' })
    expect(await within(usage).findByText(fullText(/^125 tokens$/))).toBeInTheDocument()
    expect(within(usage).getByText(fullText(/^\$1\.25 spent$/))).toBeInTheDocument()
    const call = rpc.callsTo('usage.daily')[0]!
    expect(call.startDate).toBe(call.endDate)
    expect(call.timeZone).toBeTruthy()
  })

  it('says when the records began part way through today', async () => {
    const since = startOfLocalDay(NOW) + 60_000
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(1, [1], { recordedSince: since }))
    renderShell('/home', rpc)
    const usage = await screen.findByRole('region', { name: 'Usage today' })
    expect(await within(usage).findByText(/^Recorded since /)).toBeInTheDocument()
  })

  it('says that the figures are too low when calls made today were lost', async () => {
    const answer = daily(1, [1])
    answer.days[0]!.missedCalls = true
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => answer)
    renderShell('/home', rpc)
    const usage = await screen.findByRole('region', { name: 'Usage today' })
    expect(await within(usage).findByText(/^Too low: some calls today/)).toBeInTheDocument()
  })

  it('keeps the all-time figures, and says so, before the first record', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(1, [0], { recordedSince: null, totals: null }))
    renderShell('/home', rpc)
    const usage = await screen.findByRole('region', { name: 'Usage, all time' })
    expect(
      await within(usage).findByText('Per-day records start with the next turn'),
    ).toBeInTheDocument()
    expect(within(usage).getByText(fullText(/^\$40\.00 spent$/))).toBeInTheDocument()
  })

  it('keeps the all-time figures on a gateway without usage.daily', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => {
        throw Object.assign(new Error('unknown method'), { code: 'METHOD_NOT_FOUND' })
      })
    renderShell('/home', rpc)
    const usage = await screen.findByRole('region', { name: 'Usage, all time' })
    expect(await within(usage).findByText(fullText(/^\$40\.00 spent$/))).toBeInTheDocument()
    expect(within(usage).queryByText(/records start/)).toBeNull()
  })
})

describe('Usage dated ranges', () => {
  it('leads with the spend inside the range and charts it per day', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(7, [0, 0, 1, 0, 2, 0, 0.5]))
    renderShell('/usage', rpc)

    const spend = await screen.findByRole('region', { name: 'Spend' })
    // $3.50 inside the range, not the session's $40 lifetime total.
    expect(await within(spend).findByText('$3.5000')).toBeInTheDocument()
    expect(within(spend).getByText('From 3 recorded model calls')).toBeInTheDocument()
    expect(screen.getByText(/count only usage inside the range/)).toBeInTheDocument()

    const chart = within(screen.getByRole('region', { name: 'Spend by day' }))
    const bars = chart.getAllByRole('listitem')
    expect(bars).toHaveLength(7)
    expect(bars[4]).toHaveAccessibleName(/\$2\.0000, 200 tokens$/)
    expect(chart.queryByText('Not recorded')).toBeNull()
    expect(chart.queryByText('Incomplete')).toBeNull()
    expect(screen.queryByText(/could not be recorded/)).toBeNull()

    const models = within(screen.getByRole('heading', { name: 'By model' }).closest('section')!)
    expect(models.getByRole('listitem', { name: 'openai/gpt' })).toHaveTextContent('$3.5000')
    expect(models.queryByRole('listitem', { name: 'anthropic/claude' })).toBeNull()
    expect(rpc.callsTo('usage.daily')[0]).toMatchObject(dailyParams(7, Date.now()))
  })

  it('shows the days before the first record as not recorded, and says why', async () => {
    const since = startOfLocalDay(NOW) - DAY_MS + 3_600_000
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(7, [0, 0, 0, 0, 0, 1, 2], { recordedSince: since }))
    renderShell('/usage', rpc)

    expect(await screen.findByText(/^Per-call records start /)).toBeInTheDocument()
    const chart = within(screen.getByRole('region', { name: 'Spend by day' }))
    const bars = chart.getAllByRole('listitem')
    expect(bars.slice(0, 5).every((b) => b.hasAttribute('data-unrecorded'))).toBe(true)
    expect(bars[0]).toHaveAccessibleName(/: not recorded$/)
    expect(bars[5]).not.toHaveAttribute('data-unrecorded')
    expect(chart.getByText('Not recorded')).toBeInTheDocument()
  })

  it('shows a later day whose calls could not be recorded as not recorded, not as $0', async () => {
    const answer = daily(7, [1, 0, 0, 2, 0, 0, 1])
    answer.days[2]!.missedCalls = true
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => answer)
    renderShell('/usage', rpc)

    const chart = within(await screen.findByRole('region', { name: 'Spend by day' }))
    const bars = chart.getAllByRole('listitem')
    expect(bars.map((b) => b.hasAttribute('data-unrecorded'))).toEqual([
      false,
      false,
      true,
      false,
      false,
      false,
      false,
    ])
    expect(bars[2]).toHaveAccessibleName(/: not recorded$/)
    expect(bars[1]).toHaveAccessibleName(/\$0\.00/)
    expect(chart.getByText('Not recorded')).toBeInTheDocument()
  })

  it('marks a day with only some calls recorded, and the totals over it, as too low', async () => {
    const answer = daily(7, [1, 0, 0, 2, 0, 0, 1])
    answer.days[3]!.missedCalls = true
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => answer)
    renderShell('/usage', rpc)

    const chart = within(await screen.findByRole('region', { name: 'Spend by day' }))
    const bars = chart.getAllByRole('listitem')
    expect(bars.flatMap((b, i) => (b.hasAttribute('data-incomplete') ? [i] : []))).toEqual([3])
    expect(bars[3]).toHaveAccessibleName(
      /: at least \$2\.0000, 200 tokens\. Some calls were not recorded\.$/,
    )
    expect(bars[3]).not.toHaveAttribute('data-unrecorded')
    expect(chart.getByText('Incomplete')).toBeInTheDocument()
    expect(
      screen.getByText(/^On 1 day of this range .* spend and tokens are too low\.$/),
    ).toBeInTheDocument()
  })

  it('keeps lifetime totals for All time and does not ask for daily figures', async () => {
    const user = userEvent.setup()
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(7, [0, 0, 0, 0, 0, 0, 1]))
    renderShell('/usage', rpc)
    await screen.findByRole('region', { name: 'Spend by day' })

    await user.click(screen.getByRole('button', { name: 'All time' }))
    expect(screen.queryByRole('region', { name: 'Spend by day' })).toBeNull()
    expect(screen.getByRole('region', { name: 'Spend' })).toHaveTextContent('$40.0000')
  })
})
