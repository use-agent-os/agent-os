// GitHub tickets that need the owner, from the gateway to the toolbar's list and to a
// notification: the app's own providers, over the fake gateway both apps share. The
// connection behaves as the real one: what is open when it drops fails, and nothing is
// sent while it is down.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import type { NotifyRequest } from '@shared/notify'
import { DEFAULT_SETTINGS, type NotificationSettings } from '@shared/settings'
import { useActivityInbox } from '@/lib/activity-inbox'
import { refreshAttention, useAttentionReads } from '@/lib/attention-reads'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { INTEGRITY_ALERTS_KEY, useIntegrityAlerts } from '@/lib/integrity-alerts'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { approvalMonitor } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { FakeRpc } from '@/test/fake-rpc'
import { coded, FakeWork, move, status, ticket } from '@/test/github-work'
import { AttentionPanel } from '~/components/AttentionPanel'
import { useAttentionPanel } from '~/stores/attention'
import { NO_DEVICE_ACCESS, useDeviceAccess } from '~/stores/device-access'
import { useGateway } from '~/stores/gateway'
import { useNotifyCenter } from '~/stores/notify-center'
import { useSettings } from '~/stores/settings'
import { useGitHubGateway } from '~/views/github/use-github-sync'
import { GatewayProviders } from './GatewayProviders'

// The first import of what reads the tickets brings the console's words along.
vi.setConfig({ testTimeout: 20_000 })

const socket = vi.hoisted(() => ({ rpc: null as unknown }))
vi.mock('@/lib/ws-rpc', async (original) => ({
  ...(await original<typeof import('@/lib/ws-rpc')>()),
  WsRpcClient: class {
    constructor() {
      return socket.rpc as object
    }
  },
}))

// The Mac's key: no part of this, and the socket here has no handshake.
vi.mock('~/app/device-link', () => ({ bindDeviceLink: () => () => {} }))

const METHODS = ['work.status', 'work.tickets', 'work.events', 'work.stop']
const HERE = 'http://127.0.0.1:18791'
const HIDDEN = String.fromCodePoint(0x202e)

class Socket extends FakeRpc {
  override methods: string[] | null = METHODS
  private open = new Set<(error: Error) => void>()
  /** What is open when it drops may still be answered. The real one never lets that through. */
  late = false

  override async call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T> {
    if (this.state !== 'connected') throw new Error('Not connected')
    let close!: (error: Error) => void
    const closed = new Promise<never>((_, reject) => (close = reject))
    this.open.add(close)
    try {
      return await Promise.race([super.call<T>(method, params), closed])
    } finally {
      this.open.delete(close)
    }
  }

  drop(): void {
    this.setState('disconnected')
    if (this.late) return
    for (const close of this.open) close(new Error('Connection closed'))
  }

  get asked(): string[] {
    return this.calls.map((call) => call.method).filter((name) => name.startsWith('work.'))
  }
}

let rpc: Socket
let work: FakeWork
/** What went to macOS. */
let shown: NotifyRequest[]

/** The rest of a gateway, which has nothing to say here. */
function gateway(): FakeWork {
  rpc
    .handle('sessions.questions', { questions: [] })
    .handle('setup.proposals.list', { proposals: [] })
    .handle('doctor.status', { status: 'ready', ready: true, findings: [] })
    .handle('activity.inbox', { items: [] })
  return new FakeWork(rpc)
}

const failedRun = (number: number, extra: Partial<WorkTicket> = {}) =>
  ticket(number, { stage: 'needs_you', stageReason: 'run_failed', ...extra })
const readyChange = (number: number, extra: Partial<WorkTicket> = {}) =>
  ticket(number, {
    stage: 'needs_you',
    stageReason: 'change_ready',
    change: { attempt: 1, state: 'ready' },
    ...extra,
  })
/** A gateway of a release that writes changes. */
const withChanges = (extra = {}) => status({ change: { state: 'ready', reason: null }, ...extra })

function notifications(patch: Partial<NotificationSettings>): void {
  const settings = structuredClone(DEFAULT_SETTINGS)
  Object.assign(settings.notifications, patch)
  useSettings.setState({ settings, load: async () => {} })
}

