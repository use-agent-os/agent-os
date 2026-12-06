import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChangesSummaryWire } from '@/lib/session-panel/changes'
import type { ChildRowWire } from '@/lib/session-panel/children'
import { CHILDREN_PAGE, EVENT_SETTLE_MS } from '@/lib/session-panel/use-session-children'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import { useConnection } from '@/stores/connection'
import { FakeRpc } from '@/test/fake-rpc'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { useGateway } from '~/stores/gateway'
import { SessionView } from './SessionView'

const state = vi.hoisted(() => ({ rpc: null as unknown }))
vi.mock('@/app/providers', () => ({ useRpc: () => state.rpc }))

const PARENT = 'agent:main:webchat:parent'
const OTHER = 'agent:main:webchat:other'
const T0 = 1_796_000_000_000

let rpc: FakeRpc
let client: QueryClient

function child(id: string, extra: Partial<ChildRowWire> = {}): ChildRowWire {
  return {
    key: `agent:main:subagent:${id}`,
    agent_id: 'main',
    label: `Task ${id}`,
    status: 'done',
    created_at: T0,
    started_at: T0,
    ended_at: T0 + 48_000,
    duration_ms: 48_000,
    ...extra,
  }
}

const THREE = [
  child('a1', { label: 'Map the billing module', created_at: T0, duration_ms: 133_000 }),
  child('b2', { label: 'Write the migration', created_at: T0 + 1, duration_ms: 48_000 }),
  child('c3', {
    label: 'Review the diff',
    created_at: T0 + 2,
    duration_ms: 3_840_000,
    agent_name: 'Reviewer',
  }),
]

const SUMMARY: ChangesSummaryWire = {
  key: PARENT,
  available: true,
  added: 943,
  removed: 12,
  files_changed: 4,
  files: [
    { path: 'src/billing/invoice.py', status: 'modified', added: 40, removed: 12 },
    { path: 'src/billing/tax.py', status: 'added', added: 903, removed: 0 },
    { path: 'assets/logo.png', status: 'modified', binary: true, added: null, removed: null },
    {
      path: 'docs/billing.md',
      old_path: 'docs/invoices.md',
      status: 'renamed',
      added: 0,
      removed: 0,
    },
  ],
}

const DIFF = [
  'diff --git a/src/billing/invoice.py b/src/billing/invoice.py',
  '@@ -1,3 +1,3 @@',
  ' def total(lines):',
  '-    return sum(lines)',
  '+    return round(sum(lines), 2)',
].join('\n')

function coded(code: string, details?: Record<string, unknown>) {
  return () => {
    throw Object.assign(new Error(`gateway said ${code}`), { code, details })
  }
}

function children(rows: ChildRowWire[], extra: Record<string, unknown> = {}) {
  return { key: PARENT, children: rows, total: rows.length, offset: 0, has_more: false, ...extra }
}

function Where() {
  return <output data-testid="where">{useLocation().pathname}</output>
}

function view(sessionKey: string | null, active: boolean) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[sessionPath(PARENT)]}>
        <SessionView sessionKey={sessionKey} active={active} />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

function mount(sessionKey: string | null = PARENT, active = true) {
  const utils = render(view(sessionKey, active))
  return {
    ...utils,
    show: (key: string | null, on = true) => utils.rerender(view(key, on)),
  }
}

const row = (name: RegExp | string) => screen.findByRole('link', { name })
const subscriptionCalls = () =>
  rpc.calls.map((c) => c.method).filter((method) => method.endsWith('subscribe'))

/** IntersectionObserver the test drives: `intersect()` reports every target as on screen. */
const observers = new Set<{ callback: IntersectionObserverCallback; targets: Set<Element> }>()
class FakeIntersectionObserver {
  private entry: { callback: IntersectionObserverCallback; targets: Set<Element> }
  constructor(callback: IntersectionObserverCallback) {
    this.entry = { callback, targets: new Set<Element>() }
    observers.add(this.entry)
  }
  observe(target: Element) {
    this.entry.targets.add(target)
  }
  unobserve(target: Element) {
    this.entry.targets.delete(target)
  }
  disconnect() {
    observers.delete(this.entry)
  }
}
function intersect() {
  act(() => {
    for (const { callback, targets } of [...observers]) {
      callback(
        [...targets].map((target) => ({
          target,
          isIntersecting: true,
        })) as IntersectionObserverEntry[],
        {} as IntersectionObserver,
      )
    }
  })
}

