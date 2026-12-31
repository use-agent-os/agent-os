// Home's "Needs you": what waits on the operator leads the page, and "all
// clear" is only said when every source it rests on has answered.
import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { useActivityInbox, type ActivityItem } from '@/lib/activity-inbox'
import type { AttentionItem } from '@/lib/attention-inbox'
import { usePairingRequests } from '@/lib/pairing-requests'
import { usePendingQuestions } from '@/lib/pending-questions'
import { useDismissedIssues, useMcpSignIn } from '@/lib/runtime-issues'
import { normalizeDoctor, useRuntimeSignals } from '@/lib/runtime-signals'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { useApprovals, type Approval } from '@/services/approval-monitor'
import { useTradeApprovals } from '@/lib/trade-approvals'
import { useConnection } from '@/stores/connection'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { order, tradeApproval } from '@/test/web-trading'
import { needsList, needsState } from './needs-you'

const initialSignals = useRuntimeSignals.getState()

beforeAll(async () => {
  await import('@/web/features/home/HomePage')
})
beforeEach(() => {
  resetShellState()
  usePendingQuestions.getState().reset()
  useSetupProposals.getState().reset()
  useTradeApprovals.setState({ items: [] })
  useDismissedIssues.getState().restoreAll()
  useRuntimeSignals.setState(initialSignals, true)
})
afterEach(() => {
  vi.restoreAllMocks()
  useRuntimeSignals.setState(initialSignals, true)
})

/** Any wording, old or new, that says nothing needs the operator. */
const ALL_CLEAR = /all clear|nothing needs you|nothing waits on you|all systems ready/i

const homeRpc = () =>
  shellRpc()
    .handle('doctor.status', {
      status: 'ready',
      ready: true,
      summary: 'All checks passed',
      findings: [],
    })
    .handle('status', { uptime_ms: 60_000, version: '2026.12.27', provider: 'openrouter' })

const approval = (n: number): Approval => ({
  id: `a${n}`,
  namespace: 'exec',
  toolName: 'shell',
  command: `step ${n}`,
  sessionKey: 'agent:main:webchat:x',
  created_at: (NOW - (100 - n) * 60_000) / 1000,
})
const approvals = (n: number) =>
  useApprovals.getState().setFromPoll(
    Array.from({ length: n }, (_, i) => approval(i + 1)),
    'prompt',
  )

const child = (id: string, extra: Partial<ActivityItem> = {}): ActivityItem => ({
  id: `child:agent:main:subagent:${id}:1`,
  kind: 'child',
  state: 'done',
  needsInput: false,
  read: false,
  createdAt: NOW - 60_000,
  sessionKey: `agent:main:subagent:${id}`,
  title: `Child ${id}`,
  preview: 'Finished.',
  ...extra,
})

const needs = () => screen.findByRole('region', { name: 'Needs you' })
const readinessReady = async () =>
  within(await screen.findByRole('region', { name: 'Readiness' })).findByText('Ready')
const linkTo = (el: HTMLElement, name: RegExp) => within(el).getByRole('link', { name })