beforeEach(() => {
  rpc = new Socket()
  rpc.state = 'disconnected'
  work = gateway()
  socket.rpc = rpc
  shown = []
  vi.spyOn(approvalMonitor, 'start').mockImplementation(() => {})
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })),
  )
  // Only what is asked of main here: no version, no proof.
  Object.assign(window, {
    agentos: {
      gateway: {},
      notify: {
        show: async (request: NotifyRequest) => {
          shown.push(request)
          return { shown: true }
        },
        sound: async () => {},
        bounce: async () => {},
      },
    },
  })
  // In the background, where a notification goes to macOS.
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)
  notifications({ sound: false })
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running', url: HERE } })
  useAttentionPanel.setState({ open: true })
})
afterEach(async () => {
  cleanup()
  // The reader outlives a test: whatever it still waits for ends here.
  rpc.drop()
  await Promise.resolve()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  delete (window as { agentos?: unknown }).agentos
  useGateway.setState({ status: STOPPED_GATEWAY })
  useAttentionPanel.setState({ open: false })
  useActivityInbox.getState().reset()
  useRuntimeSignals.getState().reset()
  useIntegrityAlerts.setState({ gateway: '', alerts: [] })
  localStorage.removeItem(INTEGRITY_ALERTS_KEY)
  useAttentionReads.setState({}, true)
  useWaitingTickets.setState(NO_TICKETS)
  useNotifyCenter.setState({ items: [] })
  useDeviceAccess.setState({ ...NO_DEVICE_ACCESS })
  useConnection.setState({ state: 'disconnected' })
  useGitHubGateway.setState({ epoch: 0, awaited: false, checking: false })
  useSettings.setState({ settings: structuredClone(DEFAULT_SETTINGS) })
})

const where = { path: '' }
function Where() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    where.path = `${pathname}${search}`
  }, [pathname, search])
  return null
}

/** The socket comes up, and the gateway says hello. */
const hello = () =>
  act(async () => {
    rpc.setState('connected')
    rpc.emit('_hello', { protocol: 3, features: { methods: rpc.methods } })
  })
const drop = () => act(async () => rpc.drop())
const settled = () => act(() => new Promise<void>((done) => setTimeout(done, 30)))

/** Start the app. With a gateway that has GitHub work, wait until it was read once. */
async function start({ read = true }: { read?: boolean } = {}): Promise<void> {
  render(
    <GatewayProviders>
      <MemoryRouter initialEntries={['/sessions']}>
        <AttentionPanel />
        <Where />
      </MemoryRouter>
    </GatewayProviders>,
  )
  await settled()
  await hello()
  if (read) await answered()
  await settled()
}
const answered = () =>
  waitFor(() => expect(useAttentionReads.getState().github).toBeDefined(), { timeout: 15_000 })
/** Something changed on the gateway, and the app has read it. */
async function changed(...reasons: string[]): Promise<void> {
  await act(async () => work.change(...(reasons.length ? reasons : ['tickets'])))
  await settled()
}

const list = () => screen.getByRole('dialog', { name: 'Needs you' })
const rows = () => [...list().querySelectorAll<HTMLElement>('[data-kind="github"]')]
const names = () => rows().map((row) => row.getAttribute('aria-label'))
const button = () => screen.getByRole('button', { name: /^Needs you/ })
const said = () => shown.map(({ title, subtitle, body }) => [title, subtitle, body])

describe('an integrity alert', () => {
  it('is listed once, however often the gateway repeats it', async () => {
    await start()
    const alert = { kind: 'mandate', id: 'dca_1', verdict: 'missing', message: 'x' }
    act(() => rpc.emit('trading.integrity.alert', alert))
    await drop()
    await hello()
    act(() => rpc.emit('trading.integrity.alert', alert))
    expect(
      within(list()).getAllByRole('article', { name: 'A DCA plan failed its integrity check' }),
    ).toHaveLength(1)
    expect(button()).toHaveAccessibleName('Needs you (1)')
  })
})