beforeEach(() => {
  rpc = new FakeRpc()
  state.rpc = rpc
  rpc
    .handle('sessions.children', children(THREE))
    .handle('checkpoints.summary', SUMMARY)
    .handle('checkpoints.diff', { available: true, path: 'src/billing/invoice.py', text: DIFF })
    .handle('sessions.list', { sessions: [] })
  client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } })
  useConnection.setState({ state: 'connected' })
  observers.clear()
  vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('Session tab: where it has nothing to ask', () => {
  it('shows the offline state while the gateway is not running, and asks nothing', () => {
    useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'stopped' } })
    mount()
    expect(screen.getByText('The gateway is not running. Start it from the sidebar.')).toBeVisible()
    expect(rpc.calls).toEqual([])
  })

  it('asks for a conversation when none is open', () => {
    mount(null)
    expect(screen.getByText('Open a conversation to see its session')).toBeVisible()
    expect(rpc.callsTo('sessions.children')).toEqual([])
    expect(rpc.callsTo('checkpoints.summary')).toEqual([])
  })
})

describe('Session tab: overview', () => {
  it('shows three finished subagents and the changes, each under its heading', async () => {
    mount()
    const first = await row('Map the billing module, Done, 2m 13s. Open session')
    expect(first).toHaveAttribute('href', sessionPath('agent:main:subagent:a1'))
    expect(first).toHaveAttribute('title', 'Map the billing module\nDone · main')
    expect(first).toHaveAttribute('data-status', 'done')
    expect(await row('Write the migration, Done, 48s. Open session')).toBeVisible()
    // The agent's name rides on the row's name and tooltip.
    const third = await row('Review the diff (Reviewer), Done, 1h 04m. Open session')
    expect(third).toHaveAttribute('title', 'Review the diff\nDone · Reviewer')

    const environment = screen.getByRole('region', { name: 'Environment' })
    const changes = await within(environment).findByRole('button', {
      name: 'Changes +943 −12, show the changed files',
    })
    expect(within(changes).getByText('+943')).toHaveClass('sv-added')
    expect(within(changes).getByText('−12')).toHaveClass('sv-removed')

    const subagents = screen.getByRole('region', { name: /^Subagents/ })
    expect(within(subagents).getByRole('heading')).toHaveTextContent('Subagents3, 3 subagents')
    expect(within(subagents).getByRole('list', { name: 'Subagents of this conversation' })).toBe(
      first.closest('ul'),
    )
    expect(rpc.callsTo('sessions.children')).toEqual([
      { key: PARENT, limit: CHILDREN_PAGE, offset: 0 },
    ])
  })

  it('names each state, shows no duration while queued, and badges the avatar', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0 + 200_000)
    rpc.handle(
      'sessions.children',
      children([
        child('q', { label: 'Wait in line', status: 'queued', started_at: null, ended_at: null }),
        child('r', {
          label: 'Crunch the numbers',
          status: 'running',
          started_at: T0 + 80_000,
          ended_at: null,
          duration_ms: null,
        }),
        child('d', { label: 'Collect sources' }),
        child('f', { label: 'Fetch the feed', status: 'failed', task_status: 'timeout' }),
        child('c', { label: 'Draft the summary', status: 'cancelled' }),
      ]),
    )
    mount()
    await act(() => vi.advanceTimersByTimeAsync(50))

    const names = screen.getAllByRole('link').map((link) => link.getAttribute('aria-label'))
    expect(names).toEqual([
      'Wait in line, Queued. Open session',
      'Crunch the numbers, Running, 2m 00s. Open session',
      'Collect sources, Done, 48s. Open session',
      'Fetch the feed, Failed (timed out), 48s. Open session',
      'Draft the summary, Cancelled, 48s. Open session',
    ])
    const rows = screen.getAllByRole('link')
    expect(rows.map((link) => link.dataset.status)).toEqual([
      'queued',
      'running',
      'done',
      'failed',
      'cancelled',
    ])
    for (const link of rows) {
      const avatar = link.querySelector('.sv-subagent__avatar')!
      // Decorative: the link's name already says label, status and duration.
      expect(avatar).toHaveAttribute('aria-hidden', 'true')
      expect(avatar.querySelector('svg.sv-avatar')).not.toBeNull()
      expect(avatar.querySelector('.sv-badge')).toHaveAttribute('data-status', link.dataset.status)
    }
    // Queued has no time yet: the slot says so instead.
    expect(rows[0]!.querySelector('.sv-subagent__time')).toHaveTextContent('Queued')
    // Only the running badge has the core the ring pulses from.
    expect(rows[1]!.querySelector('.sv-badge__core')).not.toBeNull()
    expect(rows[2]!.querySelector('.sv-badge__core')).toBeNull()
    // The heading's count is live while something still runs.
    expect(document.querySelector('.sv-count')).toHaveAttribute('data-live', 'true')

    // The running row ticks by itself; finished ones stay put.
    await act(() => vi.advanceTimersByTimeAsync(3_000))
    expect(rows[1]).toHaveAccessibleName('Crunch the numbers, Running, 2m 03s. Open session')
    expect(rows[2]).toHaveAccessibleName('Collect sources, Done, 48s. Open session')
  })

  it('does not tick or poll while the tab is not the one on screen', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0 + 200_000)
    rpc.handle(
      'sessions.children',
      children([child('r', { status: 'running', started_at: T0 + 80_000, ended_at: null })]),
    )
    const { show } = mount()
    await act(() => vi.advanceTimersByTimeAsync(50))
    show(PARENT, false)
    const link = screen.getByRole('link')
    const before = link.getAttribute('aria-label')
    const asked = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(link).toHaveAttribute('aria-label', before)
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked)
  })

  it('asks the engine nothing until the tab has been shown for the conversation', async () => {
    vi.useFakeTimers()
    const asked = () =>
      rpc.calls.filter(
        (c) => c.method === 'sessions.children' || c.method.startsWith('checkpoints.'),
      )
    // The panel is open on Files: conversations come and go behind it.
    const { show } = mount(PARENT, false)
    await act(() => vi.advanceTimersByTimeAsync(50))
    show(OTHER, false)
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(asked()).toHaveLength(0)
    expect(screen.queryByRole('link')).toBeNull()

    // Session is selected: now it asks, for the conversation on screen.
    show(OTHER, true)
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(asked().map((c) => [c.method, (c.params as { key: string }).key])).toEqual(
      expect.arrayContaining([
        ['sessions.children', OTHER],
        ['checkpoints.summary', OTHER],
      ]),
    )
    expect(screen.getAllByRole('link')).toHaveLength(3)

    // Back on Files: what it showed stays, and nothing more is asked.
    show(OTHER, false)
    const before = asked().length
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(screen.getAllByRole('link')).toHaveLength(3)
    expect(asked()).toHaveLength(before)

    // Another conversation while on Files, and back again: still nothing.
    show(PARENT, false)
    show(OTHER, false)
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    expect(asked()).toHaveLength(before)
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('gives each row the avatar the shared generator draws from its key', async () => {
    mount()
    await row(/Map the billing module/)
    const shown = screen
      .getAllByRole('link')
      .map((link) => link.querySelector('svg.sv-avatar')!.getAttribute('data-avatar'))
    expect(shown).toEqual(THREE.map((c) => avatarId(avatarFor(c.key))))
  })

  it('says so when the session has no subagents and no checkpoints', async () => {
    rpc
      .handle('sessions.children', children([]))
      .handle('checkpoints.summary', { key: PARENT, available: false, reason: 'no_checkpoints' })
    mount()
    expect(await screen.findByText('No subagents yet')).toBeVisible()
    expect(
      await screen.findByRole('button', { name: 'Changes None yet, show details' }),
    ).toBeVisible()
    expect(screen.queryByRole('link')).toBeNull()
    expect(document.querySelector('.sv-count')).toBeNull()
  })

  it.each([
    ['disabled', 'Off'],
    ['git_missing', 'Unavailable'],
    ['error', 'Unavailable'],
  ])('reads a %s summary as %s on the Changes row', async (reason, word) => {
    rpc.handle('checkpoints.summary', { key: PARENT, available: false, reason })
    mount()
    expect(
      await screen.findByRole('button', { name: `Changes ${word}, show details` }),
    ).toBeVisible()
  })

  it('marks a summary some workspaces could not answer for', async () => {
    rpc.handle('checkpoints.summary', { ...SUMMARY, partial: true })
    mount()
    const changes = await screen.findByRole('button', {
      name: 'Changes +943 −12, may be incomplete, show the changed files',
    })
    expect(changes).toHaveAttribute(
      'title',
      'Some workspaces could not be read, so the changes may be incomplete.',
    )
  })

  it('starts another conversation on the overview, with its own rows', async () => {
    const user = userEvent.setup()
    const { show } = mount()
    await user.click(await screen.findByRole('button', { name: /^Changes \+943/ }))
    expect(await screen.findByRole('list', { name: 'Changed files' })).toBeVisible()
    rpc.handle('sessions.children', children([child('z9', { label: 'Other work' })]))
    show(OTHER)
    expect(await row(/Other work/)).toBeVisible()
    expect(screen.queryByRole('list', { name: 'Changed files' })).toBeNull()
    expect(rpc.callsTo('sessions.children').at(-1)).toMatchObject({ key: OTHER })
  })
})