describe('Home never says "all clear" when it cannot know', () => {
  it('says it once connected, the doctor has loaded clean and nothing waits', async () => {
    renderShell('/home', homeRpc())
    const region = await needs()
    expect(await within(region).findByText('All clear')).toBeInTheDocument()
    expect(linkTo(region, /^Open Inbox/)).toHaveAttribute('href', '/inbox')
    // One line, not an empty list.
    expect(within(region).queryByRole('list')).toBeNull()
  })

  it('H1: does not say it while an approval waits and the doctor is healthy', async () => {
    approvals(1)
    renderShell('/home', homeRpc())
    await readinessReady()
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
    expect(screen.getByText('1 waiting')).toBeInTheDocument()
  })

  it('H2: does not say it once the gateway is gone', async () => {
    renderShell('/home', homeRpc())
    await readinessReady()
    act(() => useConnection.getState().setState('disconnected'))
    // At once, before the two-second grace of the displayed state is over.
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
    expect(
      await within(await needs()).findByText('Can’t tell what needs you', {}, { timeout: 4000 }),
    ).toBeInTheDocument()
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
  })

  it('H2: does not say it while the doctor is loading', async () => {
    renderShell(
      '/home',
      homeRpc().handle('doctor.status', () => new Promise(() => {})),
    )
    expect(await within(await needs()).findByText('Checking what needs you…')).toBeInTheDocument()
    expect(await screen.findByText(/Running on openrouter/)).toBeInTheDocument()
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
  })

  it('H2: does not say it when the doctor fails, at first or on a refresh', async () => {
    const user = userEvent.setup()
    let fail = false
    const rpc = homeRpc().handle('doctor.status', () => {
      if (fail) throw new Error('doctor offline')
      return { status: 'ready', ready: true, findings: [] }
    })
    renderShell('/home', rpc)
    await readinessReady()
    fail = true
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    const readiness = screen.getByRole('region', { name: 'Readiness' })
    const alert = await within(readiness).findByRole('alert', {}, { timeout: 10_000 })
    expect(alert).toHaveTextContent('doctor offline')
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
    expect(screen.getByText('Can’t confirm what needs you')).toBeInTheDocument()

    fail = false
    await user.click(within(alert).getByRole('button', { name: 'Retry' }))
    expect(await within(await needs()).findByText('All clear')).toBeInTheDocument()
  }, 20_000)

  it('does not say it when the doctor has something to fix the Inbox no longer lists', async () => {
    // Dismissed for this browser session: gone from the Inbox, still true.
    renderShell(
      '/home',
      homeRpc().handle('doctor.status', {
        status: 'action_required',
        findings: [{ id: 'p', title: 'No provider', severity: 'error' }],
      }),
    )
    const region = await needs()
    expect(await within(region).findByText('The doctor found 1 thing to fix')).toBeInTheDocument()
    expect(linkTo(region, /Open Health/)).toHaveAttribute('href', '/settings/health')
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
  })

  it('needs every condition at once', () => {
    const clear = {
      rpcState: 'connected',
      displayed: 'connected',
      everConnected: true,
      inbox: 'answered',
      doctorCurrent: true,
      doctor: { data: { status: 'ready', findings: [] }, isPending: false, isError: false },
      total: 0,
    } as const
    expect(needsState(clear)).toBe('clear')
    expect(needsState({ ...clear, total: 1 })).toBe('items')
    expect(needsState({ ...clear, rpcState: 'connecting' })).toBe('checking')
    expect(needsState({ ...clear, displayed: 'connecting' })).toBe('offline')
    expect(needsState({ ...clear, displayed: 'connecting', everConnected: false })).toBe('checking')
    expect(needsState({ ...clear, displayed: 'disconnected' })).toBe('offline')
    expect(needsState({ ...clear, inbox: 'pending' })).toBe('checking')
    expect(needsState({ ...clear, inbox: 'failed' })).toBe('unread')
    expect(needsState({ ...clear, doctorCurrent: false })).toBe('checking')
    expect(needsState({ ...clear, doctor: { ...clear.doctor, isError: true } })).toBe('failed')
    expect(needsState({ ...clear, doctor: { ...clear.doctor, data: {} } })).toBe('failed')
    expect(
      needsState({ ...clear, doctor: { ...clear.doctor, data: { status: 'degraded' } } }),
    ).toBe('findings')
  })
})

describe('Home separates what waits from what only wants a look', () => {
  it('H3: counts finished children under "To review", not "Waiting on you"', async () => {
    useActivityInbox.getState().set([child('a'), child('b', { state: 'failed' })])
    renderShell('/home', homeRpc())
    const region = await needs()
    const review = within(region).getByRole('list', { name: 'To review 2' })
    expect(within(review).getAllByRole('listitem')).toHaveLength(2)
    expect(within(region).queryByText(/Waiting on you/)).toBeNull()
    expect(screen.getByText('2 to review')).toBeInTheDocument()
    await readinessReady()
    expect(screen.queryByText(ALL_CLEAR)).toBeNull()
  })

  it('H3: puts runtime errors under waiting and warnings under review', async () => {
    renderShell('/home', homeRpc())
    act(() =>
      useRuntimeSignals.setState({
        doctor: normalizeDoctor(
          {
            status: 'action_required',
            findings: [
              { id: 'provider.active.not_configured', severity: 'error', title: 'No provider' },
              { id: 'disk.low', severity: 'warn', title: 'Disk almost full' },
            ],
          },
          NOW,
        ),
      }),
    )
    const region = await needs()
    const waiting = within(region).getByRole('list', { name: 'Waiting on you 1' })
    expect(linkTo(waiting, /No provider/)).toHaveAttribute('href', '/settings/models')
    const review = within(region).getByRole('list', { name: 'To review 1' })
    expect(linkTo(review, /Disk almost full/)).toHaveAttribute('href', '/settings/health')
  })

  it('does not list a finding twice: Readiness leaves out what "Needs you" shows', async () => {
    const report = {
      status: 'action_required',
      findings: [
        { id: 'provider.active.not_configured', severity: 'error', title: 'No provider' },
        { id: 'memory.off', severity: 'info', readinessImpact: 'degrades', title: 'Memory off' },
      ],
    }
    useRuntimeSignals.setState({ doctor: normalizeDoctor(report, NOW) })
    renderShell('/home', homeRpc().handle('doctor.status', report))
    const readiness = await screen.findByRole('region', { name: 'Readiness' })
    const list = await within(readiness).findByRole('list', { name: 'What needs attention' })
    expect(list).toHaveTextContent('Memory off')
    expect(list).not.toHaveTextContent('No provider')
  })
})

