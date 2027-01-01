import '@/test/web'
import { act, configure, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { useConnection } from '@/stores/connection'
import { makeProposal } from '@/test/setup-proposals'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'

// Settings › Agents on a console that has or has not proved the operator.

// The page loads its own chunk, which takes a busy machine over a second.
vi.setConfig({ testTimeout: 20_000 })
configure({ asyncUtilTimeout: 5_000 })

beforeEach(() => {
  resetShellState()
  useSetupProposals.getState().reset()
  useOperatorStanding.setState({
    known: false,
    proved: false,
    via: null,
    presented: false,
    linkInvalid: false,
  })
})

const agents = () =>
  shellRpc()
    .handle('agents.list', { agents: [{ id: 'main', name: 'main', type: 'builtin' }] })
    .handle('agents.create', {})
    .handle('setup.proposals.deny', { proposal: makeProposal({ status: 'denied' }) })

describe('Agents without operator proof', () => {
  it('reads agents but cannot write them, says why once and offers to unlock', async () => {
    noteOperatorHello({ auth: { operator: { proved: false, via: 'unbound', presented: false } } })
    renderShell('/settings/agents', agents())
    expect(await screen.findByRole('button', { name: 'New agent' })).toBeDisabled()
    const main = screen.getByRole('main')
    const notice = within(main).getByText(/Unlock this browser to edit agents/)
    // In the section's own column, beside its cards, and no form until it is asked for.
    const card = await screen.findByRole('link', { name: 'Chat' })
    expect(card.closest('ul')!.parentElement).toContainElement(notice)
    expect(screen.queryByLabelText('Owner secret')).toBeNull()
    await userEvent.click(within(main).getByRole('button', { name: 'Unlock' }))
    // The shell's one dialog, not a form of the section's own.
    expect(await screen.findAllByLabelText('Owner secret')).toHaveLength(1)
  })

  it('writes as before on a console that proved the operator, and on a gateway that does not report it', async () => {
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
    const { unmount } = renderShell('/settings/agents', agents())
    expect(await screen.findByRole('button', { name: 'New agent' })).toBeEnabled()
    unmount()
    noteOperatorHello({ auth: {} })
    renderShell('/settings/agents', agents())
    expect(await screen.findByRole('button', { name: 'New agent' })).toBeEnabled()
  })
})

describe('Agents while the gateway is away', () => {
  it('names that, and offers no unlock', async () => {
    noteOperatorHello({ auth: { operator: { proved: false, via: 'unbound', presented: false } } })
    const rpc = agents()
    renderShell('/settings/agents', rpc)
    await screen.findByRole('button', { name: 'Unlock' })
    act(() => useConnection.getState().setState('disconnected'))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Unlock' })).toBeNull(), {
      timeout: 5000,
    })
    expect(screen.getByRole('button', { name: 'New agent' })).toBeDisabled()
  })
})

describe('Edit from a setup request', () => {
  it('opens the new-agent form with what the agent asked for, and denies the request once saved', async () => {
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
    const proposal = makeProposal({
      operations: [
        {
          op: 'agent.create',
          agent_id: 'scout',
          name: 'Scout',
          description: 'Finds things',
          role: 'researcher',
        },
      ],
    })
    useSetupProposals.setState({ supported: true, items: { [proposal.id]: proposal } })
    const rpc = agents()
    renderShell(`/settings/agents?proposal=${proposal.id}`, rpc)
    const user = userEvent.setup()
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Prefilled from setup request sp_demo0001')
    expect(dialog).toHaveTextContent('role')
    expect(screen.getByDisplayValue('scout')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Scout')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /create/i }))
    await waitFor(() => expect(rpc.callsTo('agents.create')).toHaveLength(1))
    expect(rpc.callsTo('agents.create')[0]).toEqual({
      id: 'scout',
      name: 'Scout',
      description: 'Finds things',
    })
    await waitFor(() =>
      expect(rpc.callsTo('setup.proposals.deny')).toEqual([
        { id: 'sp_demo0001', reason: 'Edited and applied by the gateway owner' },
      ]),
    )
  })
})

describe('Edit when the deny does not land', () => {
  it('tells the operator the request is still open, and re-reads it', async () => {
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
    const proposal = makeProposal({
      operations: [{ op: 'agent.create', agent_id: 'scout', name: 'Scout' }],
    })
    useSetupProposals.setState({ supported: true, items: { [proposal.id]: proposal } })
    const rpc = shellRpc()
      .handle('agents.list', { agents: [{ id: 'main', name: 'main', type: 'builtin' }] })
      .handle('agents.create', {})
      .handle('setup.proposals.deny', () => {
        throw Object.assign(new Error('already decided'), { code: 'setup.already_decided' })
      })
      .handle('setup.proposals.get', { proposal: { ...proposal, status: 'denied' } })
    renderShell(`/settings/agents?proposal=${proposal.id}`, rpc)
    const user = userEvent.setup()
    await screen.findByRole('dialog')
    await user.click(screen.getByRole('button', { name: /create/i }))
    await waitFor(() => expect(rpc.callsTo('setup.proposals.get')).toHaveLength(1))
    expect(await screen.findByText(/could not be closed/)).toBeInTheDocument()
  })

  it('opens no prefilled form for a request with a second operation', async () => {
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
    const proposal = makeProposal({
      operations: [
        { op: 'agent.create', agent_id: 'scout', name: 'Scout' },
        { op: 'binding.add', agent_id: 'scout', match: { channel: 'telegram' } },
      ],
    })
    useSetupProposals.setState({ supported: true, items: { [proposal.id]: proposal } })
    renderShell(`/settings/agents?proposal=${proposal.id}`, agents())
    expect(await screen.findByRole('button', { name: 'New agent' })).toBeEnabled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('lists every field of the request the form cannot carry', async () => {
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: true } } })
    const proposal = makeProposal({
      operations: [
        { op: 'agent.create', agent_id: 'scout', name: 'Scout', description: 'd', model: 'm' },
      ],
    })
    useSetupProposals.setState({ supported: true, items: { [proposal.id]: proposal } })
    renderShell(`/settings/agents?proposal=${proposal.id}`, agents())
    const dialog = await screen.findByRole('dialog')
    expect(screen.getByLabelText('Description')).toHaveValue('d')
    expect(dialog).toHaveTextContent('no input for: model')
  })
})