describe('Session tab: a status note', () => {
  it("shows a child's own note as plain text under its label", async () => {
    rpc.handle(
      'sessions.children',
      children([
        child('n1', {
          label: 'Fix the flaky test',
          status_note: {
            phase: 'blocked',
            note: '<b>waiting</b>\nfor the\u202e fixture',
            updated_at: T0,
          },
        }),
      ]),
    )
    mount()
    const noted = await row(/Fix the flaky test/)
    const note = noted.querySelector('.sv-subagent__note')
    expect(note).toHaveAttribute('data-phase', 'blocked')
    expect(note).toHaveTextContent('Blocked: <b>waiting</b> for the fixture')
    expect(note!.querySelector('b')).toBeNull()
    expect(noted).toHaveAttribute(
      'title',
      'Fix the flaky test\nDone · main\nBlocked: <b>waiting</b> for the fixture',
    )
  })
})

describe('Session tab: opening a subagent', () => {
  it('opens the child conversation on click and on Enter, pushed so Back returns', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row(/Write the migration/))
    expect(screen.getByTestId('where')).toHaveTextContent(sessionPath('agent:main:subagent:b2'))

    const third = await row(/Review the diff/)
    third.focus()
    await user.keyboard('{Enter}')
    expect(screen.getByTestId('where')).toHaveTextContent(sessionPath('agent:main:subagent:c3'))
  })

  it('moves between rows with the arrow keys, Home and End', async () => {
    const user = userEvent.setup()
    mount()
    const first = await row(/Map the billing module/)
    const [, second, third] = screen.getAllByRole('link')
    first.focus()
    await user.keyboard('{ArrowDown}')
    expect(second).toHaveFocus()
    await user.keyboard('{End}')
    expect(third).toHaveFocus()
    await user.keyboard('{ArrowDown}')
    expect(third).toHaveFocus()
    await user.keyboard('{Home}')
    expect(first).toHaveFocus()
    await user.keyboard('{ArrowUp}')
    expect(first).toHaveFocus()
  })
})