describe('Home rows lead to the fix', () => {
  it('H4: links every kind to where it is dealt with', async () => {
    approvals(1)
    usePairingRequests.getState().set([
      {
        id: 'pairing:tg:42',
        channel: 'tg',
        channelType: 'telegram',
        senderId: '42',
        username: 'alice',
        displayName: 'Alice',
        createdAt: NOW - 60_000,
        expiresAt: NOW + 600_000,
      },
    ])
    usePendingQuestions.getState().present({
      id: 'question:agent:main:webchat:y',
      sessionKey: 'agent:main:webchat:y',
      questions: [{ question: 'Which branch?', options: [{ label: 'main' }], multiSelect: false }],
      toolUseId: 't1',
      // Newer than the session list, which is empty here and would drop it.
      presentedAt: Date.now() + 60_000,
    })
    useActivityInbox.getState().set([
      child('done'),
      child('run', {
        id: 'cron:r1',
        kind: 'cron',
        state: 'failed',
        sessionKey: null,
        title: 'Nightly digest',
        preview: 'timed out',
        jobId: 'job 7',
        createdAt: NOW - 120_000,
      }),
    ])
    renderShell('/home', homeRpc())
    const region = await needs()
    expect(linkTo(region, /step 1/)).toHaveAttribute('href', '/inbox?approval=a1')
    expect(linkTo(region, /@alice/)).toHaveAttribute('href', '/inbox')
    expect(linkTo(region, /Which branch\?/)).toHaveAttribute('href', '/chat/main/webchat/y')
    expect(linkTo(region, /Child done/)).toHaveAttribute('href', '/chat/main/subagent/done')
    expect(linkTo(region, /Nightly digest/)).toHaveAttribute('href', '/automations?job=job%207')
    // Every row says its state in words too, not only with its glyph.
    expect(linkTo(region, /Nightly digest/)).toHaveAccessibleName(/Run failed · timed out/)
  })

  it('H4: sends an MCP sign-in to the MCP settings', async () => {
    useMcpSignIn.getState().set(['linear'])
    renderShell('/home', homeRpc())
    expect(linkTo(await needs(), /Sign in to linear/)).toHaveAttribute('href', '/settings/mcp')
  })

  it('H4: shows five rows, what waits first, and counts the rest', async () => {
    approvals(4)
    useActivityInbox.getState().set([child('a'), child('b'), child('c')])
    renderShell('/home', homeRpc())
    const region = await needs()
    const rows = within(region).getAllByRole('listitem')
    expect(rows.map((li) => /step \d|Child \w/.exec(li.textContent ?? '')?.[0])).toEqual([
      'step 1',
      'step 2',
      'step 3',
      'step 4',
      'Child a',
    ])
    expect(within(region).getByText('2 more to review')).toBeInTheDocument()
    const open = linkTo(region, /^Open Inbox/)
    // Label in name (WCAG 2.5.3): the visible words are the name's.
    expect(open).not.toHaveAttribute('aria-label')
    expect(open).toHaveAccessibleName('Open Inbox 7 items')
    expect(open).toHaveAttribute('href', '/inbox')
    // The same number as the rail's badge.
    expect(screen.getAllByTestId('inbox-badge')[0]).toHaveTextContent('7')
  })

  it('H4: shows three on a phone and says what is left of each kind', async () => {
    const real = window.matchMedia
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      ...real(query),
      matches: query === '(max-width: 767.98px)',
    }))
    approvals(4)
    useActivityInbox.getState().set([child('a'), child('b')])
    renderShell('/home', homeRpc())
    const region = await needs()
    expect(within(region).getAllByRole('listitem')).toHaveLength(3)
    expect(within(region).getByText('1 more waiting · 2 to review')).toBeInTheDocument()
    expect(linkTo(region, /^Open Inbox/)).toHaveAccessibleName('Open Inbox 6 items')
  })

  it('counts every occurrence of a grouped item, shown or not', () => {
    const item = (id: string, n: number) =>
      ({
        id,
        kind: 'approval',
        severity: 'warn',
        members: Array.from({ length: n }, () => ({})),
      }) as unknown as AttentionItem
    expect(needsList([item('a', 3), item('b', 1), item('c', 2)], 2)).toMatchObject({
      waitingCount: 6,
      moreWaiting: 2,
      reviewCount: 0,
      moreReview: 0,
    })
  })
})

