import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { JobDetail } from './JobDetail'

const RUNS = [
  { id: 'r2', status: 'deferred', success: true, started_at: 1_800_000_000_000 },
  { id: 'r1', status: 'ok', success: true, started_at: 1_799_999_000_000 },
]
const rpc = {
  call: vi.fn(async (method: string) => (method === 'cron.runs' ? { runs: RUNS } : {})),
  waitForConnection: vi.fn(async () => {}),
  on: () => () => {},
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

describe('JobDetail', () => {
  it('shows a run held back for a quota window as deferred, not as succeeded', async () => {
    const noop = () => {}
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <JobDetail
            job={{ id: 'j1', name: 'nightly', schedule: '0 3 * * *' }}
            busy={false}
            running={false}
            onRun={noop}
            onToggle={noop}
            onEdit={noop}
            onDuplicate={noop}
            onDelete={noop}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    const deferred = await screen.findByText('Deferred')
    expect(deferred.closest('li')).toHaveAttribute('data-deferred', 'true')
    expect(screen.getAllByText('Succeeded')).toHaveLength(1)
  })
})