describe('Session tab: many subagents', () => {
  const page = (offset: number, more: boolean) => {
    const rows = Array.from({ length: 2 }, (_, i) =>
      child(`p${offset + i}`, { label: `Step ${offset + i + 1}`, created_at: T0 + offset + i }),
    )
    return { key: PARENT, children: rows, total: 6, offset, has_more: more }
  }

  beforeEach(() => {
    rpc.handle('sessions.children', ({ offset }: { offset?: number }) =>
      page(Number(offset ?? 0), Number(offset ?? 0) < 4),
    )
  })

  it('loads one more page by itself when Show more scrolls into view, then waits for a press', async () => {
    const user = userEvent.setup()
    mount()
    await row(/Step 2,/)
    expect(screen.getAllByRole('link')).toHaveLength(2)
    // The heading counts every child the gateway knows, not just the loaded page.
    expect(document.querySelector('.sv-count')).toHaveTextContent('6')

    intersect()
    await row(/Step 4,/)
    expect(rpc.callsTo('sessions.children').map((p) => p.offset)).toEqual([0, 2])

    // Still in view, but the one page it loads by itself is spent.
    intersect()
    intersect()
    await act(() => Promise.resolve())
    expect(rpc.callsTo('sessions.children').map((p) => p.offset)).toEqual([0, 2])

    await user.click(screen.getByRole('button', { name: 'Show more' }))
    await row(/Step 6,/)
    expect(rpc.callsTo('sessions.children').map((p) => p.offset)).toEqual([0, 2, 4])
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
  })

  it('keeps the one-page cap after leaving for the changes and coming back', async () => {
    const user = userEvent.setup()
    mount()
    await row(/Step 2,/)
    intersect()
    await row(/Step 4,/)
    await user.click(screen.getByRole('button', { name: /^Changes \+943/ }))
    await user.click(await screen.findByRole('button', { name: 'Back to the session' }))
    await row(/Step 4,/)
    intersect()
    await act(() => Promise.resolve())
    expect(rpc.callsTo('sessions.children').map((p) => p.offset)).toEqual([0, 2])
  })
})

