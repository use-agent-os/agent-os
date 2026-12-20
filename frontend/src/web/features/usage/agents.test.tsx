import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes, testQueryClient } from '@/test/render-web'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { startOfLocalDay } from '@/views/usage/logic'
import { webRoutes } from '@/web/app/WebApp'
import { SESSIONS_CHANGED_THROTTLE_MS } from '@/web/shell/session-data'
import {
  agentSessionsPath,
  dailyAgentGrid,
  sessionAgentGrid,
  sortAgents,
  UNATTRIBUTED_AGENT,
} from './agents'
import {
  dailyParams,
  onUsageChanged,
  USAGE_LIVE_THROTTLE_MS,
  type DailyAgent,
  type DailyUsage,
} from './daily'

const DAY_MS = 86_400_000

function sums(costUsd: number, inputTokens: number, outputTokens = 0) {
  return {
    inputTokens,
    outputTokens,
    cacheReadTokens: 0,
    cacheWriteTokens: 0,
    totalTokens: inputTokens + outputTokens,
    costUsd,
    modelCalls: 1,
  }
}

function agent(agentId: string, cost: number, tokens: number, sessions = 1): DailyAgent {
  return { agentId, ...sums(cost, tokens), sessions }
}

/** `usage.daily` for the last 7 local days with the given per-agent split. */
function daily(agents: DailyAgent[] | undefined, extra: Partial<DailyUsage> = {}): DailyUsage {
  const { startDate, endDate } = dailyParams(7, NOW)
  const total = (agents ?? []).reduce((sum, a) => sum + a.costUsd, 0)
  return {
    recording: true,
    timeZone: 'UTC',
    startDate,
    endDate,
    days: [],
    models: [{ model: 'openai/gpt', provider: 'openrouter', ...sums(total, 100), sessions: 2 }],
    ...(agents ? { agents } : {}),
    totals: { ...sums(total, 100), sessions: 2 },
    recordedSince: startOfLocalDay(NOW) - 60 * DAY_MS,
    rangeStartMs: startOfLocalDay(NOW) - 6 * DAY_MS,
    ...extra,
  }
}

const sessions = [
  { session: 'agent:main:webchat:a', inputTokens: 500, costUsd: 4, updatedAt: NOW },
  { session: 'agent:coder:webchat:b', inputTokens: 900, costUsd: 6, updatedAt: NOW },
  { session: 'agent:coder:webchat:c', inputTokens: 100, costUsd: 2, updatedAt: NOW },
]

function panel() {
  return within(screen.getByRole('heading', { name: 'By agent' }).closest('section')!)
}

/** The agent names of the table's rows, top to bottom. */
function rowNames(): string[] {
  return panel()
    .getAllByRole('row')
    .slice(1)
    .map((row) => row.querySelector('[data-agent-name]')?.textContent ?? '')
}

/** Each agent's swatch colour, by agent id. */
function swatches(): Record<string, string | null> {
  return Object.fromEntries(
    panel()
      .getAllByRole('row')
      .slice(1)
      .map((row) => [
        row.getAttribute('data-agent'),
        row.querySelector('.us-swatch')!.getAttribute('data-series'),
      ]),
  )
}

/** Flips the document's visibility, as switching browser tabs does. */
function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

beforeEach(() => {
  resetShellState()
})

afterEach(() => {
  vi.useRealTimers()
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
})

describe('by-agent helpers', () => {
  it('builds the grid from usage.daily agents[], costliest first, with shares', () => {
    const grid = dailyAgentGrid([agent('main', 1, 10), agent('coder', 3, 5, 2)])
    expect(grid.totalCost).toBe(4)
    expect(grid.agents.map((a) => [a.agentId, a.sharePct, a.sessions])).toEqual([
      ['coder', 75, 2],
      ['main', 25, 1],
    ])
  })

  it('groups session rows by the agent of their key', () => {
    const grid = sessionAgentGrid(sessions)
    expect(grid.agents.map((a) => [a.agentId, a.costUsd, a.totalTokens, a.sessions])).toEqual([
      ['coder', 8, 1000, 2],
      ['main', 4, 500, 1],
    ])
    // The split adds up to the rows it came from.
    expect(grid.totalCost).toBe(12)
  })

  it('sorts by any column, keeps ties stable and lists unattributed usage last by name', () => {
    const rows = dailyAgentGrid([
      agent('beta', 1, 50),
      agent(UNATTRIBUTED_AGENT, 1, 50),
      agent('alpha', 2, 10, 3),
    ]).agents
    expect(sortAgents(rows, 'cost', false).map((a) => a.agentId)).toEqual(['alpha', 'beta', ''])
    expect(sortAgents(rows, 'cost', true).map((a) => a.agentId)).toEqual(['beta', '', 'alpha'])
    expect(sortAgents(rows, 'agent', true).map((a) => a.agentId)).toEqual(['alpha', 'beta', ''])
    expect(sortAgents(rows, 'tokens', false).map((a) => a.agentId)).toEqual(['beta', '', 'alpha'])
    expect(sortAgents(rows, 'sessions', false)[0]!.agentId).toBe('alpha')
  })

  it('links an agent to its sessions, and unattributed usage nowhere', () => {
    expect(agentSessionsPath('coder')).toBe('/sessions?agent=coder')
    expect(agentSessionsPath('a b')).toBe('/sessions?agent=a%20b')
    expect(agentSessionsPath(UNATTRIBUTED_AGENT)).toBeNull()
  })
})

