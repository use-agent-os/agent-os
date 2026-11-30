import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { makeProposal, NOW } from '@/test/setup-proposals'
import { SetupProposalCard } from './SetupProposalCard'
import { SetupProposalDock } from './SetupProposalDock'

type Call = { method: string; params: Record<string, unknown> }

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
  useSetupProposals.getState().reset()
  useOperatorStanding.setState({ known: false, proved: false, via: null, presented: false })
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

  it('approves with the id and content hash when this app is the operator', async () => {
    standing(true)
    const proposal = makeProposal()
    const rpc = fakeRpc({
      'setup.proposals.approve': { proposal: { ...proposal, status: 'applied', result: {} } },
    })
    mount(proposal, rpc)
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(rpc.calls).toEqual([
        { method: 'setup.proposals.approve', params: { id: 'sp_demo0001', contentHash: 'hash-1' } },
      ]),
    )
  })

  it('cannot decide when the connection is not the operator, and says so', () => {
    standing(false)
    mount(makeProposal())
    expect(screen.getByText('This app is not the operator of this gateway')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled()
  })

  it('denies with a reason', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const proposal = makeProposal()
    const rpc = fakeRpc({ 'setup.proposals.deny': { proposal: { ...proposal, status: 'denied' } } })
    mount(proposal, rpc)
    await user.click(screen.getByRole('button', { name: 'Deny' }))
    await user.type(screen.getByLabelText(/reason/i), 'wrong group')
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    expect(rpc.calls).toEqual([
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
      expect(rpc.calls).toEqual([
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