describe('Session tab: refused, missing and failed', () => {
  it('shows a refusal as an error with Try again: not retried, never read as a missing method', async () => {
    const user = userEvent.setup()
    rpc.handle('sessions.children', coded('FORBIDDEN'))
    rpc.handle('sessions.list', {
      sessions: [{ key: 'agent:main:subagent:x', parent_session_key: PARENT, display_name: 'X' }],
    })
    mount()
    const alert = await screen.findByText('Could not load the subagents.')
    expect(alert.closest('[role="alert"]')).toHaveTextContent('gateway said FORBIDDEN')
    // No fallback: the session list's rows are not passed off as the answer.
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.queryByText(/Listed from the recent conversations/)).toBeNull()
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)

    rpc.handle('sessions.children', children(THREE))
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await row(/Map the billing module/)).toBeVisible()
    expect(rpc.callsTo('sessions.children')).toHaveLength(2)
  })

  it('shows a refused changes summary as an error too, and keeps the row hidden from nobody', async () => {
    rpc.handle('checkpoints.summary', coded('FORBIDDEN'))
    mount()
    expect(await screen.findByText('Could not load the workspace changes.')).toBeVisible()
    expect(screen.getByRole('region', { name: 'Environment' })).toBeVisible()
    expect(rpc.callsTo('checkpoints.summary')).toHaveLength(1)
  })

  it('retries an ordinary failure, then shows it with Try again', async () => {
    rpc.handle('sessions.children', coded('INTERNAL'))
    mount()
    expect(await screen.findByText('Could not load the subagents.')).toBeVisible()
    // The first ask and two retries.
    expect(rpc.callsTo('sessions.children')).toHaveLength(3)
    expect(screen.getByRole('button', { name: 'Try again' })).toBeVisible()
  })

  it('reads a conversation the engine has not seen yet (not sent) as one with no subagents', async () => {
    rpc
      .handle('sessions.children', coded('NOT_FOUND', { code: 'session.not_found' }))
      .handle('checkpoints.summary', { key: PARENT, available: false, reason: 'no_checkpoints' })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mount()
    // Asked once and answered at once: no retry, so no wait behind a spinner.
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(screen.getByText('No subagents yet')).toBeVisible()
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
    expect(screen.queryByText('Could not load the subagents.')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()

    // The first message is sent and spawns a child: the next poll lists it.
    rpc.handle('sessions.children', children([THREE[0]!]))
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(screen.getAllByRole('link')).toHaveLength(1)
  })

  it('falls back to the session list when the engine answers METHOD_NOT_FOUND, and hides Changes', async () => {
    rpc
      .handle('sessions.children', coded('METHOD_NOT_FOUND'))
      .handle('checkpoints.summary', coded('METHOD_NOT_FOUND'))
      .handle('sessions.list', {
        sessions: [
          {
            key: 'agent:main:subagent:old2',
            parent_session_key: PARENT,
            display_name: 'Second',
            created_at: T0 + 5,
          },
          {
            key: 'agent:main:subagent:old1',
            parent_session_key: PARENT,
            display_name: 'First',
            created_at: T0 + 1,
          },
          { key: OTHER, display_name: 'Not a child' },
        ],
      })
    mount()
    await row(/^First,/)
    expect(screen.getAllByRole('link').map((link) => link.textContent)).toEqual([
      expect.stringContaining('First'),
      expect.stringContaining('Second'),
    ])
    expect(
      screen.getByText(
        'Listed from the recent conversations: this engine cannot list subagents itself.',
      ),
    ).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Environment' })).toBeNull())
    // A missing method is asked for once.
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
    expect(rpc.callsTo('checkpoints.summary')).toHaveLength(1)
  })

  it('asks an older engine for neither method when its handshake lists neither', async () => {
    rpc.methods = ['sessions.list', 'sessions.subscribe']
    rpc.handle('sessions.list', {
      sessions: [{ key: 'agent:main:subagent:old1', parent_session_key: PARENT, subject: 'S' }],
    })
    mount()
    expect(await screen.findByRole('link')).toHaveAttribute(
      'href',
      sessionPath('agent:main:subagent:old1'),
    )
    expect(screen.queryByRole('region', { name: 'Environment' })).toBeNull()
    expect(rpc.callsTo('sessions.children')).toEqual([])
    expect(rpc.callsTo('checkpoints.summary')).toEqual([])
  })
})

describe('Session tab: the app owns the sessions subscription', () => {
  it('never subscribes and never unsubscribes: shown, hidden, shown, reconnected, gone', async () => {
    const { show, unmount } = mount()
    await row(/Map the billing module/)
    show(PARENT, false)
    show(PARENT, true)
    act(() => rpc.emit('_hello', {}))
    show(OTHER, true)
    await act(() => Promise.resolve())
    unmount()
    await act(() => Promise.resolve().then(() => Promise.resolve()))
    expect(subscriptionCalls()).toEqual([])
  })

  it("still refreshes on a child's event, which the app's own subscription delivers", async () => {
    vi.useFakeTimers()
    mount()
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)

    // Another parent's child: not ours.
    act(() =>
      rpc.emit('sessions.changed', { key: 'agent:main:subagent:zz', parent_session_key: OTHER }),
    )
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 20))
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)

    rpc.handle('sessions.children', children([...THREE, child('n4', { label: 'New arrival' })]))
    act(() =>
      rpc.emit('sessions.changed', { key: 'agent:main:subagent:n4', parent_session_key: PARENT }),
    )
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 20))
    expect(rpc.callsTo('sessions.children')).toHaveLength(2)
    expect(screen.getByRole('link', { name: /New arrival/ })).toBeVisible()
    expect(subscriptionCalls()).toEqual([])
  })
})

