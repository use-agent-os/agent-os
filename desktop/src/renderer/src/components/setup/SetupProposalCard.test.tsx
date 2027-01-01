import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  act,
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement, ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { useConnection } from '@/stores/connection'
import { makeProposal, NOW } from '@/test/setup-proposals'
import { pressClock } from '~/test/press-clock'
import { SetupProposalCard } from './SetupProposalCard'
import { SetupProposalDock } from './SetupProposalDock'

type Call = { method: string; params: Record<string, unknown> }

/** The restart row reads the gateway's `status` through react-query. */
let queryClient = new QueryClient()
function Queries({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}
const render = (ui: ReactElement) => rtlRender(ui, { wrapper: Queries })

function fakeRpc(answers: Record<string, unknown | (() => unknown)> = {}) {
  const calls: Call[] = []
  const rpc = {
    calls,
    call: vi.fn(async (method: string, params: Record<string, unknown> = {}) => {
      calls.push({ method, params })
      const answer = answers[method]
      if (answer === undefined) throw new Error(`no handler for ${method}`)
      return typeof answer === 'function' ? (answer as () => unknown)() : answer
    }),
    on: () => () => undefined,
    methods: null,
    state: 'connected',
  }
  return rpc as typeof rpc & WsRpcClient
}

/** The decisions, without the read the code card makes for its channels. */
const decisions = (calls: Call[]) => calls.filter((c) => c.method !== 'setup.approvers.list')

function standing(proved: boolean) {
  noteOperatorHello({
    auth: { operator: { proved, via: proved ? null : 'unbound', presented: false } },
  })
}

function mount(proposal: SetupProposal, rpc = fakeRpc()) {
  render(
    <RpcContext.Provider value={rpc}>
      <SetupProposalCard proposal={proposal} />
    </RpcContext.Provider>,
  )
  return rpc
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: NOW })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  useConnection.setState({ state: 'disconnected' })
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

