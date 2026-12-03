import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConnection } from '@/stores/connection'
import type { RawJob } from '@/views/cron/logic'
import { JobSheet } from './JobSheet'

const rpc = {
  call: vi.fn(async (method: string) =>
    method === 'agents.list'
      ? {
          agents: [{ id: 'main', name: 'Main' }, { id: 'ops', name: 'Ops desk' }, { id: 'scout' }],
        }
      : {},
  ),
  waitForConnection: vi.fn(async () => {}),
  on: () => () => {},
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

beforeEach(() => {
  rpc.call.mockClear()
  useConnection.setState({ state: 'connected' })
})

function renderSheet(template: Partial<RawJob>, onSubmit = vi.fn()) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <JobSheet
        state={{ kind: 'create', template: { name: 'Digest', message: 'hi', ...template } }}
        saving={false}
        onCancel={() => {}}
        onSubmit={onSubmit}
      />
    </QueryClientProvider>,
  )
  return onSubmit
}

const agentSelect = () => screen.getByRole('combobox', { name: 'Agent' }) as HTMLSelectElement
const optionLabels = () => Array.from(agentSelect().options).map((o) => `${o.value}:${o.text}`)

describe('JobSheet agent picker', () => {
  it('lists the registry agents and saves the one picked', async () => {
    const onSubmit = renderSheet({})
    await waitFor(() =>
      expect(optionLabels()).toEqual(['main:Main', 'ops:Ops desk', 'scout:scout']),
    )
    expect(agentSelect().value).toBe('main')

    fireEvent.change(agentSelect(), { target: { value: 'ops' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit.mock.calls[0]?.[0].payload.agentId).toBe('ops')
  })

  it('keeps an agent the registry does not list', async () => {
    const onSubmit = renderSheet({ agentId: 'retired' })
    await waitFor(() => expect(optionLabels()).toContain('scout:scout'))
    expect(optionLabels()).toContain('retired:retired')
    expect(agentSelect().value).toBe('retired')

    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(onSubmit.mock.calls[0]?.[0].payload.agentId).toBe('retired')
  })
})
