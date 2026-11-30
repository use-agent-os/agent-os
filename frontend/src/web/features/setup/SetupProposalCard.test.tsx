import '@/test/web'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { FakeRpc } from '@/test/fake-rpc'
import { makeProposal, NOW } from '@/test/setup-proposals'
import { testQueryClient, WebTestProviders } from '@/test/render-web'
import { SetupProposalCard } from './SetupProposalCard'

function standing(proved: boolean, extra: Record<string, unknown> = {}) {
  noteOperatorHello({
    auth: { operator: { proved, via: proved ? null : 'unbound', presented: false, ...extra } },
  })
}

function mount(proposal: SetupProposal, rpc = new FakeRpc()) {
  const router = createMemoryRouter(
    [{ path: '*', element: <SetupProposalCard proposal={proposal} /> }],
    { initialEntries: ['/'] },
  )
  const view = render(
    <WebTestProviders rpc={rpc} queryClient={testQueryClient()}>
      <RouterProvider router={router} />
    </WebTestProviders>,
  )
  return { rpc, router, ...view }
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: NOW })
  useSetupProposals.getState().reset()
  useOperatorStanding.setState({ known: false, proved: false, via: null, presented: false })
})
afterEach(() => vi.useRealTimers())

describe('a pending card', () => {
  it('shows the summary as plain, marked untrusted text, never as markup', () => {
    standing(true)
    const summary = '<img src=x onerror=alert(1)> **bold** [link](http://evil.example)'
    const { container } = mount(makeProposal({ summary }))
    const text = screen.getByText(summary)
    expect(text.tagName).toBe('P')
    expect(text.closest('[role="group"]')).toHaveAccessibleName(/not verified/i)
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('a[href="http://evil.example"]')).toBeNull()
  })

  it('shows the requester, the risks as a warning list, the operations, the affected and the diff', () => {
    standing(true)
    mount(makeProposal())
    expect(screen.getByText('main', { selector: 'strong' })).toBeInTheDocument()
    const risks = screen.getByRole('region', { name: /check before approving/i })
    expect(within(risks).getByText(/moves telegram group=-100123 from main/)).toBeInTheDocument()
    expect(screen.getByText('Create a team')).toBeInTheDocument()
    expect(screen.getByText('Route a chat to an agent')).toBeInTheDocument()
    const affected = screen.getByRole('region', { name: 'Affects' })
    expect(within(affected).getByText('research-coordinator')).toBeInTheDocument()
    expect(within(affected).getByText('telegram')).toBeInTheDocument()
    const diff = screen.getByRole('region', { name: 'Exact changes' })
    expect(within(diff).getAllByText('agent_id', { selector: '.sp-key' })).toHaveLength(2)
    expect(within(diff).getByLabelText('Before')).toBeInTheDocument()
    expect(within(diff).getByLabelText('After')).toBeInTheDocument()
  })

  it('counts down every second and turns urgent in the last minutes', async () => {
    standing(true)
    mount(makeProposal({ expiresAt: NOW + 4 * 60_000 + 3000 }))
    expect(screen.getByText('4:03')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(3000))
    expect(screen.getByText('4:00')).toBeInTheDocument()
    expect(document.querySelector('.sp-countdown')).toHaveAttribute('data-urgent')
  })

  it('approves with the id and content hash when the console is the operator', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const proposal = makeProposal()
    const rpc = new FakeRpc().handle('setup.proposals.approve', {
      proposal: { ...proposal, status: 'applied', result: { restartRequired: true } },
    })
    mount(proposal, rpc)
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    expect(rpc.callsTo('setup.proposals.approve')).toEqual([
      { id: 'sp_demo0001', contentHash: 'hash-1' },
    ])
    await waitFor(() =>
      expect(useSetupProposals.getState().items['sp_demo0001']?.status).toBe('applied'),
    )
  })

  it('denies with an optional reason', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const proposal = makeProposal()
    const rpc = new FakeRpc().handle('setup.proposals.deny', {
      proposal: { ...proposal, status: 'denied' },
    })
    mount(proposal, rpc)
    await user.click(screen.getByRole('button', { name: 'Deny' }))
    await user.type(screen.getByLabelText(/reason/i), 'not now')
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    expect(rpc.callsTo('setup.proposals.deny')).toEqual([{ id: 'sp_demo0001', reason: 'not now' }])
  })

  it('says what a refusal means in words', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
      .handle('setup.proposals.approve', () => {
        throw Object.assign(new Error('x'), { code: 'setup.hash_mismatch' })
      })
      .handle('setup.proposals.get', { proposal: makeProposal({ contentHash: 'hash-2' }) })
    mount(makeProposal(), rpc)
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/changed after you opened it/i)
  })
})

