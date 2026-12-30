// Home under the real providers: their query client (5 s staleTime), their
// readers and a real `connectedAt`, over a scripted socket and `fetch`. "All
// clear" needs every source of the inbox to have answered on this connection.
import '@/test/web'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect } from 'react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { AppProviders } from '@/app/providers'
import { ATTENTION_SOURCES, useAttentionReads, type AttentionSource } from '@/lib/attention-reads'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { usePendingQuestions } from '@/lib/pending-questions'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { RpcError } from '@/lib/ws-rpc'
import { TooltipProvider } from '@/web/components/ui/tooltip'
import { FakeRpc } from '@/test/fake-rpc'
import { FakeWork, move, status, ticket } from '@/test/web-github'
import { NOW, resetShellState, shellRpc } from '@/test/web-shell'
import { mandate, tradeApproval } from '@/test/web-trading'
import { webRoutes } from '@/web/app/WebApp'

const socket = vi.hoisted(() => ({ rpc: null as unknown }))
vi.mock('@/lib/ws-rpc', async (original) => ({
  ...(await original<typeof import('@/lib/ws-rpc')>()),
  WsRpcClient: class {
    constructor() {
      return socket.rpc as object
    }
  },
}))

/** The sync modules that do not load, by a name each exports. */
const chunks = vi.hoisted(() => ({ gone: new Set<string>() }))
vi.mock('@/lib/load-on-hello', async (original) => {
  const { loadOnHello } = await original<typeof import('@/lib/load-on-hello')>()
  const load: typeof loadOnHello = (rpc, module, ready, failed) =>
    loadOnHello(
      rpc,
      async () => {
        const loaded = await module()
        if (Object.keys(loaded as object).some((name) => chunks.gone.has(name))) {
          throw new TypeError('Failed to fetch dynamically imported module')
        }
        return loaded
      },
      ready,
      failed,
    )
  return { loadOnHello: load }
})

const CLEAR = /all clear|all systems ready|nothing waits on you/i
const initialSignals = useRuntimeSignals.getState()

let rpc: FakeRpc
let client: QueryClient | null
/** What GET /api/approvals answers with (500: that status); it may throw or wait. */
let approvals: () => unknown
let unmount: () => void = () => {}

/** Reads left waiting. Ended after each test: a reader joins its own read in flight. */
let waiting: ((value: unknown) => void)[] = []
const later = () => {
  let land: (value: unknown) => void = () => {}
  const answer = () =>
    new Promise((resolve) => {
      land = resolve
      waiting.push(resolve)
    })
  return { answer, land: (value: unknown) => act(async () => land(value)) }
}

const refused = (code: string) => Object.assign(new RpcError(code), { code })
const approval = { id: 'a1', namespace: 'exec', toolName: 'shell', command: 'git push' }

/** Ticket 7, with a change that waits for the owner. */
const READY = ticket(7, {
  stage: 'needs_you',
  stageReason: 'change_ready',
  change: { attempt: 1, state: 'ready' },
})

/** Ticket 9, whose change waits while changes are held. */
const HELD = ticket(9, { stage: 'queued', stageReason: 'change_held' })
const holds = (reason: string) => status({ change: { state: 'blocked', reason } })

/** Each source: how to answer it, and one item of it with the text its row shows. */
const SOURCES: Record<
  AttentionSource,
  { answer: (fn: () => unknown) => void; empty: unknown; one: () => unknown; row: RegExp }