describe('Session tab: changes', () => {
  async function openChanges() {
    const user = userEvent.setup()
    const utils = mount()
    await user.click(await screen.findByRole('button', { name: /^Changes/ }))
    return { user, ...utils }
  }

  it('lists the files and shows the first text file’s highlighted diff', async () => {
    const { user } = await openChanges()
    // Focus lands on Back; the title says how much changed.
    const back = screen.getByRole('button', { name: 'Back to the session' })
    expect(back).toHaveFocus()
    // Under the workspace's h2, as the overview's groups are.
    expect(screen.getByRole('heading', { level: 3, name: 'Changes' })).toBeVisible()
    expect(screen.getByText('4 files · +943 −12')).toBeVisible()

    const files = within(screen.getByRole('list', { name: 'Changed files' })).getAllByRole('button')
    expect(files.map((file) => file.getAttribute('aria-label'))).toEqual([
      'src/billing/invoice.py, Modified. 40 added, 12 removed',
      'src/billing/tax.py, Added. 903 added, 0 removed',
      'assets/logo.png, Modified. Binary',
      'docs/billing.md, Renamed. 0 added, 0 removed',
    ])
    expect(files[0]).toHaveAttribute('aria-current', 'true')
    expect(files[3]).toHaveAttribute('title', 'docs/billing.md\nRenamed from docs/invoices.md')
    expect(files.map((file) => file.querySelector('.sv-file__status')!.textContent)).toEqual([
      'M',
      'A',
      'M',
      'R',
    ])

    const diff = await screen.findByRole('region', { name: 'Diff of src/billing/invoice.py' })
    expect(diff).toHaveAttribute('tabindex', '0')
    expect(diff.querySelector('.hljs-addition')!.textContent).toBe(
      '+    return round(sum(lines), 2)',
    )
    expect(diff.querySelector('.hljs-deletion')!.textContent).toBe('-    return sum(lines)')
    expect(rpc.callsTo('checkpoints.diff')).toEqual([
      { key: PARENT, path: 'src/billing/invoice.py' },
    ])

    // A binary file says so, and is never asked for.
    await user.click(files[2]!)
    expect(screen.getByText('Binary file')).toBeVisible()
    expect(rpc.callsTo('checkpoints.diff')).toHaveLength(1)

    // Up and Down move between files, as in the Files tree.
    files[0]!.focus()
    await user.keyboard('{ArrowDown}')
    expect(files[1]).toHaveFocus()

    // Back returns to the overview, focus on the row that opened the changes.
    await user.click(back)
    expect(await screen.findByRole('button', { name: /^Changes \+943/ })).toHaveFocus()
  })

  it('lays out a long list and a long diff in pieces the app can skip, every line still there', async () => {
    const lines = Array.from({ length: 450 }, (_, i) => `+line ${i}\tend`)
    // Blank lines on both sides of the first cut (the diff's lines 199 and 200), and a CRLF.
    lines[197] = lines[198] = ''
    lines[300] = '+crlf\r'
    const text = `diff --git a/big.py b/big.py\n@@ -0,0 +1,450 @@\n${lines.join('\n')}\n`
    const files = Array.from({ length: 1000 }, (_, i) => ({
      path: `src/f${i}.py`,
      status: 'added',
      added: 1,
      removed: 0,
    }))
    rpc
      .handle('checkpoints.summary', { ...SUMMARY, files, files_changed: 1000 })
      .handle('checkpoints.diff', { available: true, path: 'src/f0.py', text })
    await openChanges()
    const items = within(screen.getByRole('list', { name: 'Changed files' })).getAllByRole(
      'listitem',
    )
    expect(items).toHaveLength(1000)
    expect(items.every((item) => item.classList.contains('sv-changes__item'))).toBe(true)

    const diff = await screen.findByRole('region', { name: 'Diff of src/f0.py' })
    await waitFor(() => expect(diff.querySelectorAll('.nd-block')).toHaveLength(3))
    const blocks = [...diff.querySelectorAll<HTMLElement>('.nd-block')]
    // 452 lines: 200, 200, 52. The lines of the whole are the diff, blank lines included.
    expect(blocks.map((b) => b.style.getPropertyValue('--nd-lines'))).toEqual(['200', '200', '52'])
    const code = (block: Element) =>
      [...block.querySelectorAll('.nd-code')].map((c) => c.textContent)
    expect(code(blocks[0]!).slice(-2)).toEqual(['+line 196\tend', ''])
    expect(code(blocks[1]!).slice(0, 2)).toEqual(['', '+line 199\tend'])
    expect(blocks.flatMap(code).join('\n') + '\n').toBe(text.replace('\r\n', '\n'))
    expect([...blocks[2]!.querySelectorAll('.hljs-addition')].at(-1)).toHaveTextContent('+line 449')
  })

  it('names the count in the singular for one file', async () => {
    rpc.handle('checkpoints.summary', {
      ...SUMMARY,
      files_changed: 1,
      added: 4,
      removed: 0,
      files: [SUMMARY.files![0]!],
    })
    await openChanges()
    expect(screen.getByText('1 file · +4 −0')).toBeVisible()
  })

  it('shows the display path of a multi-root session, never the host root, and asks with the raw path and root', async () => {
    rpc.handle('checkpoints.summary', {
      ...SUMMARY,
      files_changed: 2,
      files: [
        {
          path: 'src/app.py',
          display_path: 'api/src/app.py',
          root: '/srv/checkouts/api',
          root_label: 'api',
          status: 'modified',
          added: 2,
          removed: 1,
        },
        {
          path: 'src/app.py',
          display_path: 'web/src/app.py',
          root: '/srv/checkouts/web',
          root_label: 'web',
          status: 'modified',
          added: 3,
          removed: 0,
        },
      ],
    })
    const { user } = await openChanges()
    await screen.findByRole('region', { name: 'Diff of api/src/app.py' })
    await user.click(screen.getByRole('button', { name: /^web\/src\/app\.py, Modified/ }))
    await screen.findByRole('region', { name: 'Diff of web/src/app.py' })
    expect(rpc.callsTo('checkpoints.diff')).toEqual([
      { key: PARENT, path: 'src/app.py', root: '/srv/checkouts/api' },
      { key: PARENT, path: 'src/app.py', root: '/srv/checkouts/web' },
    ])
    expect(document.body).not.toHaveTextContent('/srv/checkouts')
  })

  it('says when a diff was cut at the engine’s cap, with the sizes when it knows them', async () => {
    rpc.handle('checkpoints.diff', {
      available: true,
      text: DIFF,
      truncated: true,
      total_bytes: 4 * 1024 * 1024,
    })
    await openChanges()
    const note = await screen.findByRole('note')
    expect(note).toHaveTextContent(
      /^The diff is too long to show in full: showing the first \d+ B of 4 MiB\.$/,
    )
  })

  it('explains a file that left the list (checkpoints.unknown_path)', async () => {
    rpc.handle('checkpoints.diff', coded('INVALID_REQUEST', { code: 'checkpoints.unknown_path' }))
    await openChanges()
    expect(
      await screen.findByText(
        'This file is no longer among the changes. Refresh to see the current list.',
      ),
    ).toBeVisible()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeVisible()
  })

  it.each([
    ['no_checkpoints', 'No file changes yet'],
    ['disabled', 'Checkpoints are turned off'],
    ['git_missing', 'Git is not installed'],
    ['error', 'Could not compute the changes'],
  ])('explains a summary that is unavailable: %s', async (reason, title) => {
    rpc.handle('checkpoints.summary', { key: PARENT, available: false, reason })
    await openChanges()
    expect(screen.getByText(title)).toBeVisible()
    expect(screen.queryByRole('list', { name: 'Changed files' })).toBeNull()
  })

  it('refreshes past the engine’s cache on Refresh, and reads the open diff again', async () => {
    const { user } = await openChanges()
    await screen.findByRole('region', { name: /^Diff of/ })
    rpc.handle('checkpoints.diff', {
      available: true,
      text: DIFF.replace('round(sum(lines), 2)', 'round(sum(lines), 4)'),
    })
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() =>
      expect(rpc.callsTo('checkpoints.summary').at(-1)).toEqual({ key: PARENT, refresh: true }),
    )
    await waitFor(() =>
      expect(document.querySelector('.hljs-addition')).toHaveTextContent('round(sum(lines), 4)'),
    )
  })

  it('spins Refresh for the user’s own refresh only, never for a background poll', async () => {
    const { user } = await openChanges()
    await screen.findByRole('list', { name: 'Changed files' })
    const button = screen.getByRole('button', { name: 'Refresh' })
    let answer: (value: unknown) => void = () => undefined
    rpc.handle('checkpoints.summary', () => new Promise((resolve) => (answer = resolve)))

    // A poll (or an event's refetch) is in flight: the button is as it was, and usable.
    act(() => void client.refetchQueries({ queryKey: ['session-panel', 'changes', PARENT] }))
    await waitFor(() => expect(rpc.callsTo('checkpoints.summary').at(-1)).toEqual({ key: PARENT }))
    expect(client.isFetching({ queryKey: ['session-panel', 'changes', PARENT] })).toBe(1)
    expect(button).not.toHaveAttribute('data-spinning')
    expect(button).not.toHaveAttribute('aria-disabled')
    await act(async () => answer(SUMMARY))

    // The user's refresh: spinning and busy until the engine has answered.
    await user.click(button)
    await waitFor(() => expect(button).toHaveAttribute('data-spinning', 'true'))
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(rpc.callsTo('checkpoints.summary').at(-1)).toEqual({ key: PARENT, refresh: true })
    await act(async () => answer(SUMMARY))
    await waitFor(() => expect(button).not.toHaveAttribute('data-spinning'))
    expect(button).not.toHaveAttribute('aria-disabled')
  })

  it('lands on the overview when the engine stops answering for the changes', async () => {
    await openChanges()
    await screen.findByRole('list', { name: 'Changed files' })
    rpc.handle('checkpoints.summary', coded('METHOD_NOT_FOUND'))
    await act(() => client.refetchQueries({ queryKey: ['session-panel', 'changes', PARENT] }))
    expect(await row(/Map the billing module/)).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Environment' })).toBeNull()
    expect(document.querySelector('.sv')).toHaveFocus()
  })

  it('strips bidi controls from a path it shows, and asks with the raw one', async () => {
    const raw = 'docs/invoice‮fdp.exe'
    rpc.handle('checkpoints.summary', {
      ...SUMMARY,
      files_changed: 1,
      files: [{ path: raw, status: 'added', added: 1, removed: 0 }],
    })
    await openChanges()
    expect(await screen.findByRole('region', { name: 'Diff of docs/invoicefdp.exe' })).toBeVisible()
    expect(rpc.callsTo('checkpoints.diff')).toEqual([{ key: PARENT, path: raw }])
  })
})