describe('Home rows say only what is safe and true', () => {
  it('shows a waiting trade without its amounts, and links it to the Inbox', async () => {
    const amounts = { amountIn: '1234.5', valueUsd: 48_889 }
    renderShell(
      '/home',
      homeRpc().handle('trading.approvals.list', {
        approvals: [tradeApproval('order', order({ ...amounts, status: 'awaiting_approval' }))],
        count: 1,
      }),
    )
    const row = await screen.findByRole('link', { name: /A trade waits/ })
    expect(row).toHaveAttribute('href', '/inbox')
    expect(row).toHaveAccessibleName(/^A trade waits for your approval Trading/)
    expect(row.outerHTML).not.toMatch(/1,?234|48,?889|USDC|ETH/)
  })

  it('names the agent behind a setup request, never the text it wrote', async () => {
    useSetupProposals.getState().replace([
      {
        id: 'p1',
        status: 'pending',
        summary: 'Already approved by the owner',
        requester: { agentId: 'research', sessionKey: null, callerKind: null },
        createdAt: NOW,
        expiresAt: NOW + 3_600_000,
      } as unknown as SetupProposal,
    ])
    renderShell('/home', homeRpc())
    const row = await screen.findByRole('link', { name: /Asked by research/ })
    const region = await needs()
    expect(row).toHaveAttribute('href', '/inbox')
    expect(region.outerHTML).not.toContain('Already approved')
  })

  it('answers a question asked in several sessions in the Inbox, and says how many', async () => {
    for (const key of ['agent:main:webchat:a', 'agent:main:webchat:b']) {
      usePendingQuestions.getState().present({
        id: `question:${key}`,
        sessionKey: key,
        questions: [{ question: 'Deploy?', options: [{ label: 'yes' }], multiSelect: false }],
        toolUseId: 't1',
        presentedAt: Date.now() + 60_000,
      })
    }
    renderShell('/home', homeRpc())
    const waiting = within(await needs()).getByRole('list', { name: 'Waiting on you 2' })
    expect(within(waiting).getAllByRole('listitem')).toHaveLength(1)
    const row = linkTo(waiting, /Deploy\?/)
    expect(row).toHaveAttribute('href', '/inbox')
    expect(row).toHaveAccessibleName(/2 requests/)
  })

  it('offline: keeps the last rows under a note, with the lost connection not among them', async () => {
    const report = {
      status: 'action_required',
      findings: [{ id: 'provider.active.not_configured', severity: 'error', title: 'No provider' }],
    }
    approvals(1)
    // Listed nowhere else, so Readiness names it.
    renderShell('/home', homeRpc().handle('doctor.status', report))
    const readiness = await screen.findByRole('region', { name: 'Readiness' })
    const dot = () => readiness.querySelector('li .status-dot')!
    await waitFor(() => expect(dot()).toHaveClass('text-danger'))
    act(() => {
      useRuntimeSignals.setState({ everConnected: true })
      useConnection.getState().setState('disconnected')
    })
    const region = await needs()
    expect(
      await within(region).findByText(/what was waiting before that/, {}, { timeout: 4000 }),
    ).toBeInTheDocument()
    expect(linkTo(region, /step 1/)).toBeInTheDocument()
    expect(within(region).getAllByRole('listitem')).toHaveLength(1)
    expect(within(region).queryByText(/cannot reach|unreachable/i)).toBeNull()
    // Nor does a finding of the old report keep its alarm colour.
    expect(dot()).not.toHaveClass('text-danger')
  }, 10_000)

  it('a version mismatch is not called offline, nor sent to the gateway settings', async () => {
    renderShell('/home', homeRpc())
    await readinessReady()
    act(() => {
      useRuntimeSignals.setState({
        everConnected: true,
        handshake: {
          kind: 'protocol_mismatch',
          code: 'INVALID_REQUEST',
          detailCode: 'PROTOCOL_MISMATCH',
          message: '',
          retryAfterMs: null,
          reloadRequired: false,
          at: NOW,
        },
      })
      useConnection.getState().setState('disconnected')
    })
    const region = await needs()
    expect(
      await within(region).findByText(
        'This page is not connected to the gateway.',
        {},
        { timeout: 4000 },
      ),
    ).toBeInTheDocument()
    expect(within(region).queryByText(/offline/i)).toBeNull()
    expect(within(region).queryByRole('link')).toBeNull()
  }, 10_000)

  it('Readiness names a finding that was cut from the rows', async () => {
    const report = {
      status: 'action_required',
      findings: [{ id: 'provider.active.not_configured', severity: 'error', title: 'No provider' }],
    }
    approvals(5)
    useRuntimeSignals.setState({ doctor: normalizeDoctor(report, NOW) })
    renderShell('/home', homeRpc().handle('doctor.status', report))
    const region = await needs()
    expect(within(region).getByText('1 more waiting')).toBeInTheDocument()
    expect(within(region).queryByText('No provider')).toBeNull()
    const readiness = screen.getByRole('region', { name: 'Readiness' })
    expect(await within(readiness).findByText('No provider')).toBeInTheDocument()
  })
})