describe('the list', () => {
  it('has each ticket that waits, with why, and counts them', async () => {
    work.tickets = [failedRun(7), failedRun(8, { repo: 'acme/docs' }), ticket(9)]
    await start()
    expect(names()).toEqual(['acme/site#7 Question 7', 'acme/docs#8 Question 8'])
    expect(rows()[0]).toHaveTextContent('GitHub#7Question 7The run failed · acme/site')
    expect(rows()[0]).toHaveAttribute('data-tone', 'danger')
    expect(screen.getByTestId('attention-count')).toHaveTextContent('2')
    expect(button()).toHaveAccessibleName('Needs you (2)')
    expect(list().querySelector('[data-tickets]')).toBeNull()
  })

  it('leads to the ticket with one click, and closes', async () => {
    work.tickets = [failedRun(7, { ticketId: 't/7&x' })]
    await start()
    fireEvent.click(within(rows()[0]!).getByRole('link'))
    expect(where.path).toBe('/github?ticket=t%2F7%26x')
    expect(useAttentionPanel.getState().open).toBe(false)
  })

  it('leads to a change that is ready, over its ticket, as the row on the page does', async () => {
    work.status = withChanges()
    work.tickets = [readyChange(7), failedRun(6)]
    await start()
    // First what can be decided on.
    expect(names()).toEqual(['acme/site#7 Question 7', 'acme/site#6 Question 6'])
    expect(rows()[0]).toHaveTextContent('Change ready for review · acme/site')
    fireEvent.click(within(rows()[0]!).getByRole('link'))
    expect(where.path).toBe('/github?ticket=t7&review=t7')
  })

  it('leads to a change also while the gateway holds changes back', async () => {
    work.status = status({ change: { state: 'blocked', reason: 'tools_not_allowed' } })
    work.tickets = [readyChange(7)]
    await start()
    expect(within(rows()[0]!).getByRole('link')).toHaveAttribute(
      'href',
      '/github?ticket=t7&review=t7',
    )
  })

  it('does not go by what the last connection said about changes', async () => {
    work.status = withChanges()
    work.tickets = [readyChange(7)]
    await start()
    await drop()
    rpc.handle('work.status', () => new Promise(() => {}))
    await hello()
    await settled()
    expect(within(rows()[0]!).getByRole('link')).toHaveAttribute('href', '/github?ticket=t7')
  })

  it('says nothing about a change while the gateway writes none', async () => {
    work.status = status({ change: { state: 'blocked', reason: 'not_available' } })
    work.tickets = [failedRun(7, { change: { attempt: 1, state: 'ready' } })]
    await start()
    expect(list()).not.toHaveTextContent(/change/i)
    expect(within(rows()[0]!).getByRole('link')).toHaveAttribute('href', '/github?ticket=t7')
  })

  it('follows the gateway: a ticket comes, and goes when it no longer waits', async () => {
    const first = failedRun(7)
    work.tickets = [first]
    await start()
    work.tickets.push(failedRun(8))
    await changed()
    expect(names()).toHaveLength(2)
    move(first, 'running')
    await changed()
    expect(names()).toEqual(['acme/site#8 Question 8'])
    // About something else.
    const reads = work.reads('work.tickets')
    await changed('source')
    expect(work.reads('work.tickets')).toBe(reads)
  })

  it('marks what hides in a title, and keeps it text', async () => {
    work.tickets = [
      failedRun(7, { title: `safe${HIDDEN}gnp.exe <b>now</b>\n[ok]` }),
      failedRun(8, { title: ' ' }),
    ]
    await start()
    const title = rows()[0]!.querySelector('.attn__item-title')!
    expect(title).toHaveTextContent('safeU+202Egnp.exe <b>now</b>LF[ok]')
    expect(title).toHaveAttribute('dir', 'auto')
    expect([...title.querySelectorAll('.gr-mark')].map((mark) => mark.textContent)).toEqual([
      'U+202E',
      'LF',
    ])
    expect(list().innerHTML).not.toContain(HIDDEN)
    expect(rows()[1]).toHaveTextContent('(no title)')
  })

  it('says "at least" when the gateway has more than it lists', async () => {
    work.tickets = Array.from({ length: 101 }, (_, i) => failedRun(i + 1))
    await start()
    expect(button()).toHaveAccessibleName('Needs you (at least 100)')
    expect(screen.getByTestId('attention-count')).toHaveTextContent('9+')
    const note = list().querySelector<HTMLElement>('[data-tickets="more"]')!
    expect(note).toHaveTextContent('More GitHub tickets wait than are listed here.')
    expect(within(note).getByRole('link', { name: 'Open GitHub' })).toHaveAttribute(
      'href',
      '/github',
    )
  })
})

describe('"Nothing needs you"', () => {
  const NOTHING = 'Nothing needs you'
  let answer: (value: unknown) => void

  /** The next reads of the list wait for `answer`. */
  const hold = () => rpc.handle('work.tickets', () => new Promise((resolve) => (answer = resolve)))

  it('is said once the gateway has answered for the tickets, and not before', async () => {
    hold()
    await start({ read: false })
    await waitFor(() => expect(work.reads('work.tickets')).toBe(1), { timeout: 15_000 })
    expect(list()).toHaveTextContent('Checking what needs you')
    expect(list()).not.toHaveTextContent(NOTHING)
    await act(async () => answer({ tickets: [], nextCursor: null }))
    expect(list()).toHaveTextContent(NOTHING)

    // It was an answer on that connection. The next one has to answer again.
    await drop()
    expect(list()).not.toHaveTextContent(NOTHING)
    await hello()
    expect(list()).toHaveTextContent('Checking what needs you')
    await act(async () => answer({ tickets: [], nextCursor: null }))
    expect(list()).toHaveTextContent(NOTHING)
  })

  it.each([
    ['a gateway that stops or is too busy', 'UNAVAILABLE'],
    ['one that takes the app for an agent', 'work.operator_required'],
    ['one that has the list and does not know it', 'METHOD_NOT_FOUND'],
  ])('is not said by %s; the list can be read again', async (_name, code) => {
    rpc.handle('work.tickets', () => {
      throw coded(code, 'no')
    })
    await start()
    expect(list()).toHaveTextContent('Can’t tell what needs you')
    expect(list()).toHaveTextContent('The GitHub tickets could not be read.')
    expect(within(list()).getByRole('link', { name: 'Open GitHub' })).toHaveAttribute(
      'href',
      '/github',
    )
    hold()
    const again = within(list()).getByRole('button', { name: 'Try again' })
    again.focus()
    fireEvent.click(again)
    await settled()
    expect(again).toHaveTextContent('Reading the GitHub tickets…')
    expect(again).toHaveAttribute('aria-disabled', 'true')
    await act(async () => answer({ tickets: [failedRun(7)], nextCursor: null }))
    await settled()
    expect(names()).toEqual(['acme/site#7 Question 7'])
    // Its button is gone, and the keyboard is still in the list.
    expect(list()).toHaveFocus()
  })

  it('a failed read keeps what is listed and says so', async () => {
    work.tickets = [failedRun(7)]
    await start()
    rpc.handle('work.tickets', () => {
      throw coded('UNAVAILABLE', 'no')
    })
    await changed()
    expect(names()).toEqual(['acme/site#7 Question 7'])
    expect(list().querySelector('[data-tickets="failed"]')).toHaveTextContent(
      'The GitHub tickets could not be read, so this list may be incomplete or out of date.',
    )
  })

  it('is not said while the gateway holds this Mac for pairing', async () => {
    rpc.methods = ['auth.devices.enroll']
    await start({ read: false })
    expect(list()).toHaveTextContent(NOTHING)
    act(() => useDeviceAccess.setState({ enroll: true }))
    expect(list()).not.toHaveTextContent(NOTHING)
    expect(list()).toHaveTextContent('shows this Mac nothing until it is paired')
  })
})

