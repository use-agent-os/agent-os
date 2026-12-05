import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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

function renderEdit(job: RawJob, onSubmit = vi.fn()) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <JobSheet
        state={{ kind: 'edit', job }}
        saving={false}
        onCancel={() => {}}
        onSubmit={onSubmit}
      />
    </QueryClientProvider>,
  )
  return onSubmit
}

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

const AGENT_JOB: RawJob = {
  id: 'j1',
  name: 'Digest',
  enabled: true,
  expression: '0 9 * * *',
  payloadKind: 'agent_turn',
  message: 'hi',
}
const modeRadio = (name: string) =>
  within(screen.getByRole('radiogroup', { name: 'Permissions' })).getByRole('radio', { name })
const sentPayload = (onSubmit: ReturnType<typeof vi.fn>) =>
  onSubmit.mock.calls[0]?.[0].payload as Record<string, unknown>

describe('JobSheet permission mode', () => {
  it('offers Default, Ask, Auto and Bypass permissions, and a new job sends no mode', () => {
    const onSubmit = renderSheet({ payloadKind: 'agent_turn' })
    const group = screen.getByRole('radiogroup', { name: 'Permissions' })
    expect(
      within(group)
        .getAllByRole('radio')
        .map((r) => r.textContent),
    ).toEqual(['Default', 'Ask', 'Auto', 'Bypass permissions'])
    expect(modeRadio('Default')).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    // No mode and no legacy token: the gateway gives the job the owner's mode.
    expect(sentPayload(onSubmit)).not.toHaveProperty('permissionMode')
    expect(sentPayload(onSubmit)).not.toHaveProperty('elevated')
  })

  it('sends the chosen mode as permissionMode', () => {
    const onSubmit = renderSheet({ payloadKind: 'agent_turn' })
    fireEvent.click(modeRadio('Bypass permissions'))
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(sentPayload(onSubmit).permissionMode).toBe('bypass')
    expect(sentPayload(onSubmit)).not.toHaveProperty('elevated')
  })

  it('never copies a mode from the job being duplicated', () => {
    renderSheet({ payloadKind: 'agent_turn', permissionMode: 'bypass', elevated: 'full' })
    expect(modeRadio('Default')).toHaveAttribute('aria-checked', 'true')
  })

  it('shows the job mode on edit and sends only a change', () => {
    // The legacy token `bypass` next to it is Auto, not Bypass permissions.
    const job = { ...AGENT_JOB, permissionMode: 'auto', elevated: 'bypass' }
    const untouched = renderEdit(job)
    expect(modeRadio('Auto')).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(sentPayload(untouched)).not.toHaveProperty('permissionMode')
    expect(sentPayload(untouched)).not.toHaveProperty('elevated')
    cleanup()

    const cleared = renderEdit(job)
    fireEvent.click(modeRadio('Default'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(sentPayload(cleared).permissionMode).toBe('default')
  })

  it('has no mode for a job that runs no agent turn', () => {
    const onSubmit = renderEdit({ ...AGENT_JOB, permissionMode: 'ask' })
    fireEvent.click(screen.getByRole('radio', { name: 'Reminder' }))
    expect(screen.queryByRole('radiogroup', { name: 'Permissions' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(sentPayload(onSubmit).permissionMode).toBe('default')
  })
})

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