describe('Usage by agent panel', () => {
  it('lists each agent with its share, tokens, sessions and cost for a dated range', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () =>
        daily([agent('coder', 3, 300, 2), agent('main', 1, 100), agent(UNATTRIBUTED_AGENT, 0, 7)]),
      )
    renderShell('/usage', rpc)

    await screen.findByRole('heading', { name: 'By agent' })
    expect(panel().getByText('Usage inside the range, from per-call records')).toBeInTheDocument()
    await waitFor(() => expect(rowNames()).toEqual(['coder', 'main', 'Unattributed']))
    const coder = panel().getAllByRole('row')[1]!
    expect(coder).toHaveTextContent('75.0%')
    expect(coder).toHaveTextContent('300')
    expect(within(coder).getByRole('link', { name: 'coder' })).toHaveAttribute(
      'href',
      '/sessions?agent=coder',
    )
    const unattributed = panel().getAllByRole('row')[3]!
    expect(within(unattributed).queryByRole('link')).toBeNull()
    // The reason is on screen (and in the row header's name), not only in a tooltip.
    expect(within(unattributed).getByRole('rowheader')).toHaveTextContent(
      'UnattributedRecorded without an agent id',
    )
    expect(panel().getByText('3 agents')).toBeInTheDocument()
  })

  it('sorts by a column header, and says which way', async () => {
    const user = userEvent.setup()
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('coder', 3, 10), agent('main', 1, 900)]))
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    await waitFor(() => expect(rowNames()).toEqual(['coder', 'main']))
    const cost = panel().getByRole('columnheader', { name: 'Cost' })
    expect(cost).toHaveAttribute('aria-sort', 'descending')

    const colours = swatches()
    expect(colours).toEqual({ coder: 's1', main: 's2' })
    await user.click(panel().getByRole('button', { name: 'Tokens' }))
    expect(rowNames()).toEqual(['main', 'coder'])
    // Each agent keeps its colour when the rows reorder.
    expect(swatches()).toEqual(colours)
    expect(panel().getByRole('columnheader', { name: 'Tokens' })).toHaveAttribute(
      'aria-sort',
      'descending',
    )
    await user.click(panel().getByRole('button', { name: 'Cost' }))
    await user.click(panel().getByRole('button', { name: 'Cost' }))
    expect(rowNames()).toEqual(['main', 'coder'])
    expect(cost).toHaveAttribute('aria-sort', 'ascending')
  })

  it('groups the sessions in range by agent for All time', async () => {
    const user = userEvent.setup()
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('main', 1, 1)]))
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    await user.click(screen.getByRole('button', { name: 'All time' }))
    expect(panel().getByText('Lifetime totals of the sessions in range')).toBeInTheDocument()
    expect(rowNames()).toEqual(['coder', 'main'])
    expect(panel().getAllByRole('row')[1]).toHaveTextContent('$8.0000')
  })

  it('shows an empty state when no agent has usage in the range', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([]))
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    expect(await panel().findByText('No agent usage in this range')).toBeInTheDocument()
    expect(panel().queryByRole('table')).toBeNull()
  })

  it('shows the error with Retry, keeping the sessions’ split beneath it', async () => {
    const user = userEvent.setup()
    let fail = true
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => {
        if (fail) throw new Error('usage.db is locked')
        return daily([agent('main', 1, 100)])
      })
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })

    const alert = await panel().findByRole('alert')
    expect(alert).toHaveTextContent('Could not load usage by agent for this range')
    expect(alert).toHaveTextContent('usage.db is locked')
    expect(rowNames()).toEqual(['coder', 'main'])

    fail = false
    await user.click(within(alert).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(panel().queryByRole('alert')).toBeNull())
    expect(rowNames()).toEqual(['main'])
  })

  it('falls back to the sessions’ split on a gateway that does not split by agent', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily(undefined))
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    expect(panel().getByText('Lifetime totals of the sessions in range')).toBeInTheDocument()
    expect(rowNames()).toEqual(['coder', 'main'])
  })
})