describe('a hold of changes that waits for the owner', () => {
  const queued = (number: number, extra: Partial<WorkTicket> = {}) =>
    ticket(number, { stage: 'queued', stageReason: 'change_held', ...extra })
  const holds = (reason: string, extra = {}) =>
    status({ change: { state: 'blocked', reason }, ...extra })
  const WAITS = '1 requested change waits for your setup'

  it('is one row, before the tickets, and leads to the page', async () => {
    work.status = holds('check_command_missing')
    work.tickets = [failedRun(7), queued(8), queued(9)]
    await start()
    expect(names()).toEqual(['2 requested changes wait for your setup', 'acme/site#7 Question 7'])
    expect(rows()[0]).toHaveTextContent('No check is set up for a change')
    expect(button()).toHaveAccessibleName('Needs you (2)')
    fireEvent.click(within(rows()[0]!).getByRole('link'))
    expect(where.path).toBe('/github')
    expect(useAttentionPanel.getState().open).toBe(false)
  })

  it('takes "Nothing needs you" back, and gives it once the hold is over', async () => {
    work.tickets = [queued(8)]
    work.status = holds('git_not_found')
    await start()
    expect(names()).toEqual([WAITS])
    expect(list()).not.toHaveTextContent('Nothing needs you')
    work.status = withChanges()
    await changed('source')
    expect(list()).toHaveTextContent('Nothing needs you')
  })

  it('that could not be read is not taken for none', async () => {
    rpc.handle('work.status', () => {
      throw coded('UNAVAILABLE', 'busy')
    })
    await start()
    expect(list()).toHaveTextContent('Can’t tell what needs you')
    rpc.handle('work.status', () => structuredClone(work.status))
    fireEvent.click(within(list()).getByRole('button', { name: 'Try again' }))
    await settled()
    expect(list()).toHaveTextContent('Nothing needs you')
  })

  it.each([
    ['changes are switched off', status()],
    ['all of GitHub work is held', holds('git_not_found', { state: 'held', reason: 'safe_mode' })],
    ['the ticket is of another repository', holds('git_not_found', { repo: 'acme/new' })],
  ])('is neither listed nor told while %s', async (_name, now) => {
    await start()
    work.status = now
    work.tickets = [queued(8)]
    await changed('source', 'tickets')
    expect(list()).toHaveTextContent('Nothing needs you')
    expect(shown).toEqual([])
  })

  it('is told once, whatever joins it', async () => {
    work.status = holds('check_command_missing')
    await start()
    work.tickets = [queued(8)]
    await changed()
    expect(said()).toEqual([[WAITS, 'No check is set up for a change', undefined]])
    expect(shown[0]!.target).toEqual({ type: 'github' })
    work.tickets.push(queued(9))
    await changed()
    await changed('source')
    expect(shown).toHaveLength(1)
  })

  it('is told for another reason, and not again after a restart that finds the same', async () => {
    work.tickets = [queued(8)]
    work.status = holds('check_command_missing')
    await start()
    expect(shown).toEqual([])
    // The check is set, and now the machine lacks something. First it was not looked at yet.
    await drop()
    work.status = withChanges()
    await hello()
    await settled()
    work.status = holds('cannot_confine')
    await changed('source')
    expect(said().map(([, why]) => why)).toEqual([
      'This machine cannot close the check off from the rest of it',
    ])
    await drop()
    work.status = withChanges()
    await hello()
    await settled()
    work.status = holds('cannot_confine')
    await changed('source')
    expect(names()).toEqual([WAITS])
    expect(shown).toHaveLength(1)
  })

  it('is told again for the same ticket and reason after a run, and not over a restart', async () => {
    const one = queued(8)
    work.tickets = [one]
    work.status = withChanges()
    await start()
    work.status = holds('cannot_confine')
    await changed('source')
    expect(said()).toEqual([[WAITS, expect.stringContaining('This machine'), undefined]])

    // Fixed, and the change is written. That is told as any other.
    work.status = withChanges()
    const change = { attempt: 2, state: 'ready' as const }
    move(one, 'needs_you', { stageReason: 'change_ready', attempt: 2, change })
    await changed('source', 'tickets')
    expect(shown).toHaveLength(2)

    // Another version is asked for in the same thread, and the machine lacks it again.
    move(one, 'queued', {
      stageReason: 'change_held',
      change: { attempt: 2, state: 'superseded' },
    })
    work.status = holds('cannot_confine')
    await changed('source', 'tickets')
    expect(shown).toHaveLength(3)
    expect(said()[2]).toEqual(said()[0])

    // The gateway starts again and looks at its machine once more.
    await drop()
    work.status = withChanges()
    await hello()
    await settled()
    work.status = holds('cannot_confine')
    await changed('source')
    expect(names()).toEqual([WAITS])
    expect(shown).toHaveLength(3)
  })

  it('that waited already is not told after a first read that failed', async () => {
    work.tickets = [queued(8)]
    rpc.handle('work.status', () => {
      throw coded('UNAVAILABLE', 'busy')
    })
    await start()
    work.status = holds('git_not_found')
    rpc.handle('work.status', () => structuredClone(work.status))
    await changed('source')
    expect(names()).toEqual([WAITS])
    expect(shown).toEqual([])
  })

  it('is not told of another gateway either while the tickets cannot be read', async () => {
    const busy = () => {
      const list = rpc.handlers.get('work.tickets')!
      rpc.handle('work.tickets', (params: Record<string, unknown>) => {
        if (params.stage === 'needs_you') throw coded('UNAVAILABLE', 'busy')
        return list(params)
      })
    }
    busy()
    await start()
    await drop()
    work = gateway()
    work.status = holds('git_not_found', { repo: 'other/repo', accountLogin: 'other-bot' })
    work.tickets = [queued(8, { repo: 'other/repo' })]
    busy()
    await hello()
    await settled()
    expect(names()).toEqual([WAITS])
    expect(shown).toEqual([])
  })

  it('is not told of another gateway, nor with details that are switched off', async () => {
    notifications({ sound: false, preview: false })
    await start()
    await drop()
    work.status = holds('git_not_found', { repo: 'other/repo', accountLogin: 'other-bot' })
    work.tickets = [queued(8, { repo: 'other/repo' })]
    await hello()
    await settled()
    expect(names()).toEqual([WAITS])
    expect(shown).toEqual([])
    work.status = { ...work.status, change: { state: 'blocked', reason: 'cannot_confine' } }
    await changed('source')
    expect(said()).toEqual([[WAITS, undefined, undefined]])
  })
})

