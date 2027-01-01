import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useActivityInbox } from '@/lib/activity-inbox'
import { useIntegrityAlerts } from '@/lib/integrity-alerts'
import { usePendingQuestions } from '@/lib/pending-questions'
import { useDismissedIssues } from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { approvalMonitor, useApprovals } from '@/services/approval-monitor'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { makeProposal } from '@/test/setup-proposals'
import { useConnection } from '@/stores/connection'
import { useAttentionPanel } from '~/stores/attention'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useUi } from '~/stores/ui'
import { AttentionPanel } from './AttentionPanel'

const rpc = {
  call: vi.fn(),
  waitForConnection: vi.fn(() => new Promise<void>(() => {})),
  on: () => () => {},
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

const restart = vi.fn(async () => {})

function Where() {
  return <span data-testid="where">{useLocation().pathname}</span>
}

function renderPanel() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/sessions']}>
        <AttentionPanel />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  rpc.call.mockReset().mockResolvedValue({})
  restart.mockClear()
  vi.spyOn(approvalMonitor, 'resolve').mockResolvedValue(null)
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' }, busy: false, restart })
  useSettings.setState((s) => ({
    settings: { ...s.settings, gateway: { ...s.settings.gateway, mode: 'managed' } },
  }))
  useConnection.getState().setState('connected')
  useRuntimeSignals.getState().reset()
  useRuntimeSignals.setState({
    everConnected: true,
    lastFrameAt: Date.now(),
    doctor: {
      status: 'degraded',
      ready: true,
      counts: { error: 1 },
      findings: [
        {
          id: 'channel.telegram.dead',
          severity: 'error',
          title: 'Channel telegram is dead',
          fixSteps: [
            { label: 'Restart channel', command: 'agentos channels restart telegram --yes' },
          ],
        },
      ],
      fetchedAt: 1,
    },
  })
  useApprovals.setState({
    pending: [
      { id: 'a1', namespace: 'exec', toolName: 'bash', command: 'make deploy', sessionKey: 's1' },
      { id: 'a2', namespace: 'exec', toolName: 'bash', command: 'make deploy', sessionKey: 's2' },
    ],
    count: 2,
    elevatedMode: '',
  })
  usePendingQuestions.setState({
    items: [
      {
        id: 'question:s3',
        sessionKey: 's3',
        toolUseId: null,
        presentedAt: Date.now(),
        questions: [
          {
            question: 'Ship it?',
            options: [{ label: 'yes' }, { label: 'no' }],
            multiSelect: false,
          },
        ],
      },
    ],
  })
  useAttentionPanel.setState({ open: false })
})

afterEach(() => {
  useIntegrityAlerts.setState({ gateway: '', alerts: [] })
  vi.restoreAllMocks()
  useApprovals.setState({ pending: [], count: 0 })
  usePendingQuestions.getState().reset()
  useDismissedIssues.getState().restoreAll()
  useRuntimeSignals.getState().reset()
  useSetupProposals.getState().reset()
})