describe('desktop SetupProposalCard', () => {
  it('sets the agent’s words apart as plain text and shows risks, operations, affected and diff', () => {
    standing(true)
    const summary = '<img src=x onerror=alert(1)> **not bold**'
    const { container } = render(
      <RpcContext.Provider value={fakeRpc()}>
        <SetupProposalCard proposal={makeProposal({ summary })} />
      </RpcContext.Provider>,
    )
    expect(screen.getByText(summary)).toBeInTheDocument()
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByRole('group', { name: /not verified/i })).toBeInTheDocument()
    const risks = screen.getByRole('region', { name: 'Check before approving' })
    expect(risks).toHaveTextContent('moves telegram group=-100123 from main')
    expect(screen.getByText('Route a chat to an agent')).toBeInTheDocument()
    const diff = screen.getByRole('region', { name: 'Exact changes' })
    expect(within(diff).getByLabelText('Before')).toBeInTheDocument()
    expect(within(diff).getByLabelText('After')).toBeInTheDocument()
  })

  it("lists a custom team's roles, coordinator first, each persona folded in full", () => {
    standing(true)
    const persona = '<b>Brand-first</b>\nand decisive.'
    mount(
      makeProposal({
        operations: [
          {
            op: 'team.create',
            roles: [
              { id: 'cmo', name: 'CMO', persona, avatar: '📣' },
              { id: 'seo', name: 'SEO', model: 'm-small', avatar: 'https://x.test/a.png' },
            ],
          },
        ],
      }),
    )
    const roles = screen.getByRole('list', { name: 'Roles of the new team' })
    const items = within(roles).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(within(items[0]!).getByText('Coordinator')).toBeInTheDocument()
    expect(within(items[1]!).getByText('m-small', { exact: false })).toBeInTheDocument()
    expect(roles.querySelector('img[src^="https://x.test"]')).toBeNull()
    const folded = within(items[0]!).getByText('Persona (SOUL.md)').closest('details')!
    expect(folded.open).toBe(false)
    expect(folded.querySelector('.sp__seed-text')?.textContent).toBe(persona)
    expect(folded.querySelector('b')).toBeNull()
  })

  it('approves with the id and content hash when this app is the operator', async () => {
    standing(true)
    const proposal = makeProposal()
    const rpc = fakeRpc({
      'setup.proposals.approve': { proposal: { ...proposal, status: 'applied', result: {} } },
    })
    mount(proposal, rpc)
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(decisions(rpc.calls)).toEqual([
        { method: 'setup.proposals.approve', params: { id: 'sp_demo0001', contentHash: 'hash-1' } },
      ]),
    )
  })

  it('cannot decide when the connection is not the operator, and says so', () => {
    standing(false)
    mount(makeProposal())
    expect(screen.getByText('This app cannot act as the gateway owner')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled()
  })

  it('denies with a reason', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const proposal = makeProposal()
    const rpc = fakeRpc({ 'setup.proposals.deny': { proposal: { ...proposal, status: 'denied' } } })
    const hand = pressClock()
    mount(proposal, rpc)
    hand.pause()
    await user.click(screen.getByRole('button', { name: 'Deny' }))
    await user.type(screen.getByLabelText(/reason/i), 'wrong group')
    hand.pause()
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    expect(decisions(rpc.calls)).toEqual([
      { method: 'setup.proposals.deny', params: { id: 'sp_demo0001', reason: 'wrong group' } },
    ])
  })

  it('counts down, and an applied card that needs a restart offers the safe one', async () => {
    standing(true)
    mount(makeProposal({ expiresAt: NOW + 61_000 }))
    expect(screen.getByText('1:01')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(screen.getByText('0:59')).toBeInTheDocument()
  })

  it('offers the safe restart after an apply that needs one', async () => {
    standing(true)
    const rpc = fakeRpc({ 'gateway.restart': { accepted: true } })
    mount(makeProposal({ status: 'applied', result: { restartRequired: true } }), rpc)
    expect(screen.getByText('Restart required')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Restart now' }))
    await waitFor(() =>
      expect(decisions(rpc.calls)).toEqual([
        {
          method: 'gateway.restart',
          params: { mode: 'safe', reason: 'setup', key: 'agent:main:web-1' },
        },
      ]),
    )
  })

  it('says what happened for denied, expired and stale', () => {
    standing(true)
    const cases: [Partial<SetupProposal>, RegExp][] = [
      [{ status: 'denied', result: { reason: 'wrong group' } }, /Reason: wrong group/],
      [{ expiresAt: NOW - 1 }, /Nobody decided in time/],
      [
        { status: 'failed', result: { error: { code: 'stale_revision', message: 'moved' } } },
        /configuration changed after the agent asked/,
      ],
    ]
    for (const [overrides, text] of cases) {
      const view = render(
        <RpcContext.Provider value={fakeRpc()}>
          <SetupProposalCard proposal={makeProposal(overrides)} />
        </RpcContext.Provider>,
      )
      expect(view.container).toHaveTextContent(text)
      view.unmount()
    }
  })
})