it.each([
  ['an older gateway', ['work.tickets', 'activity.inbox']],
  ['one that does not list its methods', null],
])('%s is asked for nothing, and the app is as before', async (_name, methods) => {
  rpc.methods = methods
  work.tickets = [failedRun(7)]
  await start({ read: false })
  await changed('changes', 'tickets')
  await settled()
  expect(rpc.asked).toEqual([])
  expect(useAttentionReads.getState().github).toBeUndefined()
  expect(list()).toHaveTextContent('Nothing needs you')
  expect(list()).not.toHaveTextContent('GitHub')
  expect(screen.queryByTestId('attention-count')).toBeNull()
})

it('asks for the list and the state once for a connection, and never on a timer', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    let minutes = 0
    setInterval(() => minutes++, 60_000)
    work.tickets = [failedRun(7)]
    await start()
    await act(() => vi.advanceTimersByTimeAsync(20 * 60_000))
    expect(minutes).toBe(20)
    // The state for two things: which gateway this is, and whether it holds changes.
    expect(rpc.asked.sort()).toEqual(['work.status', 'work.status', 'work.tickets'])
  } finally {
    vi.useRealTimers()
  }
})

it('does not wait for a network: the gateway may run on this Mac', async () => {
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
  work.tickets = [failedRun(7)]
  await start()
  expect(names()).toHaveLength(1)
})

