import '@/test/web'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { FakeRpc } from '@/test/fake-rpc'
import { makeProposal, NOW } from '@/test/setup-proposals'
import { answersFree, testQueryClient, WebTestProviders } from '@/test/render-web'
import { AppliedSetupCard, isAppliedCard } from './AppliedSetupCard'
import { SetupToolCard } from './SetupToolCard'

function standing(proved: boolean) {
  noteOperatorHello({
    auth: { operator: { proved, via: proved ? null : 'unbound', presented: false } },
  })
}

/** What the gateway sends for a proposal it applied at once from the operator's console. */
function applied(overrides: Partial<SetupProposal> = {}): SetupProposal {
  return makeProposal({
    id: 'sp_auto0001',
    status: 'applied',
    kind: 'proposal',
    decidedAt: NOW,
    decidedBy: { kind: 'operator', connId: 'auto:console', surface: 'auto', origin: 'console' },
    result: { warnings: [], restartRequired: false, applied: [] },
    ...overrides,
  })
}

function mount(proposal: SetupProposal, rpc = new FakeRpc(), tool = false) {
  useSetupProposals.getState().upsert(proposal)
  useSetupProposals.getState().setSupported(true)
  const view = render(
    <WebTestProviders rpc={rpc} queryClient={testQueryClient()}>
      <MemoryRouter>
        {tool ? (
          <SetupToolCard proposalId={proposal.id} />
        ) : (
          <AppliedSetupCard proposal={proposal} />
        )}
      </MemoryRouter>
    </WebTestProviders>,
  )
  return { rpc, ...view }
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: NOW })
  useSetupProposals.getState().reset()
  useOperatorStanding.setState({
    known: false,
    proved: false,
    via: null,
    presented: false,
    linkInvalid: false,
  })
})
afterEach(() => vi.useRealTimers())

describe('which proposals read as applied at once', () => {
  it('is an applied proposal the gateway decided itself, or the undo of one', () => {
    expect(isAppliedCard(applied())).toBe(true)
    expect(isAppliedCard(applied({ decidedBy: { surface: 'control' } }))).toBe(false)
    expect(isAppliedCard(applied({ status: 'pending', decidedBy: null }))).toBe(false)
    expect(
      isAppliedCard(
        applied({ kind: 'revert', revertOf: 'sp_x', decidedBy: { surface: 'control' } }),
      ),
    ).toBe(true)
  })

  it('renders as the applied card in the transcript, not as an approval request', () => {
    standing(true)
    mount(applied(), new FakeRpc(), true)
    expect(screen.getByRole('heading', { name: 'Applied' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Deny' })).toBeNull()
  })
})

describe('an applied card', () => {
  it('says what was asked and where, labels the agent’s words, and lists what changed', () => {
    standing(true)
    mount(applied())
    expect(
      screen.getByText(/You asked main in this console; it applied this at once/),
    ).toBeVisible()
    expect(screen.getByRole('group', { name: /not verified/i })).toHaveTextContent(
      'Set up a research team and route the work group to it',
    )
    const changes = screen.getByRole('region', { name: 'What changed' })
    expect(changes).toHaveTextContent('research-coordinator')
    expect(changes).toHaveTextContent('telegram group=-100123')
  })

  it.each([
    ['desktop', /the desktop app/],
    ['cli', /the terminal/],
    ['channel_dm', /a chat with the bot/],
  ])('says it came from %s', (origin, text) => {
    standing(true)
    mount(applied({ decidedBy: { kind: 'operator', connId: 'auto', surface: 'auto', origin } }))
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it('offers the restart when one is needed', async () => {
    standing(true)
    const rpc = new FakeRpc().handle('gateway.restart', { ok: true })
    mount(applied({ result: { restartRequired: true, applied: [] } }), rpc)
    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole('button', { name: 'Restart now' }))
    expect(rpc.callsTo('gateway.restart')).toEqual([
      { mode: 'safe', reason: 'setup', key: 'agent:main:web-1' },
    ])
  })

  it('has no restart banner when none is needed', () => {
    standing(true)
    mount(applied())
    expect(screen.queryByRole('button', { name: 'Restart now' })).toBeNull()
  })
})

describe('Undo', () => {
  it('is not offered for a proposal that only wrote persona files', () => {
    standing(true)
    mount(
      applied({
        changes: [],
        operations: [{ op: 'agent.persona.set', agent_id: 'ops', persona: 'Dry.' }],
      }),
    )

    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
  })

  it('asks the gateway to revert and then shows the card as undone', async () => {
    standing(true)
    const proposal = applied()
    const undo = {
      ...applied({ id: 'sp_undo0001', kind: 'revert', revertOf: proposal.id }),
      result: {
        restartRequired: false,
        keptWorkspaces: {
          'research-coordinator': '/home/u/.agentos/workspaces/research-coordinator',
        },
      },
    }
    const rpc = new FakeRpc()
      .handle('setup.proposals.revert', { proposal: undo, restartRequired: false })
      .handle('setup.proposals.get', { proposal: { ...proposal, revertedBy: undo.id } })
    mount(proposal, rpc, true)

    await answersFree()
    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole('button', { name: 'Undo' }))

    await waitFor(() => expect(screen.getByText(/The previous settings are back/)).toBeVisible())
    expect(rpc.callsTo('setup.proposals.revert')).toEqual([{ id: 'sp_auto0001' }])
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
    expect(screen.getByTestId('kept-workspaces')).toHaveTextContent('research-coordinator')
  })

  it('shows the undo’s restart, not the original change’s, once it is undone', () => {
    standing(true)
    useSetupProposals.getState().upsert(
      applied({
        id: 'sp_undo0001',
        kind: 'revert',
        revertOf: 'sp_auto0001',
        result: { restartRequired: false },
      }),
    )
    mount(applied({ revertedBy: 'sp_undo0001', result: { restartRequired: true } }))
    expect(screen.queryByRole('button', { name: 'Restart now' })).toBeNull()
  })

  it('names the paths when the config changed since, and stays undoable', async () => {
    standing(true)
    const rpc = new FakeRpc().handle('setup.proposals.revert', () => {
      throw Object.assign(new Error('conflict'), {
        code: 'setup.revert_conflict',
        details: { conflicts: ['agents.research-coordinator.model was changed since'] },
      })
    })
    rpc.handle('setup.proposals.get', { proposal: applied() })
    mount(applied(), rpc)

    await answersFree()
    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole('button', { name: 'Undo' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/changed since/)
    expect(alert).toHaveTextContent('agents.research-coordinator.model was changed since')
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled()
  })

  it('is disabled with a reason in a browser that has not unlocked approvals', () => {
    standing(false)
    mount(applied())
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled()
    expect(screen.getByText('Unlock approvals to undo')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Unlock' })).toBeEnabled()
  })

  it('is not offered on an undone proposal, and the undo itself reads as undone', () => {
    standing(true)
    mount(applied({ revertedBy: 'sp_undo0001' }))
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
    expect(screen.getByRole('heading', { name: 'Undone' })).toBeInTheDocument()
  })

  it('shows an agent’s undo as undone, naming what it undid', () => {
    standing(true)
    mount(applied({ id: 'sp_undo0002', kind: 'revert', revertOf: 'sp_auto0001' }))
    expect(screen.getByRole('heading', { name: 'Undone' })).toBeInTheDocument()
    expect(screen.getByText('Undid sp_auto0001.')).toBeVisible()
  })
})
