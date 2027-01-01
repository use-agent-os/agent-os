import '@/test/web'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello, useOperatorStanding } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { FakeRpc } from '@/test/fake-rpc'
import { makeProposal, NOW } from '@/test/setup-proposals'
import { answersFree, testQueryClient, WebTestProviders } from '@/test/render-web'
import { SetupProposalCard } from './SetupProposalCard'
import { useUnlockDialog } from './unlock'
import { UnlockDialogHost } from './UnlockDialogHost'

function standing(proved: boolean, extra: Record<string, unknown> = {}) {
  noteOperatorHello({
    auth: { operator: { proved, via: proved ? null : 'unbound', presented: false, ...extra } },
  })
}

function mount(proposal: SetupProposal, rpc = new FakeRpc()) {
  const router = createMemoryRouter(
    [
      {
        path: '*',
        element: (
          <>
            <SetupProposalCard proposal={proposal} />
            <UnlockDialogHost />
          </>
        ),
      },
    ],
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
  useUnlockDialog.setState(useUnlockDialog.getInitialState(), true)
  useOperatorStanding.setState({
    known: false,
    proved: false,
    via: null,
    presented: false,
    linkInvalid: false,
  })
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

  it("lists a custom team's roles, coordinator first, with each persona folded in full", async () => {
    standing(true)
    const persona = '<b>Brand-first</b>\nand decisive.'
    mount(
      makeProposal({
        operations: [
          {
            op: 'team.create',
            prefix: 'acme',
            roles: [
              { id: 'cmo', name: 'CMO', persona, model: 'm-large', avatar: '📣' },
              { id: 'seo', name: 'SEO', skills: ['seo-audit'], avatar: 'https://x.test/a.png' },
            ],
          },
        ],
      }),
    )
    const roles = screen.getByRole('list', { name: 'Roles of the new team' })
    const items = within(roles).getAllByRole('listitem')
    expect(items.map((li) => li.querySelector('strong')?.textContent)).toEqual(['CMO', 'SEO'])
    expect(within(items[0]!).getByText('Coordinator')).toBeInTheDocument()
    expect(within(items[0]!).getByText('📣')).toBeInTheDocument()
    expect(within(items[1]!).getByText('seo-audit', { exact: false })).toBeInTheDocument()
    // An avatar URL is text, never an image the card loads.
    expect(
      within(items[1]!).getByText('https://x.test/a.png', { exact: false }),
    ).toBeInTheDocument()
    expect(roles.querySelector('img[src^="https://x.test"]')).toBeNull()
    // The persona is the agent's text: folded, plain, whole.
    const folded = within(items[0]!).getByText('Persona (SOUL.md)').closest('details')!
    expect(folded.open).toBe(false)
    expect(folded.querySelector('.sp-seed-text')?.textContent).toBe(persona)
    expect(folded.querySelector('b')).toBeNull()
    // No chip repeats a role field.
    expect(screen.queryByText(/roles\[0\]/)).toBeNull()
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
    await answersFree()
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
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Deny' }))
    await user.type(screen.getByLabelText(/reason/i), 'not now')
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    expect(rpc.callsTo('setup.proposals.deny')).toEqual([{ id: 'sp_demo0001', reason: 'not now' }])
  })

  it('asks for a reason once for a double click on Deny, and denies nothing yet', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
    mount(makeProposal(), rpc)
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Deny' }))
    // The question took the place of the buttons, under the same hand.
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    expect(rpc.callsTo('setup.proposals.deny')).toEqual([])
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
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/changed after you opened it/i)
  })
})