describe('the locked state', () => {
  it('reads the request but cannot decide until the console is unlocked', () => {
    standing(false)
    mount(makeProposal())
    expect(screen.getByText('Approvals are locked in this browser')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled()
    expect(screen.getByLabelText('Operator secret')).toHaveAttribute('type', 'password')
  })

  it('unlocking stores the secret for the tab and reconnects with it', async () => {
    standing(false)
    sessionStorage.clear()
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const { rpc } = mount(makeProposal())
    await user.type(screen.getByLabelText('Operator secret'), 's3cret')
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(rpc.reauthCalls).toEqual([{ operatorSecret: 's3cret' }])
    expect(sessionStorage.getItem('agentos.operatorSecret')).toBe('s3cret')
    expect(JSON.stringify({ ...localStorage })).not.toContain('s3cret')
  })

  it('says when the secret was not accepted, and when an agent command is running', () => {
    standing(false, { presented: true })
    const { unmount } = mount(makeProposal())
    expect(screen.getByRole('alert')).toHaveTextContent(/not accepted/i)
    unmount()
    noteOperatorHello({ auth: { operator: { proved: false, via: 'window', presented: true } } })
    mount(makeProposal())
    expect(screen.getByRole('status')).toHaveTextContent(/agent command is running/i)
  })
})

describe('after the decision', () => {
  it('applied with a restart needed offers the safe restart', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc().handle('gateway.restart', { accepted: true })
    mount(makeProposal({ status: 'applied', result: { restartRequired: true } }), rpc)
    expect(screen.getByText('Restart required')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Restart now' }))
    expect(rpc.callsTo('gateway.restart')).toEqual([
      { mode: 'safe', reason: 'setup', key: 'agent:main:web-1' },
    ])
  })

  it('denied, failed, expired and stale each say what happened and that nothing was written', () => {
    standing(true)
    const cases: [Partial<SetupProposal>, RegExp][] = [
      [{ status: 'denied', result: { reason: 'wrong group' } }, /Reason: wrong group/],
      [
        { status: 'failed', result: { error: { code: 'apply_failed', message: 'disk full' } } },
        /Nothing was written. disk full/,
      ],
      [{ status: 'pending', expiresAt: NOW - 1000 }, /Nobody decided in time/],
      [
        {
          status: 'failed',
          result: { error: { code: 'stale_revision', message: 'moved' } },
        },
        /configuration changed after the agent asked/,
      ],
    ]
    for (const [overrides, text] of cases) {
      const { unmount } = mount(makeProposal(overrides))
      expect(document.body).toHaveTextContent(text)
      unmount()
    }
  })

  it('a stale card can ask the agent to propose again, in the same chat', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc().handle('chat.send', { ok: true })
    mount(
      makeProposal({
        status: 'failed',
        result: { error: { code: 'stale_revision', message: 'moved' } },
      }),
      rpc,
    )
    await user.click(screen.getByRole('button', { name: 'Ask the agent to propose again' }))
    const [call] = rpc.callsTo('chat.send')
    expect(call).toMatchObject({ sessionKey: 'agent:main:web-1' })
    expect(String(call!.message)).toContain('sp_demo0001')
  })
})