describe('requests from chat channels', () => {
  it('says a console-only request is approved here, and offers no code for it', async () => {
    standing(true)
    const rpc = fakeRpc({ 'setup.approvers.list': { codeChannels: [] } })
    mount(makeProposal({ requiresConsole: true }), rpc)
    expect(screen.getByText('Approve here: chat channels can’t approve this')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
    expect(rpc.calls.filter((c) => c.method === 'setup.approvers.list')).toHaveLength(0)
  })

  it('names the chat approver and the channel on a decided card', () => {
    standing(true)
    mount(
      makeProposal({
        status: 'applied',
        decidedBy: { kind: 'operator', surface: 'channel', channel: 'tg', senderId: '4242' },
      }),
    )
    expect(screen.getByTestId('decided-by')).toHaveTextContent('Approved by 4242 on tg')
  })

  it('words setup.console_required', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = fakeRpc({
      'setup.proposals.approve': () => {
        throw Object.assign(new Error('x'), { code: 'setup.console_required' })
      },
      'setup.proposals.get': { proposal: makeProposal() },
    })
    mount(makeProposal(), rpc)
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/only be decided in the console/i)
  })

  it('mints an email code, shows it once and forgets it', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = fakeRpc({
      'setup.approvers.list': { codeChannels: [{ channel: 'mail', approvers: ['a@example.com'] }] },
      'setup.proposals.code': {
        proposalId: 'sp_demo0001',
        channel: 'mail',
        approver: 'a@example.com',
        code: 'ABCD-EFGH',
        command: '/approve-setup sp_demo0001 ABCD-EFGH',
        expiresAt: NOW + 600_000,
        attempts: 5,
      },
    })
    mount(makeProposal(), rpc)
    await user.click(await screen.findByRole('button', { name: 'Get a code' }))
    expect(await screen.findByTestId('approval-code')).toHaveTextContent('ABCD-EFGH')
    expect(document.body).toHaveTextContent('Shown once')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    expect(screen.queryByTestId('approval-code')).toBeNull()
  })

  it('keeps sensitive settings of a new agent open, and marks a field the diff does not carry', () => {
    standing(true)
    const lines = Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`k${i}`, `v${i}`]))
    mount(
      makeProposal({
        operations: [{ op: 'agent.create', agent_id: 'scout', name: 'Scout', role: 'researcher' }],
        changes: [
          {
            path: 'agents.scout',
            before: null,
            after: { id: 'scout', name: 'Scout', ...lines, tools: ['bash'] },
          },
        ],
      }),
    )
    expect(document.querySelector('details.sp__diff, details[data-kind]')).toHaveAttribute('open')
    const ops = screen.getByRole('region', { name: 'What it asks for' })
    expect(within(ops).getByText('role').closest('.sp__chip')).toHaveAttribute('data-unwritten')
    expect(within(ops).getByText('name').closest('.sp__chip')).not.toHaveAttribute('data-unwritten')
  })
})

describe('SetupProposalDock', () => {
  it('shows only this chat’s requests, and nothing on a gateway without the methods', () => {
    standing(true)
    const mine = makeProposal({ id: 'mine' })
    const other = makeProposal({
      id: 'other',
      requester: { agentId: 'x', sessionKey: 'agent:x:1', callerKind: null },
    })
    useSetupProposals.setState({ supported: true, items: { mine, other } })
    const view = render(
      <RpcContext.Provider value={fakeRpc()}>
        <SetupProposalDock sessionKey="agent:main:web-1" />
      </RpcContext.Provider>,
    )
    expect(view.container.querySelectorAll('article')).toHaveLength(1)
    useSetupProposals.setState({ supported: false })
    view.rerender(
      <RpcContext.Provider value={fakeRpc()}>
        <SetupProposalDock sessionKey="agent:main:web-1" />
      </RpcContext.Provider>,
    )
    expect(view.container).toBeEmptyDOMElement()
  })
})