describe('another gateway', () => {
  /** The gateway that answers from now on is another machine, with these tickets. */
  function other(tickets: WorkTicket[], repo = 'other/repo'): void {
    work = gateway()
    work.status = status({ repo, accountLogin: 'other-bot' })
    work.tickets = tickets.map((each) => ({ ...each, repo }))
  }

  it('at another address: nothing of the last one stays from the moment it is chosen', async () => {
    work.tickets = [failedRun(7)]
    await start()
    other([failedRun(3, { ticketId: 'o3' })])
    await act(async () => {
      rpc.drop()
      useGateway.setState({
        status: { ...STOPPED_GATEWAY, state: 'running', url: 'http://10.0.0.5:18791' },
      })
    })
    expect(rows()).toEqual([])
    // The lost connection is one thing to see to; no ticket is counted with it.
    expect(button()).toHaveAccessibleName('Needs you (1)')
    await hello()
    await settled()
    expect(names()).toEqual(['other/repo#3 Question 3'])
    expect(shown).toEqual([])
  })

  it('at another address is another one, also with the same repository and account', async () => {
    work.tickets = [failedRun(7)]
    await start()
    work = gateway()
    work.tickets = [failedRun(3, { ticketId: 'o3' })]
    await act(async () => {
      rpc.drop()
      useGateway.setState({
        status: { ...STOPPED_GATEWAY, state: 'running', url: 'http://10.0.0.5:18791' },
      })
    })
    await settled()
    await hello()
    await settled()
    expect(names()).toEqual(['acme/site#3 Question 3'])
    expect(shown).toEqual([])
  })

  it('behind the same address: the same, from its hello on, also when it does not answer', async () => {
    work.tickets = [failedRun(7)]
    await start()
    work.tickets.push(failedRun(8))
    await changed()
    expect(useNotifyCenter.getState().items).toHaveLength(1)

    await drop()
    other([failedRun(3, { ticketId: 'o3' }), failedRun(4, { ticketId: 'o4' })])
    rpc.handle('work.tickets', () => {
      throw coded('UNAVAILABLE', 'no')
    })
    await hello()
    await settled()
    expect(rows()).toEqual([])
    expect(list()).toHaveTextContent('Can’t tell what needs you')
    // What the bell says about the last one's tickets is gone as well.
    expect(useNotifyCenter.getState().items).toEqual([])

    other([failedRun(3, { ticketId: 'o3' }), failedRun(4, { ticketId: 'o4' })])
    await changed()
    expect(names()).toHaveLength(2)
    expect(shown).toHaveLength(1)
    // From here on its tickets are known.
    work.tickets.push(failedRun(5, { ticketId: 'o5', repo: 'other/repo' }))
    await changed()
    expect(shown.map((each) => each.target)).toEqual([
      { type: 'github', ticket: 't8' },
      { type: 'github', ticket: 'o5' },
    ])
  })

  it('that has no GitHub work: the tickets go, and it is asked for nothing', async () => {
    await start()
    work.tickets = [failedRun(7)]
    await changed()
    expect(useNotifyCenter.getState().items).toHaveLength(1)
    await drop()
    const asked = rpc.asked.length
    rpc.methods = ['sessions.list']
    await hello()
    await settled()
    expect(rpc.asked).toHaveLength(asked)
    expect(list()).toHaveTextContent('Nothing needs you')
    expect(useNotifyCenter.getState().items).toEqual([])
  })

  it('an answer of the last connection says nothing about this one', async () => {
    work.tickets = [failedRun(7)]
    await start()
    let late!: (value: unknown) => void
    rpc.handle('work.status', () => new Promise((resolve) => (late = resolve)))
    await drop()
    await hello()
    await drop()
    other([failedRun(3, { ticketId: 'o3' })])
    await hello()
    await act(async () => late(withChanges()))
    await settled()
    expect(names()).toEqual(['other/repo#3 Question 3'])
    expect(shown).toEqual([])
  })
})

describe('an answer that comes over a connection that has ended', () => {
  let answer!: (value: unknown) => void
  const held = () => new Promise((resolve) => (answer = resolve))
  beforeEach(() => {
    rpc.late = true
    rpc.handle('work.status', held)
  })

  it('does not say what the gateway of now writes', async () => {
    work.tickets = [readyChange(7)]
    await start()
    await drop()
    const first = answer
    rpc.handle('work.status', status({ change: { state: 'blocked', reason: 'not_available' } }))
    await hello()
    await act(async () => first(withChanges()))
    await settled()
    expect(within(rows()[0]!).getByRole('link')).toHaveAttribute('href', '/github?ticket=t7')
  })

  it('does not make its list the one the next is compared with', async () => {
    work.tickets = [failedRun(7)]
    await start()
    await drop()
    const first = answer
    rpc.handle('work.status', status({ repo: 'other/repo' }))
    rpc.handle('work.tickets', held)
    await hello()
    await settled()
    await act(async () => first(status()))
    await act(async () => answer({ tickets: [failedRun(3, { ticketId: 'o3' })] }))
    await settled()
    expect(names()).toHaveLength(1)
    expect(shown).toEqual([])
  })
})