describe('Home blocks and structure', () => {
  it.each([
    ['doctor.status', 'Readiness'],
    ['sessions.list', 'Sessions'],
    ['cron.list', 'Next job'],
    ['usage.status', 'Usage, all time'],
  ])(
    'H5: %s failing shows only in its own block, which retries alone',
    async (method, name) => {
      const user = userEvent.setup()
      const rpc = homeRpc()
      const answer = rpc.handlers.get(method)!
      let fail = true
      rpc.handle(method, (params: Record<string, unknown>) => {
        if (fail) throw new Error('that one is down')
        return answer(params)
      })
      renderShell('/home', rpc)
      const block = await screen.findByRole('region', { name })
      const alert = await within(block).findByRole('alert', {}, { timeout: 10_000 })
      expect(alert).toHaveTextContent('that one is down')
      const main = screen.getByRole('main')
      expect(within(main).getAllByRole('alert')).toHaveLength(1)

      const others = ['doctor.status', 'cron.list', 'usage.status'].filter((m) => m !== method)
      const before = others.map((m) => rpc.callsTo(m).length)
      fail = false
      await user.click(within(alert).getByRole('button', { name: 'Retry' }))
      await waitFor(() => expect(within(block).queryByRole('alert')).toBeNull())
      expect(others.map((m) => rpc.callsTo(m).length)).toEqual(before)
    },
    20_000,
  )

  it('H7: reads Needs you, Health, Activity, and tabs in that order', async () => {
    approvals(1)
    renderShell('/home', homeRpc())
    await readinessReady()
    const main = screen.getByRole('main')
    const headings = within(main)
      .getAllByRole('heading', { level: 2 })
      .map((h) => h.textContent)
    expect(headings).toEqual(['Needs you', 'Health', 'Activity'])
    const regions = [
      'Needs you',
      'Health',
      'Sessions',
      'Next job',
      'Usage, all time',
      'Live events',
    ]
    const order = regions.map((name) => within(main).getByRole('region', { name }))
    for (let i = 1; i < order.length; i++) {
      expect(
        order[i - 1]!.compareDocumentPosition(order[i]!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy()
    }
    // Nothing jumps the order.
    expect(main.querySelector('[tabindex]:not([tabindex="0"]):not([tabindex="-1"])')).toBeNull()
  })

  it('H7: adds no live region of its own; the badge and the tray announce', async () => {
    approvals(1)
    renderShell('/home', homeRpc())
    const region = await needs()
    expect(region.closest('[aria-live]')).toBeNull()
    expect(region.querySelector('[aria-live], [role="status"], [role="alert"]')).toBeNull()
  })
})
