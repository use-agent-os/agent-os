// The web console lists GitHub tickets that need the owner among what waits. The
// attention panel here has no row for one, so the app must not read them: a ticket
// would be counted on the badge and drawn as an empty row.
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useActivityInbox } from '@/lib/activity-inbox'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useWaitingTickets } from '@/lib/waiting-tickets'
import { approvalMonitor } from '@/services/approval-monitor'
import { FakeRpc } from '@/test/fake-rpc'
import { AttentionPanel } from '~/components/AttentionPanel'
import { useAttentionPanel } from '~/stores/attention'
import { useGateway } from '~/stores/gateway'
import { GatewayProviders } from './GatewayProviders'

const socket = vi.hoisted(() => ({ rpc: null as unknown }))
vi.mock('@/lib/ws-rpc', async (original) => ({
  ...(await original<typeof import('@/lib/ws-rpc')>()),
  WsRpcClient: class {
    constructor() {
      return socket.rpc as object
    }
  },
}))

let rpc: FakeRpc
beforeEach(() => {
  rpc = new FakeRpc()
    .handle('sessions.questions', { questions: [] })
    .handle('setup.proposals.list', { proposals: [] })
    .handle('doctor.status', { status: 'ready', ready: true, findings: [] })
    .handle('activity.inbox', {
      items: [
        {
          id: 'child:1',
          kind: 'child',
          state: 'done',
          needsInput: false,
          read: false,
          createdAt: Date.now(),
          title: 'Nightly tidy-up',
          preview: 'Done.',
        },
      ],
    })
    .handle('work.tickets', {
      tickets: [{ ticketId: 't7', title: 'Which port?', change: { attempt: 1, state: 'ready' } }],
      nextCursor: null,
    })
  Object.assign(rpc, { setHandshakeAuth: vi.fn(), setRequestSigner: vi.fn() })
  socket.rpc = rpc
  vi.spyOn(approvalMonitor, 'start').mockImplementation(() => {})
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })),
  )
  useGateway.setState({
    status: { ...STOPPED_GATEWAY, state: 'running', url: 'http://127.0.0.1:18791' },
  })
  useAttentionPanel.setState({ open: true })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  useGateway.setState({ status: STOPPED_GATEWAY })
  useAttentionPanel.setState({ open: false })
  useActivityInbox.getState().reset()
  useRuntimeSignals.getState().reset()
})

it('reads no GitHub ticket and lists what it listed before', async () => {
  render(
    <GatewayProviders>
      <MemoryRouter>
        <AttentionPanel />
      </MemoryRouter>
    </GatewayProviders>,
  )
  await act(async () => {
    rpc.setState('connected')
    rpc.emit('_hello', { protocol: 3, features: { methods: ['work.tickets', 'activity.inbox'] } })
  })
  await act(async () => rpc.emit('work.changed', { reasons: ['changes', 'tickets'] }))
  expect(await screen.findByText('Nightly tidy-up')).toBeInTheDocument()
  await waitFor(() => expect(rpc.callsTo('doctor.status').length).toBeGreaterThan(0))

  expect(rpc.calls.map((call) => call.method).filter((name) => name.startsWith('work.'))).toEqual(
    [],
  )
  expect(useWaitingTickets.getState().tickets).toEqual([])
  expect(screen.getByTestId('attention-count')).toHaveTextContent('1')
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
})