describe('the locked state', () => {
  it('reads the request but cannot decide until the console is unlocked', () => {
    standing(false)
    mount(makeProposal())
    expect(screen.getByText('This browser is locked')).toBeInTheDocument()
    expect(screen.getByText(/read this setup request, but not decide it/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled()
    // The card opens the console's one dialog; it carries no secret field of its own.
    expect(screen.queryByLabelText('Owner secret')).toBeNull()
    expect(screen.getByRole('button', { name: 'Unlock' })).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/approvals above/i)
  })

  it('several cards share one unlock dialog', async () => {
    standing(false)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
    render(
      <WebTestProviders rpc={rpc} queryClient={testQueryClient()}>
        <MemoryRouter>
          <UnlockDialogHost />
          {[makeProposal({ id: 'a' }), makeProposal({ id: 'b' }), makeProposal({ id: 'c' })].map(
            (p) => (
              <SetupProposalCard key={p.id} proposal={p} />
            ),
          )}
        </MemoryRouter>
      </WebTestProviders>,
    )
    expect(screen.getAllByRole('button', { name: 'Approve' })[0]).toBeDisabled()
    const openers = screen.getAllByRole('button', { name: 'Unlock' })
    expect(openers).toHaveLength(3)
    for (const opener of openers) {
      await user.click(opener)
      expect(await screen.findAllByLabelText('Owner secret')).toHaveLength(1)
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      await waitFor(() => expect(opener).toHaveFocus())
    }
  })

  it('unlocking stores the secret for the tab and reconnects with it', async () => {
    standing(false)
    sessionStorage.clear()
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
    rpc.currentUrl = `ws://${location.host}/ws`
    mount(makeProposal(), rpc)
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    const field = await screen.findByLabelText('Owner secret')
    expect(field).toHaveAttribute('type', 'password')
    expect(screen.getByRole('button', { name: 'Unlock' })).toBeDisabled()
    await user.type(field, 's3cret')
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(rpc.reauthCalls).toEqual([{ operatorSecret: 's3cret' }])
    expect(sessionStorage.getItem('agentos.operatorSecret')).toBe('s3cret')
    expect(JSON.stringify({ ...localStorage })).not.toContain('s3cret')
    // A remote gateway the user configured never gets it.
    rpc.currentUrl = 'ws://10.0.0.5:18791/ws'
    await user.type(screen.getByLabelText('Owner secret'), 'again')
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(rpc.reauthCalls.at(-1)).toBeNull()
  })

  it('says when the secret was not accepted, and when an agent command is running', async () => {
    standing(false, { presented: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    mount(makeProposal())
    await user.click(screen.getByRole('button', { name: 'Unlock' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/not accepted/i)
    act(() =>
      noteOperatorHello({ auth: { operator: { proved: false, via: 'window', presented: true } } }),
    )
    const dialog = screen.getByRole('dialog')
    expect(
      within(dialog)
        .getByText(/agent command is running/i)
        .closest('[role]'),
    ).toHaveAttribute('role', 'status')
    expect(within(dialog).queryByRole('alert')).toBeNull()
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

describe('setup requests from chat channels', () => {
  const forEdit = {
    operations: [{ op: 'agent.create', agent_id: 'scout', name: 'Scout', role: 'researcher' }],
    changes: [
      {
        path: 'agents.scout',
        before: null,
        after: { id: 'scout', name: 'Scout', tools: ['bash'], enabled: true },
      },
    ],
  }

  it('a console-only request says chat channels cannot approve it, and offers no code', async () => {
    standing(true)
    const rpc = new FakeRpc().handle('setup.approvers.list', {
      codeChannels: [{ channel: 'mail', approvers: ['a@example.com'] }],
    })
    mount(makeProposal({ requiresConsole: true }), rpc)
    expect(screen.getByText('Approve here: chat channels can’t approve this')).toBeInTheDocument()
    expect(screen.queryByText('Approve from email')).toBeNull()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('a request that chat can approve shows no console-only note', () => {
    standing(true)
    mount(makeProposal())
    expect(screen.queryByText(/chat channels can’t approve this/)).toBeNull()
  })

  it('names the chat approver and the channel on a decided card', () => {
    standing(true)
    const by = { kind: 'operator', surface: 'channel', channel: 'tg', senderId: '4242' }
    const { unmount } = mount(makeProposal({ status: 'applied', decidedBy: by }))
    expect(screen.getByTestId('decided-by')).toHaveTextContent('Approved by 4242 on tg')
    unmount()
    mount(
      makeProposal({
        status: 'applied',
        decidedBy: { ...by, surface: 'channel_code', channel: 'mail', senderId: 'a@example.com' },
      }),
    )
    expect(screen.getByTestId('decided-by')).toHaveTextContent(
      'Approved by a@example.com on mail with a one-time code',
    )
  })

  it('shows nothing about a chat approver on a decision made in the console', () => {
    standing(true)
    mount(makeProposal({ status: 'applied', decidedBy: { kind: 'operator', surface: 'control' } }))
    expect(screen.queryByTestId('decided-by')).toBeNull()
  })

  it('tells the operator in words when the gateway says the console must decide', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
      .handle('setup.proposals.approve', () => {
        throw Object.assign(new Error('x'), { code: 'setup.console_required' })
      })
      .handle('setup.proposals.get', { proposal: makeProposal() })
    mount(makeProposal(), rpc)
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/only be decided in the console/i)
  })

  it('mints an email code on request, shows it once with its lifetime, and forgets it', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
      .handle('setup.approvers.list', {
        codeChannels: [{ channel: 'mail', approvers: ['a@example.com'] }],
      })
      .handle('setup.proposals.code', {
        proposalId: 'sp_demo0001',
        channel: 'mail',
        approver: 'a@example.com',
        code: 'ABCD-EFGH',
        command: '/approve-setup sp_demo0001 ABCD-EFGH',
        expiresAt: NOW + 10 * 60_000,
        attempts: 5,
      })
    mount(makeProposal(), rpc)
    await user.click(await screen.findByRole('button', { name: 'Get a code' }))
    expect(rpc.callsTo('setup.proposals.code')).toEqual([
      { id: 'sp_demo0001', channel: 'mail', approver: 'a@example.com' },
    ])
    expect(await screen.findByTestId('approval-code')).toHaveTextContent('ABCD-EFGH')
    expect(document.body).toHaveTextContent('Shown once')
    expect(document.body).toHaveTextContent('10:00')
    expect(document.body).toHaveTextContent('a@example.com on mail, 5 tries')
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain('ABCD')
    await user.click(screen.getByRole('button', { name: 'Done' }))
    expect(screen.queryByTestId('approval-code')).toBeNull()
  })

  it('asks which approver when several are listed, and sends that one', async () => {
    standing(true)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const rpc = new FakeRpc()
      .handle('setup.approvers.list', {
        codeChannels: [{ channel: 'mail', approvers: ['a@example.com', 'b@example.com'] }],
      })
      .handle('setup.proposals.code', () => {
        throw Object.assign(new Error('x'), { code: 'setup.code_limit' })
      })
    mount(makeProposal(), rpc)
    await user.selectOptions(await screen.findByLabelText('Approver'), 'b@example.com')
    await user.click(screen.getByRole('button', { name: 'Get a code' }))
    expect(rpc.callsTo('setup.proposals.code')).toEqual([
      { id: 'sp_demo0001', channel: 'mail', approver: 'b@example.com' },
    ])
    expect(await screen.findByRole('alert')).toHaveTextContent(/Too many codes/)
  })

  it('offers no code card when no channel takes one', async () => {
    standing(true)
    const rpc = new FakeRpc().handle('setup.approvers.list', { codeChannels: [] })
    mount(makeProposal(), rpc)
    await waitFor(() => expect(rpc.callsTo('setup.approvers.list')).toHaveLength(1))
    expect(screen.queryByText('Approve from email')).toBeNull()
  })

  it('keeps a new agent’s sensitive settings open while Approve is enabled, however many', () => {
    standing(true)
    const lines = Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`k${i}`, `v${i}`]))
    const big = {
      ...forEdit,
      changes: [
        {
          path: 'agents.scout',
          before: null,
          after: { id: 'scout', ...lines, tools: ['bash', 'web'], workspace: '/w' },
        },
      ],
    }
    const { unmount } = mount(makeProposal(big))
    expect(document.querySelector('details.sp-diff')).toHaveAttribute('open')
    unmount()
    // Nothing sensitive: a long new entry still folds.
    mount(
      makeProposal({
        ...big,
        changes: [{ path: 'agents.scout', before: null, after: { id: 'scout', ...lines } }],
      }),
    )
    expect(document.querySelector('details.sp-diff')).not.toHaveAttribute('open')
  })

  it('marks an agent field the exact changes do not carry, so it does not read as a setting', () => {
    standing(true)
    mount(makeProposal(forEdit))
    const ops = screen.getByRole('region', { name: 'What it asks for' })
    const role = within(ops).getByText('role').closest('.sp-chip')!
    expect(role).toHaveAttribute('data-unwritten')
    expect(role).toHaveTextContent('not in the exact changes')
    expect(within(ops).getByText('name').closest('.sp-chip')).not.toHaveAttribute('data-unwritten')
  })

  it('offers Edit for exactly one agent.create, and not when the request has more', () => {
    standing(true)
    const { unmount } = mount(makeProposal(forEdit))
    expect(screen.getByRole('button', { name: 'Edit' })).toBeEnabled()
    unmount()
    mount(
      makeProposal({
        ...forEdit,
        operations: [
          ...forEdit.operations,
          { op: 'binding.add', agent_id: 'scout', match: { channel: 'telegram' } },
        ],
      }),
    )
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull()
  })
})