describe('Usage live refresh', () => {
  it('refreshes at once on a session change, then at most once per window', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    const off = onUsageChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', { key: 'agent:main:webchat:a', reason: 'turn_complete' })
    expect(run).toHaveBeenCalledTimes(1)
    // A busy gateway: an event every half second for 4 s.
    for (let i = 0; i < 8; i += 1) {
      vi.advanceTimersByTime(500)
      rpc.emit('sessions.changed', { key: `agent:main:webchat:${i}` })
    }
    expect(run).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(USAGE_LIVE_THROTTLE_MS)
    expect(run).toHaveBeenCalledTimes(2)
    // Quiet: no further run, and unsubscribing drops the listener.
    vi.advanceTimersByTime(USAGE_LIVE_THROTTLE_MS * 3)
    expect(run).toHaveBeenCalledTimes(2)
    off()
  })

  it('drops a pending refresh when the page lets go', () => {
    vi.useFakeTimers()
    const rpc = new FakeRpc()
    const run = vi.fn()
    const off = onUsageChanged(rpc.asClient(), run)
    rpc.emit('sessions.changed', {})
    vi.advanceTimersByTime(SESSIONS_CHANGED_THROTTLE_MS + 1)
    rpc.emit('sessions.changed', {})
    off()
    vi.advanceTimersByTime(USAGE_LIVE_THROTTLE_MS * 2)
    expect(run).toHaveBeenCalledTimes(1)
  })

  it('asks for every session’s changes and refetches the usage on one', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('main', 1, 100)]))
      .handle('sessions.subscribe', { subscribed: true })
      .handle('sessions.unsubscribe', { subscribed: false })
    const view = renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))
    const status = rpc.callsTo('usage.status').length
    const dailyCalls = rpc.callsTo('usage.daily').length

    act(() => rpc.emit('sessions.changed', { key: 'agent:main:webchat:a' }))

    await waitFor(() => expect(rpc.callsTo('usage.status').length).toBe(status + 1))
    expect(rpc.callsTo('usage.daily').length).toBe(dailyCalls + 1)
    view.unmount()
    await waitFor(() => expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1))
  })

  it('lets go of the subscription while the tab is hidden, and asks again when shown', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('main', 1, 100)]))
      .handle('sessions.subscribe', { subscribed: true })
      .handle('sessions.unsubscribe', { subscribed: false })
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))

    setVisibility('hidden')
    await waitFor(() => expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1))
    const status = rpc.callsTo('usage.status').length
    act(() => rpc.emit('sessions.changed', { key: 'agent:main:webchat:a' }))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(rpc.callsTo('usage.status')).toHaveLength(status)

    setVisibility('visible')
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(2))
    act(() => rpc.emit('sessions.changed', { key: 'agent:main:webchat:a' }))
    await waitFor(() => expect(rpc.callsTo('usage.status').length).toBeGreaterThan(status))
  })

  it('never cancels a usage fetch in flight to start another', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('main', 1, 100)]))
      .handle('sessions.subscribe', { subscribed: true })
    const queryClient = testQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    renderRoutes(webRoutes, { initialEntries: ['/usage'], rpc, queryClient })
    await screen.findByRole('heading', { name: 'By agent' })

    act(() => rpc.emit('sessions.changed', { key: 'agent:main:webchat:a' }))

    // The shell's own lists react to the event too; these are the page's.
    const usageCalls = () =>
      invalidate.mock.calls.filter(([filters]) => filters?.queryKey?.[0] === 'usage')
    await waitFor(() => expect(usageCalls()).toHaveLength(2))
    expect(usageCalls()).toEqual([
      [{ queryKey: ['usage', 'status'] }, { cancelRefetch: false }],
      [{ queryKey: ['usage', 'daily'] }, { cancelRefetch: false }],
    ])
  })

  it('still refreshes on events, without subscribing, on a gateway without sessions.subscribe', async () => {
    const rpc = shellRpc()
      .handle('usage.status', { sessions })
      .handle('usage.daily', () => daily([agent('main', 1, 100)]))
    rpc.methods = ['usage.status', 'usage.daily', 'sessions.list']
    renderShell('/usage', rpc)
    await screen.findByRole('heading', { name: 'By agent' })
    const status = rpc.callsTo('usage.status').length

    act(() => rpc.emit('sessions.changed', { key: 'agent:main:webchat:a' }))

    await waitFor(() => expect(rpc.callsTo('usage.status')).toHaveLength(status + 1))
    expect(rpc.callsTo('sessions.subscribe')).toHaveLength(0)
  })
})