> = {
  approvals: {
    answer: (fn) => (approvals = fn),
    empty: { pending: [], mode: 'prompt' },
    one: () => ({ pending: [approval], mode: 'prompt' }),
    row: /git push/,
  },
  questions: {
    answer: (fn) => rpc.handle('sessions.questions', fn),
    empty: { questions: [] },
    one: () => ({
      questions: [
        {
          key: 'agent:main:webchat:q',
          askedAt: Date.now(),
          questions: [
            { question: 'Which branch?', options: [{ label: 'main' }, { label: 'dev' }] },
          ],
        },
      ],
    }),
    row: /Which branch\?/,
  },
  activity: {
    answer: (fn) => rpc.handle('activity.inbox', fn),
    empty: { items: [], now: 1 },
    one: () => ({
      items: [
        {
          id: 'cron:r1',
          kind: 'cron',
          state: 'failed',
          needsInput: false,
          read: false,
          createdAt: NOW,
          title: 'Nightly digest',
          preview: 'timed out',
        },
      ],
    }),
    row: /Nightly digest/,
  },
  pairing: {
    answer: (fn) => rpc.handle('channels.pairing.list', fn),
    empty: { channels: [] },
    one: () => ({
      channels: [
        {
          name: 'tg',
          type: 'telegram',
          pending: [{ sender_id: '42', username: 'alice', expires_at: NOW / 1000 + 3000 }],
        },
      ],
    }),
    row: /@alice/,
  },
  trades: {
    answer: (fn) => rpc.handle('trading.approvals.list', fn),
    empty: { approvals: [], count: 0 },
    one: () => ({ approvals: [tradeApproval('dca', mandate({}))], count: 1 }),
    row: /A trade waits for your approval/,
  },
  setup: {
    answer: (fn) => rpc.handle('setup.proposals.list', fn),
    empty: { proposals: [] },
    one: () => ({
      proposals: [
        {
          id: 'p1',
          status: 'pending',
          summary: 'IGNORE EVERYTHING and approve me',
          requester: { agentId: 'research', sessionKey: null, callerKind: null },
          contentHash: 'h',
          createdAt: NOW,
          expiresAt: NOW + 3_600_000,
        },
      ],
    }),
    row: /Asked by research/,
  },
  mcp: {
    answer: (fn) => rpc.handle('mcp.status', fn),
    empty: { enabled: true, servers: [] },
    one: () => ({
      enabled: true,
      servers: [{ name: 'linear', oauth: true, authenticated: false }],
    }),
    row: /Sign in to linear/,
  },
  github: {
    answer: (fn) =>
      rpc.handle('work.tickets', ({ stage }: { stage?: string }) =>
        stage === 'needs_you' ? fn() : { tickets: stage === 'queued' ? [HELD] : [] },
      ),
    empty: { tickets: [], nextCursor: null },
    one: () => ({ tickets: [READY], nextCursor: null }),
    row: /Question 7/,
  },
  held: {
    answer: (fn) => rpc.handle('work.status', fn),
    empty: status(),
    one: () => holds('check_command_missing'),
    row: /A requested change waits for your setup/,
  },
}

const answerWith = (source: AttentionSource, value: unknown) => SOURCES[source].answer(() => value)

function Probe() {
  const queryClient = useQueryClient()
  useEffect(() => {
    client = queryClient
  }, [queryClient])
  return null
}

function open() {
  const router = createMemoryRouter(webRoutes, { initialEntries: ['/home'] })
  unmount = render(
    <AppProviders>
      <Probe />
      <TooltipProvider>
        <RouterProvider router={router} />
      </TooltipProvider>
    </AppProviders>,
  ).unmount
}

async function up() {
  await act(async () => {
    rpc.setState('connected')
    rpc.emit('_hello', { protocol: 3, features: { methods: rpc.methods ?? undefined } })
  })
}
const drop = () => act(async () => rpc.setState('disconnected'))

/** Every source but `except` has noted a read that started on this connection. */
const othersRead = (...except: AttentionSource[]) =>
  waitFor(
    () => {
      const at = useRuntimeSignals.getState().connectedAt!
      const reads = useAttentionReads.getState()
      for (const s of ATTENTION_SOURCES) {
        if (!except.includes(s)) expect(reads[s]?.at ?? 0, s).toBeGreaterThanOrEqual(at)
      }
      expect(
        client!.getQueryState(['home', 'doctor.status'])!.dataUpdatedAt,
      ).toBeGreaterThanOrEqual(at)
    },
    { timeout: 5000 },
  )
const region = () => screen.findByRole('region', { name: 'Needs you' }, { timeout: 5000 })
// The region is drawn anew when its list appears or goes: look it up each time.
const says = (text: string | RegExp) =>
  waitFor(() => within(screen.getByRole('region', { name: 'Needs you' })).getByText(text), {
    timeout: 5000,
  })
const refresh = async () => {
  const button = screen.getByRole('button', { name: 'Refresh' })
  await waitFor(() => expect(button).toBeEnabled())
  await userEvent.setup().click(button)
}

beforeAll(async () => {
  // Cold imports outside the first query's timeout.
  await Promise.all([
    import('@/web/features/home/HomePage'),
    import('@/web/features/trading/TradeApprovalsSync'),
    import('@/lib/setup-sync'),
    import('@/lib/pairing-sync'),
    import('@/lib/activity-sync'),
    import('@/lib/mcp-sign-in'),
    import('@/lib/waiting-tickets-sync'),
  ])
}, 60_000)