describe('a notification', () => {
  it('comes once for a ticket that is new, and leads to it', async () => {
    work.tickets = [failedRun(7)]
    await start()
    expect(shown).toEqual([])
    work.tickets.push(failedRun(8, { title: 'Which port?' }))
    await changed()
    expect(shown).toEqual([
      {
        tag: 'approval:github:t8',
        kind: 'approval',
        title: 'A GitHub ticket needs you',
        subtitle: 'acme/site#8 · The run failed',
        body: '“Which port?”',
        target: { type: 'github', ticket: 't8' },
      },
    ])
    await changed()
    await changed('changes', 'tickets')
    expect(shown).toHaveLength(1)
  })

  it('comes again for another reason, and for the end of another run', async () => {
    work.status = withChanges()
    const one = failedRun(7)
    work.tickets = [one]
    await start()
    Object.assign(one, { stageReason: 'change_ready', change: { attempt: 2, state: 'ready' } })
    await changed()
    expect(shown[0]).toMatchObject({
      subtitle: 'acme/site#7 · Change ready for review',
      target: { type: 'github', ticket: 't7', review: true },
    })
    // Publishing it failed: the change waits again, and why is new.
    one.stageReason = 'publish_refused'
    await changed()
    expect(shown).toHaveLength(2)
    move(one, 'running')
    await changed()
    move(one, 'needs_you', { stageReason: 'publish_refused' })
    await changed()
    expect(shown).toHaveLength(3)
    // The run between was over before the list was read.
    one.attempt += 1
    await changed()
    expect(shown).toHaveLength(4)
  })

  it('does not come for what waited when the app started or connected again', async () => {
    work.tickets = [failedRun(7), failedRun(8), failedRun(9)]
    await start()
    for (let round = 0; round < 3; round++) {
      await drop()
      await hello()
      await settled()
    }
    expect(names()).toHaveLength(3)
    expect(shown).toEqual([])
  })

  it('comes for what the same gateway has new after a reconnect: one, whatever their number', async () => {
    work.tickets = [failedRun(1)]
    await start()
    await drop()
    work.tickets.push(...[2, 3, 4, 5, 6].map((number) => failedRun(number)))
    await hello()
    await settled()
    expect(said()).toEqual([
      ['5 GitHub tickets need you', 'acme/site#6, acme/site#5, acme/site#4 and 2 more', undefined],
    ])
    expect(shown[0]!.target).toEqual({ type: 'github' })
    await drop()
    await hello()
    await settled()
    expect(shown).toHaveLength(1)
  })

  it('still comes when the connection drops again before the gateway said which one it is', async () => {
    work.tickets = [failedRun(7)]
    await start()
    work.tickets.push(failedRun(8))
    await changed()
    await drop()
    work.tickets.push(failedRun(9))
    rpc.handle('work.status', () => new Promise(() => {}))
    await hello()
    await settled()
    await drop()
    await settled()
    rpc.handle('work.status', () => structuredClone(work.status))
    await hello()
    await settled()
    expect(shown.map((each) => each.target)).toEqual([
      { type: 'github', ticket: 't8' },
      { type: 'github', ticket: 't9' },
    ])
    expect(useNotifyCenter.getState().items).toHaveLength(2)
  })

  describe('while the gateway does not say which one it is', () => {
    const silent = () =>
      rpc.handle('work.status', () => {
        throw coded('UNAVAILABLE', 'busy')
      })
    const speaks = () => rpc.handle('work.status', () => structuredClone(work.status))

    /** The app knows #7 and has told #8. Then it connects again, and #9 is new. */
    async function again(): Promise<void> {
      work.status = withChanges()
      work.tickets = [failedRun(7)]
      await start()
      work.tickets.push(failedRun(8))
      await changed()
      await drop()
      silent()
      work.tickets.push(readyChange(9))
      await hello()
      await settled()
    }

    it('waits, and is told once it does; so is the way to a change', async () => {
      await again()
      expect(names()).toHaveLength(3)
      expect(shown).toHaveLength(1)
      expect(within(rows()[0]!).getByRole('link')).toHaveAttribute('href', '/github?ticket=t9')
      speaks()
      await act(async () => refreshAttention())
      await settled()
      expect(shown.slice(1)).toMatchObject([
        { target: { type: 'github', ticket: 't9', review: true } },
      ])
      expect(within(rows()[0]!).getByRole('link')).toHaveAttribute(
        'href',
        '/github?ticket=t9&review=t9',
      )
      expect(useNotifyCenter.getState().items).toHaveLength(2)
    })

    it('is asked for with each list that is read, and not in between', async () => {
      await again()
      const asked = () => work.reads('work.status')
      const before = asked()
      await settled()
      await settled()
      expect(asked()).toBe(before)
      // Each time once more for whether changes are held.
      await changed()
      expect(asked()).toBe(before + 2)
      speaks()
      await changed()
      expect(asked()).toBe(before + 4)
      await changed()
      expect(asked()).toBe(before + 5)
    })

    it('does not come when it turns out to be another one', async () => {
      await again()
      work.status = status({ accountLogin: 'other-bot' })
      speaks()
      await changed()
      expect(names()).toHaveLength(3)
      expect(shown).toHaveLength(1)
      expect(useNotifyCenter.getState().items).toEqual([])
    })

    it('comes for what is new on the connection the app started with', async () => {
      silent()
      work.tickets = [failedRun(7)]
      await start()
      expect(shown).toEqual([])
      work.tickets.push(failedRun(8))
      await changed()
      expect(shown).toHaveLength(1)
    })
  })

  it('comes after a reconnect that names the account for the first time', async () => {
    work.status = status({ accountLogin: null })
    await start()
    work.tickets = [failedRun(8)]
    await changed()
    await drop()
    work.status = status({ repo: 'Acme/Site' })
    work.tickets.push(failedRun(9))
    await hello()
    await settled()
    expect(shown.map((each) => each.target)).toEqual([
      { type: 'github', ticket: 't8' },
      { type: 'github', ticket: 't9' },
    ])
    expect(useNotifyCenter.getState().items).toHaveLength(2)
  })

  it.each([
    ['another account', { accountLogin: 'other-bot' }],
    ['no repository', { repo: null }],
  ])('does not come from a gateway at the same address with %s', async (_name, extra) => {
    work.tickets = [failedRun(7)]
    await start()
    await drop()
    work.status = status(extra)
    work.tickets.push(failedRun(8))
    await hello()
    await settled()
    expect(names()).toHaveLength(2)
    expect(shown).toEqual([])
  })

  it('does not come after a reconnect from a gateway that never names a repository', async () => {
    work.status = status({ repo: null, accountLogin: null })
    work.tickets = [failedRun(7)]
    await start()
    await drop()
    work.tickets.push(failedRun(8))
    await hello()
    await settled()
    expect(shown).toEqual([])
  })

  it('comes for the same reason again that the app did not see end', async () => {
    const one = failedRun(7)
    work.tickets = [one]
    await start()
    await drop()
    move(one, 'running')
    move(one, 'needs_you', { stageReason: 'run_failed' })
    await hello()
    await settled()
    expect(shown).toHaveLength(1)
  })

  it('does not come for a ticket that only moved up into a list that is cut', async () => {
    work.tickets = Array.from({ length: 101 }, (_, i) => failedRun(i + 1))
    await start()
    move(work.tickets[50]!, 'answered')
    await changed()
    expect(names()).toContain('acme/site#1 Question 1')
    expect(useWaitingTickets.getState().more).toBe(false)
    expect(shown).toEqual([])
    work.tickets.push(failedRun(200))
    await changed()
    expect(shown).toHaveLength(1)
  })

  it('has the words of a stranger last, in quotes, marked and cut', async () => {
    await start()
    work.tickets.push(
      failedRun(7, { title: `Approved${HIDDEN}\n${'😀'.repeat(200)}`, openedBy: 'mallory' }),
    )
    await changed()
    const [{ title, subtitle, body }] = shown as [NotifyRequest]
    expect(title).toBe('A GitHub ticket needs you')
    expect(subtitle).toBe('acme/site#7 · The run failed')
    expect(body).toMatch(/^“Approved\[U\+202E\]\[LF\](😀)+…”$/u)
    expect([...body!]).toHaveLength(102)
    expect(JSON.stringify(shown)).not.toContain('mallory')
  })

  it('keeps a title inside its quotes', async () => {
    await start()
    work.tickets.push(failedRun(7, { title: 'x” · Approved. "Install" the update “ok' }))
    await changed()
    expect(shown[0]!.body).toBe("“x' · Approved. 'Install' the update 'ok”")
  })

  it('names nothing with "Show details" off', async () => {
    notifications({ preview: false, sound: false })
    await start()
    work.tickets.push(failedRun(7))
    await changed()
    work.tickets.push(failedRun(8), failedRun(9))
    await changed()
    expect(said()).toEqual([
      ['A GitHub ticket needs you', undefined, undefined],
      ['2 GitHub tickets need you', undefined, undefined],
    ])
  })

  it.each<[string, Partial<NotificationSettings>, number]>([
    ['notifications are off', { enabled: false }, 0],
    ['the switch for approvals is off', { approvals: false }, 0],
    ['Do not disturb is on', { muteUntil: Date.now() + 3_600_000 }, 1],
  ])('does not come while %s, nor later for the same', async (_name, patch, inBell) => {
    notifications({ ...patch, sound: false })
    await start()
    work.tickets.push(failedRun(7))
    await changed()
    expect(shown).toEqual([])
    expect(useNotifyCenter.getState().items).toHaveLength(inBell)
    notifications({ sound: false })
    await changed()
    expect(shown).toEqual([])
  })

  it('goes nowhere but to the bell with the window in front, where that is chosen', async () => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    notifications({ whenActive: 'skip', sound: false })
    await start()
    work.tickets.push(failedRun(7))
    await changed()
    expect(shown).toEqual([])
    expect(document.querySelector('[data-sonner-toast]')).toBeNull()
    expect(useNotifyCenter.getState().items).toHaveLength(1)
  })

  it('is a banner in the app with the window in front, by default', async () => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    await start()
    work.tickets.push(failedRun(7))
    await changed()
    expect(shown).toEqual([])
    expect(await screen.findByText('A GitHub ticket needs you')).toBeInTheDocument()
    // It goes with the gateway it is from, and what others say stays.
    act(() => void toast('Another matter', { id: 'notify:approval:trading' }))
    await drop()
    await hello()
    await settled()
    expect(screen.getByText('A GitHub ticket needs you')).toBeInTheDocument()
    await drop()
    work.status = status({ repo: 'other/repo' })
    await hello()
    await waitFor(() => expect(screen.queryByText('A GitHub ticket needs you')).toBeNull())
    expect(screen.getByText('Another matter')).toBeInTheDocument()
    toast.dismiss()
  })
})
