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
  ])
}, 60_000)

beforeEach(() => {
  resetShellState()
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
    for (const s of ['questions', 'activity', 'pairing', 'setup', 'mcp'] as const) {
      SOURCES[s].answer(() => Promise.reject(refused('METHOD_NOT_FOUND')))
    }
    SOURCES.trades.answer(() => Promise.reject(refused('trading.disabled')))
    open()
    await up()
    expect(await says('All clear')).toBeInTheDocument()
  }, 15_000)

  it('does not wait for lists the hello leaves out', async () => {
    rpc.methods = ['doctor.status', 'sessions.questions', 'activity.inbox']
    for (const s of ['pairing', 'mcp'] as const) {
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