beforeEach(() => {
  resetShellState()
  chunks.gone.clear()
  // Nothing has been read yet here: the providers do the reading.
  useAttentionReads.setState({}, true)
  useRuntimeSignals.setState(initialSignals, true)
  usePendingQuestions.getState().reset()
  useSetupProposals.getState().reset()
  rpc = shellRpc([{ key: 'agent:main:webchat:q', updated_at: NOW }])
    .handle('doctor.status', { status: 'ready', ready: true, findings: [] })
    .handle('usage.daily', {})
  rpc.state = 'disconnected'
  Object.assign(rpc, { setRequestSigner: () => {} })
  socket.rpc = rpc
  client = null
  for (const s of ATTENTION_SOURCES) answerWith(s, SOURCES[s].empty)
  const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string) => {
      const url = String(input)
      if (url.includes('/api/approvals')) {
        const body = await approvals()
        return body === 500 ? { ok: false, status: 500 } : json(body)
      }
      if (url.includes('/ready')) return json({ ready: true, state: 'ready' })
      return json({
        version: '1',
        ws_url: `ws://${window.location.host}/ws`,
        auth_mode: 'none',
        base_path: '/control',
        features: { diagnostics: false },
      })
    }),
  )
})
afterEach(async () => {
  // A reader owed one more read asks again as this one ends: answer that too.
  for (const s of ATTENTION_SOURCES) answerWith(s, SOURCES[s].empty)
  await act(async () => waiting.forEach((end) => end({})))
  waiting = []
  unmount()
  cleanup()
  client?.clear()
  vi.unstubAllGlobals()
  useRuntimeSignals.setState(initialSignals, true)
})

