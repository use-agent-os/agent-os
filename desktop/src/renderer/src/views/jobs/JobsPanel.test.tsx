import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { JobsPanel } from './JobsPanel'

const QUOTA = {
  now: 1_800_000_000,
  deferPct: 90,
  harnesses: [
    {
      harness: 'codex',
      accounts: [
        {
          harness: 'codex',
          account: 'default',
          plan: 'plus',
          observed_at: 1_800_000_000 - 60,
          stale: false,
          windows: [
            {
              window: 'weekly',
              used_pct: 96,
              resets_at: 1_800_000_000 + 3 * 86_400,
              observed_at: 1_800_000_000 - 60,
              source: 'codex session token_count',
              stale: false,
            },
          ],
        },
      ],
    },
  ],
}

type Handler = (...args: unknown[]) => void
const handlers = new Map<string, Set<Handler>>()
const rpc = {
  call: vi.fn(async (method: string) =>
    method === 'cron.list' ? [] : method === 'usage.quota' ? QUOTA : {},
  ),
  waitForConnection: vi.fn(async () => {}),
  on: (event: string, handler: Handler) => {
    if (!handlers.has(event)) handlers.set(event, new Set())
    handlers.get(event)!.add(handler)
    return () => handlers.get(event)?.delete(handler)
  },
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

const listCalls = () => rpc.call.mock.calls.filter(([m]) => m === 'cron.list').length

beforeEach(() => {
  handlers.clear()
  rpc.call.mockClear()
  useUi.setState({ jobsOpen: true })
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } })
})
afterEach(() => useUi.setState({ jobsOpen: false }))

describe('JobsPanel', () => {
  it('reads the list on a finished run, then once more when its health is recorded', async () => {
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <JobsPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await waitFor(() => expect(listCalls()).toBe(1))
    handlers.get('cron.run.finished')?.forEach((h) => h({ jobId: 'j1', success: false }))
    await waitFor(() => expect(listCalls()).toBe(2))
    // The event precedes the run record; one settle read follows it.
    await waitFor(() => expect(listCalls()).toBe(3), { timeout: 3000 })
  })

  it('shows the subscription windows scheduled runs wait on', async () => {
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <JobsPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    const card = within(await screen.findByRole('region', { name: 'Subscription windows' }))
    expect(await card.findByText('Codex · plus')).toBeInTheDocument()
    expect(card.getByText('96% used')).toBeInTheDocument()
    expect(card.getByText('resets in 3d 0h')).toBeInTheDocument()
    expect(card.getByText('Scheduled runs wait for the reset at 90% used.')).toBeInTheDocument()
  })

  it('duplicates the interval, date and delivery of a job, not the defaults', async () => {
    const HOURLY = {
      id: 'j1',
      name: 'Feed check',
      enabled: true,
      payloadKind: 'reminder',
      message: 'look',
      scheduleKind: 'every',
      scheduleRaw: '7200',
      delivery: { mode: 'channel', channelName: 'telegram', channelId: '42' },
    }
    const ONCE = {
      ...HOURLY,
      id: 'j2',
      name: 'Launch',
      scheduleKind: 'at',
      scheduleRaw: '2099-05-18T09:00:00+00:00',
      delivery: { mode: 'none' },
    }
    const saved: Record<string, unknown>[] = []
    rpc.call.mockImplementation((async (method: string, params: Record<string, unknown>) => {
      if (method === 'cron.create') saved.push(params)
      return method === 'cron.list' ? [HOURLY, ONCE] : method === 'usage.quota' ? QUOTA : {}
    }) as never)
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <JobsPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    const duplicate = async (name: string) => {
      fireEvent.click(await screen.findByRole('option', { name: new RegExp(name) }))
      fireEvent.click(await screen.findByRole('button', { name: 'Duplicate' }))
      const sheet = within(await screen.findByRole('dialog', { name: 'New job' }))
      fireEvent.click(sheet.getByRole('button', { name: 'Create' }))
    }

    await duplicate('Feed check')
    await waitFor(() => expect(saved).toHaveLength(1))
    expect(saved[0]).toMatchObject({
      name: 'Feed check copy',
      schedule: { kind: 'every', every_seconds: 7200 },
      delivery: { mode: 'announce', channelName: 'telegram', to: '42' },
    })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'New job' })).toBeNull())

    await duplicate('Launch')
    await waitFor(() => expect(saved).toHaveLength(2))
    expect(saved[1]).toMatchObject({
      name: 'Launch copy',
      schedule: { kind: 'at', at: '2099-05-18T09:00:00+00:00' },
    })
  })
})