describe('AttentionPanel (desktop)', () => {
  it('counts everything waiting and lists it grouped', () => {
    renderPanel()
    expect(screen.getByTestId('attention-count')).toHaveTextContent('4')
    fireEvent.click(screen.getByRole('button', { name: 'Needs you (4)' }))
    const pop = screen.getByRole('dialog', { name: 'Needs you' })
    const kinds = within(pop)
      .getAllByRole('article')
      .map((a) => a.getAttribute('data-kind'))
    expect(kinds).toEqual(['approval', 'question', 'issue'])
    expect(within(pop).getByTestId('attention-seen-in')).toHaveTextContent('Seen in 2 sessions')
  })

  it('lists a setup request after the approvals, counted once, with its card', async () => {
    useSetupProposals.setState({
      supported: true,
      items: { sp: makeProposal({ id: 'sp', expiresAt: Date.now() + 600_000 }) },
    })
    renderPanel()
    // The proposal store loads on demand (the badge hook does not carry it at start).
    await waitFor(() => expect(screen.getByTestId('attention-count')).toHaveTextContent('5'))
    fireEvent.click(screen.getByRole('button', { name: 'Needs you (5)' }))
    const pop = screen.getByRole('dialog', { name: 'Needs you' })
    await waitFor(() => expect(within(pop).getAllByRole('article')).toHaveLength(4))
    const titles = within(pop)
      .getAllByRole('article')
      .map((a) => a.getAttribute('data-kind') ?? a.getAttribute('data-state'))
    expect(titles).toEqual(['approval', 'pending', 'question', 'issue'])
    expect(within(pop).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
  })

  it('answers one occurrence of a grouped approval in place', async () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const row = document.querySelector('[data-member-id="approval:exec:a2"]') as HTMLElement
    fireEvent.click(within(row).getByRole('button', { name: 'Approve once' }))
    await waitFor(() =>
      expect(approvalMonitor.resolve).toHaveBeenCalledWith(
        expect.objectContaining({ id: 'a2' }),
        'once',
      ),
    )
  })

  it("sends a coding agent's question to the dialog: Decline only, no empty approve", async () => {
    useApprovals.setState({
      pending: [
        {
          id: 'el1',
          namespace: 'acp_elicitation',
          toolName: 'Codex asks: Which branch?',
          sessionKey: 's4',
          params: {
            mode: 'form',
            agent: 'Codex',
            message: 'Which branch?',
            questions: [{ id: 'b', type: 'text', title: 'Branch', required: true }],
          },
        },
      ],
      count: 1,
    })
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const row = document.querySelector(
      '[data-member-id="approval:acp_elicitation:el1"]',
    ) as HTMLElement
    expect(within(row).queryByRole('button', { name: 'Approve once' })).toBeNull()
    expect(screen.getByText(/answer it in the approval dialog/)).toBeInTheDocument()
    fireEvent.click(within(row).getByRole('button', { name: 'Decline' }))
    await waitFor(() =>
      expect(approvalMonitor.resolve).toHaveBeenCalledWith(
        expect.objectContaining({ id: 'el1' }),
        'deny',
      ),
    )
  })

  it('answers a question with a chip', async () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    fireEvent.click(screen.getByRole('button', { name: 'yes' }))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('chat.send', { message: 'yes', sessionKey: 's3' }),
    )
  })

  it('does not send an answer on the Enter that accepts an input method word', async () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const box = screen.getByRole('textbox', { name: 'Or type a reply' })
    fireEvent.change(box, { target: { value: 'はい' } })
    fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
    fireEvent.keyDown(box, { key: 'Enter', keyCode: 229 })
    expect(rpc.call).not.toHaveBeenCalledWith('chat.send', expect.anything())
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('chat.send', { message: 'はい', sessionKey: 's3' }),
    )
  })

  it('sends the session permission mode under its public name', async () => {
    // The stored token `bypass` is the Auto mode; the token never goes out.
    useApprovals.setState({ elevatedMode: 'bypass' })
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    fireEvent.click(screen.getByRole('button', { name: 'yes' }))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('chat.send', {
        message: 'yes',
        sessionKey: 's3',
        _source: { permissionMode: 'auto' },
      }),
    )
  })

  it('restarts the gateway only after the confirmation', () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const issue = screen.getByRole('article', { name: 'Channel telegram is dead' })
    fireEvent.click(within(issue).getByRole('button', { name: 'Restart gateway' }))
    expect(restart).not.toHaveBeenCalled()
    expect(within(issue).getByRole('alert')).toHaveTextContent('Restart the gateway?')
    fireEvent.click(within(issue).getByRole('button', { name: 'Restart' }))
    expect(restart).toHaveBeenCalledTimes(1)
  })

  it('shows fix steps in place and dismisses for the session', () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const issue = screen.getByRole('article', { name: 'Channel telegram is dead' })
    fireEvent.click(within(issue).getByRole('button', { name: 'Open doctor fix steps' }))
    expect(within(issue).getByText('agentos channels restart telegram --yes')).toBeInTheDocument()
    fireEvent.click(within(issue).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByRole('article', { name: 'Channel telegram is dead' })).toBeNull()
  })

  it('an integrity alert leads to Trading, or to the paired devices, and stays until dealt with', () => {
    const alerts = [
      { kind: 'order' as const, id: 'ord_1' },
      { kind: 'devices' as const, id: 'devices.json' },
    ]
    useIntegrityAlerts.setState({ alerts })
    renderPanel()
    const open = () => fireEvent.click(screen.getByRole('button', { name: /^Needs you/ }))
    const order = () =>
      screen.queryByRole('article', { name: 'An order failed its integrity check' })
    const devices = () => screen.getByRole('article', { name: /^The list of paired devices/ })

    open()
    expect(order()).toHaveTextContent('ord_1')
    fireEvent.click(within(order()!).getByRole('button', { name: 'Open Trading' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/trading')
    expect(screen.queryByRole('dialog')).toBeNull()

    open()
    expect(within(devices()).queryByRole('button', { name: 'Dismiss' })).toBeNull()
    fireEvent.click(within(devices()).getByRole('button', { name: 'Open settings' }))
    expect(useUi.getState()).toMatchObject({ settingsOpen: true, settingsSection: 'gateway' })
    useUi.getState().closeSettings()

    open()
    fireEvent.click(within(order()!).getByRole('button', { name: 'Dismiss' }))
    expect(order()).toBeNull()
    expect(devices()).toBeInTheDocument()
    expect(useIntegrityAlerts.getState().alerts).toEqual([alerts[1]])
  })

  it('keeps answers visible but disabled with the reason while offline', () => {
    useConnection.getState().setState('disconnected')
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const approval = screen.getAllByRole('article')[0]!
    for (const button of within(approval).getAllByRole('button', { name: /Approve once|Deny/ })) {
      expect(button).toBeDisabled()
    }
    expect(
      within(approval).getByText('The gateway is offline. Reconnect to use this.'),
    ).toBeInTheDocument()
  })

  it('deep-links into the owning session', () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    fireEvent.click(screen.getByRole('button', { name: 's1' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/sessions/s1')
    expect(useAttentionPanel.getState().open).toBe(false)
  })
})

describe('AttentionPanel: finished work and scheduled runs', () => {
  afterEach(() => useActivityInbox.getState().reset())

  it('lists them after the questions with the shared glyph, and marks one read', async () => {
    useActivityInbox.getState().set([
      {
        id: 'child:agent:main:subagent:c1:5',
        kind: 'child',
        state: 'failed',
        needsInput: false,
        read: false,
        createdAt: Date.now(),
        sessionKey: 'agent:main:subagent:c1',
        title: 'Benchmark cold start',
        preview: 'Timed out after 600 s.',
      },
    ])
    rpc.call.mockImplementation(async (method: string) =>
      method === 'activity.inbox' ? { items: [] } : { marked: 1 },
    )
    renderPanel()
    expect(screen.getByTestId('attention-count')).toHaveTextContent('5')
    fireEvent.click(screen.getByRole('button', { name: 'Needs you (5)' }))
    const pop = screen.getByRole('dialog', { name: 'Needs you' })
    const kinds = within(pop)
      .getAllByRole('article')
      .map((a) => a.getAttribute('data-kind'))
    expect(kinds).toEqual(['approval', 'question', 'child', 'issue'])
    const row = within(pop).getByRole('article', { name: 'Benchmark cold start' })
    expect(within(row).getByRole('img', { name: 'Failed' })).toBeInTheDocument()
    expect(within(row).getByText('Timed out after 600 s.')).toBeInTheDocument()
    expect(within(pop).getAllByRole('img', { name: 'Needs you' }).length).toBeGreaterThan(0)

    fireEvent.click(within(row).getByRole('button', { name: 'Mark read' }))
    await waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('activity.mark_read', {
        ids: ['child:agent:main:subagent:c1:5'],
      }),
    )
    await waitFor(() => expect(screen.getByTestId('attention-count')).toHaveTextContent('4'))
  })

  it('marks every finished run read at once, up to the list time, and keeps approvals', async () => {
    const child = (n: number) => ({
      id: `child:agent:main:subagent:c${n}:${n}`,
      kind: 'child' as const,
      state: 'done' as const,
      needsInput: false,
      read: false,
      createdAt: Date.now() - n,
      sessionKey: `agent:main:subagent:c${n}`,
      title: `Run ${n}`,
      preview: '',
    })
    useActivityInbox.getState().set([child(1), child(2)], 1234)
    rpc.call.mockImplementation(async (method: string) =>
      method === 'activity.inbox' ? { items: [], now: 1300 } : { marked: 2 },
    )
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: 'Needs you (6)' }))
    const pop = screen.getByRole('dialog', { name: 'Needs you' })
    fireEvent.click(within(pop).getByRole('button', { name: 'Mark all read' }))
    await waitFor(() =>
      expect(rpc.call).toHaveBeenCalledWith('activity.mark_read', { all: true, before: 1234 }),
    )
    await waitFor(() => expect(screen.getByTestId('attention-count')).toHaveTextContent('4'))
    const kinds = within(pop)
      .getAllByRole('article')
      .map((a) => a.getAttribute('data-kind'))
    expect(kinds).toEqual(['approval', 'question', 'issue'])
    expect(within(pop).queryByRole('button', { name: 'Mark all read' })).toBeNull()
  })

  it('offers no mark-all when nothing can be marked read', () => {
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Needs you/ }))
    const pop = screen.getByRole('dialog', { name: 'Needs you' })
    expect(within(pop).queryByRole('button', { name: 'Mark all read' })).toBeNull()
  })
})