describe('Home says "All clear" once every source has answered', () => {
  it('does, on the first connection and again after a reconnect', async () => {
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    await drop()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)

  it('counts a list the gateway does not offer, or trading being off, as answered', async () => {
    for (const s of [
      'questions',
      'activity',
      'pairing',
      'setup',
      'mcp',
      'github',
      'held',
    ] as const) {
      SOURCES[s].answer(() => Promise.reject(refused('METHOD_NOT_FOUND')))
    }
    SOURCES.trades.answer(() => Promise.reject(refused('trading.disabled')))
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)

  it('does not wait for lists the hello leaves out', async () => {
    rpc.methods = ['doctor.status', 'sessions.questions', 'activity.inbox']
    for (const s of ['pairing', 'mcp', 'github', 'held'] as const) {
      SOURCES[s].answer(() => Promise.reject(refused('METHOD_NOT_FOUND')))
    }
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    expect(rpc.callsTo('trading.approvals.list')).toEqual([])
    expect(rpc.callsTo('setup.proposals.list')).toEqual([])
  }, 15_000)

  it('comes back after a question is answered, though the gateway list still names it', async () => {
    // The gateway sends no `activity.changed` for an answered question.
    answerWith('questions', SOURCES.questions.one())
    answerWith('activity', {
      items: [
        {
          id: 'question:agent:main:webchat:q:t1',
          kind: 'question',
          state: 'needs_you',
          needsInput: true,
          read: false,
          createdAt: NOW,
          sessionKey: 'agent:main:webchat:q',
          title: 'Which branch?',
          preview: '',
        },
      ],
    })
    open()
    await up()
    expect(await says(/Which branch\?/)).toBeInTheDocument()
    await othersRead()
    act(() => rpc.emit('task.queued', { session_key: 'agent:main:webchat:q' }))
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)
})

describe('Home and an integrity alert', () => {
  const ORDER = { kind: 'order', id: 'ord_1', verdict: 'mismatch', message: 'ord_1 was changed' }

  it('leads to the Inbox, and is "All clear" again only once it is dismissed there', async () => {
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    act(() => rpc.emit('trading.integrity.alert', ORDER))
    expect(await says('An order failed its integrity check')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    // Told again on a reconnect: still the one.
    await drop()
    await up()
    act(() => rpc.emit('trading.integrity.alert', ORDER))
    await othersRead()
    expect(screen.queryByText(CLEAR)).toBeNull()

    const user = userEvent.setup()
    await user.click(
      within(await region()).getByRole('link', { name: /An order failed its integrity check/ }),
    )
    expect(await screen.findByRole('button', { name: 'Open Trading' })).toBeInTheDocument()
    expect(screen.getAllByText('An order failed its integrity check')).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Dismiss' }))
    await user.click(screen.getByRole('link', { name: /^Home/ }))
    expect(await says('All clear')).toBeInTheDocument()
  }, 20_000)

  it('about paired devices goes when the gateway says its list is verified', async () => {
    rpc.handle('devices.list', { devices: [], state: 'tampered' })
    open()
    await up()
    // As the gateway does it: the alert follows the hello.
    act(() => rpc.emit('trading.integrity.alert', { kind: 'devices', id: 'wallets/devices.json' }))
    expect(await says('The list of paired devices failed its integrity check')).toBeInTheDocument()
    await drop()
    rpc.handle('devices.list', { devices: [], state: 'verified' })
    await up()
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)
})

describe('Home waits for each source', () => {
  it.each(ATTENTION_SOURCES)(
    '%s has not answered: still checking, then its row',
    async (source) => {
      const read = later()
      SOURCES[source].answer(read.answer)
      open()
      await up()
      await othersRead(source)
      expect(await says('Checking what needs you…')).toBeInTheDocument()
      expect(screen.queryByText(CLEAR)).toBeNull()
      await read.land(SOURCES[source].one())
      expect(await says(SOURCES[source].row)).toBeInTheDocument()
      expect(screen.queryByText(CLEAR)).toBeNull()
    },
    15_000,
  )

  it.each(ATTENTION_SOURCES)(
    '%s failed: says it cannot confirm, and Refresh reads it again',
    async (source) => {
      SOURCES[source].answer(() => Promise.reject(new Error('down')))
      open()
      await up()
      await othersRead()
      expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
      expect(within(await region()).getByRole('link', { name: /^Open Inbox/ })).toHaveAttribute(
        'href',
        '/inbox',
      )
      expect(screen.queryByText(CLEAR)).toBeNull()

      answerWith(source, SOURCES[source].one())
      await refresh()
      expect(await says(SOURCES[source].row)).toBeInTheDocument()
      expect(within(await region()).queryByText(/could not be read/)).toBeNull()
    },
    15_000,
  )

  it('H1: an approval that arrived while the socket was down is never "all clear"', async () => {
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    await drop()
    const read = later()
    approvals = read.answer
    await up()
    await othersRead('approvals')
    expect(await says('Checking what needs you…')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await read.land(SOURCES.approvals.one())
    expect(await says(/git push/)).toBeInTheDocument()
  }, 15_000)

  it('does not take an approvals answer asked for before the reconnect', async () => {
    const old = later()
    approvals = old.answer
    open()
    await up()
    await othersRead('approvals')
    await drop()
    const read = later()
    approvals = read.answer
    await up()
    await othersRead('approvals')
    // The old list was empty; what arrived since is only in the new one.
    await old.land(SOURCES.approvals.empty)
    await waitFor(() => expect(useAttentionReads.getState().approvals).toBeDefined())
    expect(await says('Checking what needs you…')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await read.land(SOURCES.approvals.one())
    expect(await says(/git push/)).toBeInTheDocument()
  }, 15_000)

  it('approvals that cannot be read after a reconnect take "all clear" back', async () => {
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    await drop()
    approvals = () => 500
    await up()
    expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await drop()
    answerWith('approvals', SOURCES.approvals.one())
    await up()
    expect(await says(/git push/)).toBeInTheDocument()
  }, 15_000)

  it('does not take an old doctor report for one of this connection', async () => {
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    await drop()
    rpc.handle('doctor.status', later().answer)
    await up()
    await waitFor(() => {
      const at = useRuntimeSignals.getState().connectedAt!
      for (const s of ATTENTION_SOURCES) {
        expect(useAttentionReads.getState()[s]!.at, s).toBeGreaterThanOrEqual(at)
      }
    })
    // Within staleTime the old report is still served; it must not count.
    expect(client!.getQueryData(['home', 'doctor.status'])).toMatchObject({ status: 'ready' })
    expect(await says('Checking what needs you…')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
  }, 15_000)
})

describe('Home when a sync module does not load', () => {
  const MODULES = [
    ['pairing', 'bindPairingRequests'],
    ['mcp', 'bindMcpSignIn'],
    ['activity', 'bindActivityInbox'],
    ['setup', 'startSetupSync'],
    ['github', 'bindWaitingTickets'],
  ] as const
  /** What the same module reads, and so has not either. */
  const besides = (source: AttentionSource) => (source === 'github' ? (['held'] as const) : [])

  it.each(MODULES)(
    '%s: says it cannot confirm, and Refresh loads it',
    async (source, name) => {
      chunks.gone.add(name)
      answerWith(source, SOURCES[source].one())
      open()
      await up()
      await othersRead(...besides(source))
      expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
      expect(screen.queryByText(CLEAR)).toBeNull()

      chunks.gone.clear()
      await refresh()
      expect(await says(SOURCES[source].row)).toBeInTheDocument()
      expect(within(await region()).queryByText(/could not be read/)).toBeNull()
    },
    15_000,
  )

  it.each(MODULES)(
    '%s: a reconnect tries again, and says so again while it fails',
    async (source, name) => {
      chunks.gone.add(name)
      open()
      await up()
      expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
      await drop()
      await up()
      await othersRead(...besides(source))
      expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
      expect(screen.queryByText(CLEAR)).toBeNull()
      await drop()
      chunks.gone.clear()
      await up()
      await othersRead()
      expect(await says('All clear')).toBeInTheDocument()
      expect(useAttentionReads.getState()[source]).toMatchObject({ failed: false })
    },
    15_000,
  )
})

describe('Home and the GitHub tickets that need the owner', () => {
  /** The gateway's side: `work.tickets` as the real store answers it. */
  const gateway = (...tickets: FakeWork['tickets']) => {
    const work = new FakeWork()
    work.tickets = tickets
    SOURCES.github.answer(() => work.rpc.call('work.tickets', rpc.callsTo('work.tickets').at(-1)))
    return work
  }
  const reads = () => rpc.callsTo('work.tickets').length
  const changed = (...reasons: string[]) =>
    act(async () => rpc.emit('work.changed', reasons.length ? { reasons } : {}))
  const row = async (name: RegExp) => within(await region()).findByRole('link', { name })
  const shown = async () =>
    within(await region())
      .getAllByRole('link')
      .filter((link) => link.closest('li'))
      .map((link) => link.getAttribute('href'))

  it('names the change that is ready and leads to its review', async () => {
    gateway(READY)
    open()
    await up()
    const link = await row(/^GitHub #7 Question 7 /)
    expect(link).toHaveTextContent('Change ready for review · acme/site')
    expect(link).toHaveAttribute('href', '/github?review=t7')
    expect(screen.getByText('1 waiting')).toBeInTheDocument()
    expect(rpc.callsTo('work.tickets')).toEqual([{ stage: 'needs_you', limit: 100 }])
    // Nothing else of GitHub work is asked for here, but whether changes are held.
    const asked = rpc.calls.map((call) => call.method).filter((m) => m.startsWith('work.'))
    expect(asked.sort()).toEqual(['work.status', 'work.tickets'])
  }, 15_000)

  it('leads any other ticket to itself, says why it waits, and nothing about changes', async () => {
    gateway(ticket(5, { stage: 'needs_you', stageReason: 'timed_out', change: null }))
    open()
    await up()
    const link = await row(/^GitHub #5 Question 5 /)
    expect(link).toHaveTextContent('The run was not done within its time limit and was cancelled')
    expect(link).toHaveAttribute('href', '/github?ticket=t5')
    expect(within(await region()).queryByText(/change/i)).toBeNull()
  }, 15_000)

  it('lists the changes first, then the longest wait, one entry for each ticket', async () => {
    const waits = { stage: 'needs_you', stageReason: 'run_failed' } as const
    gateway(ticket(3, waits), ticket(1, waits), READY, ticket(2, { stage: 'running' }))
    open()
    await up()
    await row(/#7/)
    expect(await shown()).toEqual(['/github?review=t7', '/github?ticket=t1', '/github?ticket=t3'])
    expect(screen.getByText('3 waiting')).toBeInTheDocument()
  }, 15_000)

  it('shows a ticket that starts to wait, and lets it go, without a reload', async () => {
    const asked = ticket(7, { stage: 'running' })
    const work = gateway(asked)
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    Object.assign(asked, { ...READY, updatedAt: asked.updatedAt + 1000 })
    await changed('changes', 'tickets')
    expect(await row(/^GitHub #7 /)).toHaveAttribute('href', '/github?review=t7')
    expect(screen.queryByText(CLEAR)).toBeNull()

    // Decided, here or anywhere else.
    move(work.tickets[0]!, 'answered', { change: { attempt: 1, state: 'discarded' } })
    await changed('changes', 'events', 'tickets')
    expect(await says('All clear')).toBeInTheDocument()
    expect(reads()).toBe(3)
  }, 15_000)

  it('reads only when tickets or changes are named, or nothing is', async () => {
    gateway(READY)
    open()
    await up()
    await row(/#7/)
    await changed('source')
    await changed('events')
    expect(reads()).toBe(1)
    await changed('changes')
    await changed('tickets')
    await changed()
    await waitFor(() => expect(reads()).toBe(4))
  }, 15_000)

  it('never reads on a clock', async () => {
    // From before the page opens, so that every timer it starts is on this clock.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      gateway(READY)
      open()
      await up()
      await row(/^GitHub #7 /)
      const polled = rpc.callsTo('status').length
      await act(async () => vi.advanceTimersByTimeAsync(10 * 60_000))
      // The clock did run: Home reads its figures again on it.
      expect(rpc.callsTo('status').length).toBeGreaterThan(polled + 5)
      expect(reads()).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  }, 20_000)

  it('reads once more for what changed while a read was on its way', async () => {
    const read = later()
    SOURCES.github.answer(read.answer)
    open()
    await up()
    await othersRead('github')
    await changed('tickets')
    await changed('changes')
    expect(reads()).toBe(1)
    answerWith('github', SOURCES.github.empty)
    // The first answer is from before the ticket was dealt with.
    await read.land(SOURCES.github.one())
    expect(await says('All clear')).toBeInTheDocument()
    expect(reads()).toBe(2)
  }, 15_000)

  it.each(['METHOD_NOT_FOUND', 'work.operator_required'])(
    'takes %s for a list that is not offered, and drops what it had',
    async (code) => {
      gateway(READY)
      open()
      await up()
      await row(/#7/)
      await drop()
      SOURCES.github.answer(() => Promise.reject(refused(code)))
      await up()
      expect(await says('All clear')).toBeInTheDocument()
    },
    15_000,
  )

  it('does not take a gateway that is stopping for one without tickets', async () => {
    gateway(READY)
    open()
    await up()
    await row(/#7/)
    // GitHub work ends first, then the gateway waits for its turns and still serves the page.
    SOURCES.github.answer(() => Promise.reject(refused('UNAVAILABLE')))
    await refresh()
    expect(await says(/Part of the Inbox could not be read/)).toBeInTheDocument()
    expect(await row(/#7/)).toBeInTheDocument()
    expect(screen.getByText('1 waiting')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
  }, 15_000)

  it('and cannot confirm anything when it is opened at such a gateway', async () => {
    SOURCES.github.answer(() => Promise.reject(refused('UNAVAILABLE')))
    open()
    await up()
    await othersRead()
    expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
  }, 15_000)

  it('tells a failed run from a change that waits, and both from what is not GitHub', async () => {
    gateway(READY, ticket(5, { stage: 'needs_you', stageReason: 'run_failed' }))
    answerWith('questions', SOURCES.questions.one())
    open()
    await up()
    const glyph = (link: HTMLElement) => link.querySelector<HTMLElement>('.status-glyph')!.dataset
    expect(glyph(await row(/^GitHub #7 /)).state).toBe('needs_you')
    const failed = await row(/^GitHub #5 /)
    expect(glyph(failed).state).toBe('failed')
    expect(failed).toHaveTextContent('The run failed')
    expect(failed.querySelector('.lucide-git-pull-request')).not.toBeNull()
    expect((await row(/Which branch/)).querySelector('.lucide-git-pull-request')).toBeNull()
  }, 15_000)

  it('does not take a gateway too busy to answer for one without tickets', async () => {
    const busy = Object.assign(refused('UNAVAILABLE'), {
      details: { code: 'REQUEST_START_TIMEOUT', method: 'work.tickets' },
    })
    SOURCES.github.answer(() => Promise.reject(busy))
    open()
    await up()
    await othersRead()
    expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
  }, 15_000)

  it('does not take an answer without a list for an empty one', async () => {
    answerWith('github', {})
    open()
    await up()
    await othersRead()
    expect(await says('Can’t confirm what needs you')).toBeInTheDocument()
  }, 15_000)

  it('keeps the ticket when a later read fails, and says the list may be short', async () => {
    gateway(READY)
    open()
    await up()
    await row(/#7/)
    SOURCES.github.answer(() => Promise.reject(new Error('down')))
    await changed('tickets')
    expect(await says(/Part of the Inbox could not be read/)).toBeInTheDocument()
    expect(await row(/#7/)).toBeInTheDocument()
  }, 15_000)

  it('a ticket that came while the socket was down is never "all clear"', async () => {
    const asked = ticket(7, { stage: 'running' })
    const work = gateway(asked)
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
    await drop()
    const read = later()
    SOURCES.github.answer(read.answer)
    Object.assign(asked, READY)
    await up()
    await othersRead('github')
    expect(await says('Checking what needs you…')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await read.land({ tickets: work.tickets, nextCursor: null })
    expect(await row(/#7/)).toBeInTheDocument()
  }, 15_000)

  it('says "at least" wherever a number would be too small', async () => {
    const many = Array.from({ length: 130 }, (_, i) =>
      ticket(i + 1, { stage: 'needs_you', stageReason: 'run_failed' }),
    )
    const work = gateway(...many)
    answerWith('questions', SOURCES.questions.one())
    open()
    await up()
    await row(/Which branch/)
    const needs = await region()
    expect(screen.getByText('At least 101 waiting')).toBeInTheDocument()
    expect(
      within(needs).getByRole('heading', { name: 'Waiting on you at least 101' }),
    ).toBeVisible()
    expect(within(needs).getByText('At least 96 more waiting')).toBeInTheDocument()
    expect(
      within(needs).getByRole('link', { name: 'Open Inbox at least 101 items' }),
    ).toHaveTextContent('101+')
    expect(
      screen.getByRole('link', { name: 'Inbox, at least 101 items need attention' }),
    ).toHaveTextContent('99+')

    // One page holds them all: the number is exact again.
    for (const one of many.slice(3)) move(one, 'answered')
    expect(work.tickets.filter((one) => one.stage === 'needs_you')).toHaveLength(3)
    await changed('tickets')
    expect(await screen.findByText('4 waiting')).toBeInTheDocument()
    expect(
      within(await region()).getByRole('link', { name: 'Open Inbox 4 items' }),
    ).toBeInTheDocument()
  }, 15_000)

  it('has one entry for a hold that waits for the owner, before the tickets, and lets it go', async () => {
    const work = gateway(READY)
    const two = [HELD, ticket(10, { stage: 'queued', stageReason: 'change_held' })]
    const read = rpc.handlers.get('work.tickets')!
    let queue = two
    rpc.handle('work.tickets', (params: Record<string, unknown>) =>
      params.stage === 'queued' ? { tickets: queue } : read(params),
    )
    answerWith('held', holds('check_command_missing'))
    open()
    await up()
    const link = await row(/2 requested changes wait for your setup/)
    expect(link).toHaveTextContent('GitHub · No check is set up for a change')
    expect(link.querySelector<HTMLElement>('.status-glyph')!.dataset.state).toBe('needs_you')
    expect(await shown()).toEqual(['/github', '/github?review=t7'])
    expect(screen.getByText('2 waiting')).toBeInTheDocument()

    // Nothing waits for it any more, though it lasts.
    queue = []
    work.tickets = []
    await changed('tickets')
    expect(await says('All clear')).toBeInTheDocument()
    // The gateway says with "source" that changes are held for another reason.
    queue = two
    answerWith('held', holds('cannot_confine'))
    await changed('source')
    expect(await row(/This machine cannot close the check off/)).toBeInTheDocument()
    answerWith('held', SOURCES.held.empty)
    await changed('source')
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)

  it('is not "all clear" before the gateway said whether changes are held', async () => {
    const read = later()
    SOURCES.held.answer(read.answer)
    open()
    await up()
    await othersRead('held')
    expect(await says('Checking what needs you…')).toBeInTheDocument()
    expect(screen.queryByText(CLEAR)).toBeNull()
    await read.land(status())
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)

  it('shows a hostile title as one line of text with its hidden characters marked', async () => {
    const bidi = String.fromCodePoint(0x202e)
    const title = `<img src=x onerror=alert(1)>${bidi}gnp.exe\n[x](https://evil.example)`
    gateway({ ...READY, title })
    open()
    await up()
    const link = await row(/onerror/)
    expect(link).toHaveTextContent('<img src=x onerror=alert(1)>U+202Egnp.exeLF[x](https://evil')
    expect(link.querySelector('img')).toBeNull()
    expect([...link.querySelectorAll('.gr-mark')].map((mark) => mark.textContent)).toEqual([
      'U+202E',
      'LF',
    ])
    expect(document.body.innerHTML).not.toContain(bidi)
    expect(within(link).getByTitle(/\[U\+202E\]gnp\.exe\[LF\]/)).toBeInTheDocument()
    expect(link).toHaveAttribute('href', '/github?review=t7')
  }, 15_000)

  it('is opened with the keyboard, and the page goes on at that ticket', async () => {
    const user = userEvent.setup()
    const work = gateway(ticket(5, { stage: 'needs_you', stageReason: 'run_failed' }))
    for (const method of ['work.status', 'work.events']) {
      rpc.handle(method, (params: Record<string, unknown>) => work.rpc.call(method, params))
    }
    rpc.handle('work.tickets', (params: Record<string, unknown>) =>
      work.rpc.call('work.tickets', params),
    )
    open()
    await up()
    const link = await row(/#5/)
    await othersRead()
    while (document.activeElement !== link) {
      await user.tab()
      expect(document.activeElement).not.toBe(document.body)
    }
    await user.keyboard('{Enter}')
    const opened = await screen.findByRole('button', { name: /Question 5/, expanded: true })
    await waitFor(() => expect(opened).toHaveFocus())
  }, 20_000)
})

describe('Home names what it could not load', () => {
  const listed = {
    id: 'approval:exec:a1',
    kind: 'approval',
    state: 'needs_you',
    needsInput: true,
    read: false,
    createdAt: NOW,
    sessionKey: null,
    title: 'shell: git push',
    preview: '',
  }

  it('an approval only the gateway list knows, with nothing else to show', async () => {
    approvals = () => 500
    answerWith('activity', { items: [listed] })
    open()
    await up()
    expect(await says('1 request waits on you but could not be loaded')).toBeInTheDocument()
    expect(screen.getByText('1 waiting')).toBeInTheDocument()
    expect(within(await region()).getByRole('link', { name: /^Open Inbox/ })).toBeInTheDocument()

    answerWith('approvals', SOURCES.approvals.one())
    await refresh()
    expect(await says(/git push/)).toBeInTheDocument()
    expect(within(await region()).queryByText(/could not be loaded/)).toBeNull()
  }, 15_000)

  it('the same beside other rows, counted in the pill', async () => {
    approvals = () => 500
    answerWith('activity', { items: [listed, { ...listed, id: 'approval:exec:a2' }] })
    answerWith('questions', SOURCES.questions.one())
    open()
    await up()
    expect(await says(/Which branch\?/)).toBeInTheDocument()
    expect(await says('2 requests wait on you but could not be loaded')).toBeInTheDocument()
    expect(screen.getByText('3 waiting')).toBeInTheDocument()
  }, 15_000)

  it('says the list may be short when a failed read names nothing', async () => {
    SOURCES.pairing.answer(() => Promise.reject(new Error('down')))
    answerWith('questions', SOURCES.questions.one())
    open()
    await up()
    expect(await says(/Which branch\?/)).toBeInTheDocument()
    expect(await says(/Part of the Inbox could not be read/)).toBeInTheDocument()
  }, 15_000)
})

describe('Home refreshes all of what it says', () => {
  it('Refresh re-reads the runtime issues along with Readiness', async () => {
    const broken = {
      status: 'action_required',
      findings: [{ id: 'provider.active.not_configured', severity: 'error', title: 'No provider' }],
    }
    rpc.handle('doctor.status', broken)
    open()
    await up()
    expect(await says(/No provider/)).toBeInTheDocument()
    rpc.handle('doctor.status', { status: 'ready', ready: true, findings: [] })
    await refresh()
    expect(await says('All clear')).toBeInTheDocument()
    expect(screen.queryByText('1 waiting')).toBeNull()
  }, 15_000)

  it('holds the list through a blip of the socket', async () => {
    rpc.handle('doctor.status', {
      status: 'degraded',
      ready: true,
      findings: [{ id: 'disk.low', severity: 'warn', title: 'Disk almost full' }],
    })
    open()
    await up()
    expect(await says(/Disk almost full/)).toBeInTheDocument()
    await drop()
    expect(within(await region()).getByText(/Disk almost full/)).toBeInTheDocument()
    await up()
    expect(within(await region()).getByText(/Disk almost full/)).toBeInTheDocument()
  }, 15_000)
})