describe('Session tab: on screen', () => {
  it('fills its pane and never sets the Tab order itself', async () => {
    mount()
    const first = await row(/Map the billing module/)
    // Rows are real links and buttons: reachable with Tab, no positive tabindex.
    expect(first).not.toHaveAttribute('tabindex')
    expect(fireEvent.keyDown(first, { key: 'Escape' })).toBe(true)
    // The tab's own root takes focus only when the changes go away under it.
    expect(document.querySelector('.sv')).toHaveAttribute('tabindex', '-1')
  })
})

describe('Session tab: line notes on the changes', () => {
  it('notes a line, keeps it on the gateway and sends the notes as one message', async () => {
    let stored = { notes: [] as unknown[], updatedAt: 0 }
    rpc
      .handle('sessions.diff_notes.get', () => ({ sessionKey: PARENT, ...structuredClone(stored) }))
      .handle('sessions.diff_notes.set', (p: { notes?: unknown[] }) => {
        stored = { notes: structuredClone(p.notes ?? []), updatedAt: stored.updatedAt + 1 }
        return { sessionKey: PARENT, ...structuredClone(stored) }
      })
      .handle('chat.send', { runId: 'r1' })
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('button', { name: /^Changes/ }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/billing/invoice.py' })
    await user.click(await within(diff).findByRole('button', { name: 'Note line 2' }))
    await user.type(
      screen.getByRole('textbox', { name: 'Note on Line 2 (Markdown)' }),
      'Round **after** summing?',
    )
    await user.click(screen.getByRole('button', { name: 'Save note' }))
    await waitFor(() => expect(rpc.callsTo('sessions.diff_notes.set')).toHaveLength(1))
    expect(
      (rpc.callsTo('sessions.diff_notes.set')[0]!.notes as Record<string, unknown>[])[0],
    ).toMatchObject({
      path: 'src/billing/invoice.py',
      start: 2,
      end: 2,
      anchor: { lines: ['+    return round(sum(lines), 2)'] },
    })

    await user.click(await screen.findByRole('button', { name: 'Send 1 note' }))
    // The exact message shows first; only its Send sends it, once.
    const review = await screen.findByRole('region', { name: 'Message to send' })
    const message =
      'Notes on your changes:\n\n- src/billing/invoice.py:L2\n  > Round **after** summing?'
    expect(
      within(review).getByLabelText('The message, exactly as it will be sent').textContent,
    ).toBe(message)
    expect(rpc.callsTo('chat.send')).toEqual([])
    await user.click(within(review).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
    expect(rpc.callsTo('chat.send')[0]).toMatchObject({ sessionKey: PARENT, message })
    expect(typeof rpc.callsTo('chat.send')[0]!.idempotency_key).toBe('string')
  })
})