describe('desktop applied card', () => {
  const applied = (overrides: Partial<SetupProposal> = {}) =>
    makeProposal({
      id: 'sp_auto0001',
      status: 'applied',
      kind: 'proposal',
      decidedAt: NOW,
      decidedBy: { kind: 'operator', connId: 'auto:desktop', surface: 'auto', origin: 'desktop' },
      result: { warnings: [], restartRequired: false },
      ...overrides,
    })

  it('says it applied at once from this app, lists the changes and offers Undo, not Approve', () => {
    standing(true)
    mount(applied())
    expect(screen.getByRole('heading', { name: 'Applied' })).toBeInTheDocument()
    expect(screen.getByText(/You asked main in this app; it applied this at once/)).toBeVisible()
    expect(screen.getByRole('region', { name: 'What changed' })).toHaveTextContent(
      'research-coordinator',
    )
    expect(screen.getByRole('button', { name: 'Undo' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it('offers no Undo for a proposal that only wrote persona files', () => {
    standing(true)
    mount(
      applied({
        changes: [],
        operations: [{ op: 'agent.persona.set', agent_id: 'ops', persona: 'Dry.' }],
      }),
    )
    expect(screen.getByRole('heading', { name: 'Applied' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull()
  })

  it('offers the restart when the change needs one', async () => {
    standing(true)
    vi.useRealTimers()
    const rpc = fakeRpc({ 'gateway.restart': { ok: true } })
    mount(applied({ result: { restartRequired: true } }), rpc)
    await userEvent.click(screen.getByRole('button', { name: 'Restart now' }))
    expect(rpc.calls.map((c) => c.method)).toContain('gateway.restart')
  })

  it('says the gateway restarted, not Restart now, once it booted after the change', async () => {
    standing(true)
    useConnection.setState({ state: 'connected' })
    // Booted 30s ago; the change was applied a minute ago.
    const rpc = fakeRpc({ status: { version: 'x', uptime_ms: 30_000 } })
    mount(applied({ decidedAt: NOW - 60_000, result: { restartRequired: true } }), rpc)
    expect(await screen.findByText('Gateway restarted')).toBeInTheDocument()
    expect(screen.getByText('The changes are in effect.')).toBeInTheDocument()
    expect(screen.queryByText('Restart required')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Restart now' })).toBeNull()
  })

  it('still offers the restart while the gateway has not booted since the change', async () => {
    standing(true)
    useConnection.setState({ state: 'connected' })
    // Up for an hour; the change was applied a minute ago.
    const rpc = fakeRpc({ status: { version: 'x', uptime_ms: 3_600_000 } })
    mount(applied({ decidedAt: NOW - 60_000, result: { restartRequired: true } }), rpc)
    await waitFor(() => expect(rpc.calls.map((c) => c.method)).toContain('status'))
    expect(screen.getByRole('button', { name: 'Restart now' })).toBeEnabled()
    expect(screen.queryByText('Gateway restarted')).toBeNull()
  })

  it('undoes through the gateway and then reads as undone with the kept workspaces', async () => {
    standing(true)
    vi.useRealTimers()
    const proposal = applied()
    const undo = {
      ...applied({ id: 'sp_undo0001', kind: 'revert', revertOf: proposal.id }),
      result: { restartRequired: false, keptWorkspaces: { 'research-coordinator': '/w/rc' } },
    }
    const rpc = fakeRpc({
      'setup.proposals.revert': { proposal: undo },
      'setup.proposals.get': { proposal: { ...proposal, revertedBy: undo.id } },
    })
    useSetupProposals.getState().upsert(proposal)
    render(
      <RpcContext.Provider value={rpc}>
        <SetupProposalDock sessionKey={proposal.requester.sessionKey ?? ''} />
      </RpcContext.Provider>,
    )
    useSetupProposals.getState().setSupported(true)

    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))

    await waitFor(() =>
      expect(screen.getAllByText(/The previous settings are back/).length).toBeGreaterThan(0),
    )
    expect(rpc.calls.find((c) => c.method === 'setup.proposals.revert')?.params).toEqual({
      id: 'sp_auto0001',
    })
    expect(screen.getAllByTestId('kept-workspaces')[0]).toHaveTextContent('/w/rc')
    // The undo reads on the card it undid, not as a second card in the dock.
    expect(screen.getAllByRole('heading', { name: 'Undone' })).toHaveLength(1)
  })

  it('names the paths when the config changed since', async () => {
    standing(true)
    vi.useRealTimers()
    const rpc = fakeRpc({
      'setup.proposals.revert': () => {
        throw Object.assign(new Error('conflict'), {
          code: 'setup.revert_conflict',
          details: { conflicts: ['agents.research-coordinator.model was changed since'] },
        })
      },
      'setup.proposals.get': { proposal: applied() },
    })
    mount(applied(), rpc)
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('agents.research-coordinator.model was changed since')
  })

  it('cannot undo from an app that is not the operator', () => {
    standing(false)
    mount(applied())
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled()
  })
})
