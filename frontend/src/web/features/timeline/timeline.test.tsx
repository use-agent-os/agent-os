import '@/test/web'
import { focusManager } from '@tanstack/react-query'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FakeRpc } from '@/test/fake-rpc'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { RpcError } from '@/lib/ws-rpc'
import type { TimelineEvent } from './logic'
import { LIVE_SETTLE_MS } from './TimelinePage'

const SESSION = 'agent:main:webchat:owner'
const OTHER = 'agent:main:webchat:other'
const CHILD = 'agent:coder:subagent:c1'

function ev(extra: Partial<TimelineEvent> & Pick<TimelineEvent, 'id' | 'kind'>): TimelineEvent {
  return {
    ts: NOW - 60_000,
    sessionKey: SESSION,
    title: null,
    state: 'done',
    ref: {},
    ...extra,
  }
}

const TURN_END = ev({
  id: 'turn:t1:end',
  kind: 'turn',
  ts: NOW - 30_000,
  ref: { taskId: 't1', phase: 'end', durationMs: 75_000 },
})
const TOOL = ev({ id: 'tool:9:0', kind: 'tool', ts: NOW - 40_000, title: 'exec_command' })
const TOOL_FAILED = ev({
  id: 'tool:9:1',
  kind: 'tool',
  ts: NOW - 40_000,
  title: 'read_file',
  state: 'failed',
})
const TOOL_UNNAMED = ev({
  id: 'tool:8:0',
  kind: 'tool',
  ts: NOW - 45_000,
  ref: { unnamed: 'not_identifier' },
})
const TOOL_ACP = ev({ id: 'tool:7:0', kind: 'tool', ts: NOW - 46_000, ref: { unnamed: 'acp' } })
const CHILD_STARTED = ev({
  id: `subagent:${CHILD}`,
  kind: 'subagent',
  ts: NOW - 50_000,
  state: 'running',
  ref: { childSessionKey: CHILD, childKind: 'subagent', agentId: 'coder' },
})
const ERROR = ev({
  id: 'error:t2',
  kind: 'error',
  ts: NOW - 20_000,
  state: 'failed',
  title: 'ProviderError',
  sessionKey: OTHER,
})
const APPROVAL = ev({
  id: 'approval:exec:a1',
  kind: 'approval',
  ts: NOW - 10_000,
  state: 'needs_you',
  title: 'exec_command',
  ref: { approvalId: 'a1', namespace: 'exec' },
})
const COMPACTION = ev({
  id: 'compaction:3',
  kind: 'compaction',
  ts: NOW - 55_000,
  title: 'auto',
  ref: { removed: 12, kept: 4, tokensBefore: 90_000, tokensAfter: 20_000 },
})

type Page = { events: TimelineEvent[]; nextCursor?: string | null; truncated?: boolean }

function timelineRpc(answer: (params: Record<string, unknown>) => Page): FakeRpc {
  return shellRpc()
    .handle('activity.timeline', (params: Record<string, unknown>) => ({
      nextCursor: null,
      truncated: false,
      ...answer(params),
      now: NOW,
    }))
    .handle('sessions.subscribe', { subscribed: true })
    .handle('sessions.unsubscribe', { subscribed: false })
    .handle('sessions.messages.subscribe', { subscribed: true })
    .handle('sessions.messages.unsubscribe', { subscribed: false })
}

const timelineCalls = (rpc: FakeRpc) => rpc.callsTo('activity.timeline')

/** The list of events, by day. */
function feed(): HTMLElement {
  const el = document.querySelector<HTMLElement>('[data-timeline-events]')
  if (!el) throw new Error('no event list yet')
  return el
}

/** What a page of `activity.timeline` holds right now, by event id. */
function shownIds(): string[] {
  return within(feed())
    .getAllByRole('listitem')
    .map((li) => li.getAttribute('data-event-id') ?? '')
}

beforeEach(() => {
  resetShellState()
})

describe('Activity timeline', () => {
  it('lists every session’s events by day with links to each session and the inbox', async () => {
    const rpc = timelineRpc(() => ({ events: [APPROVAL, ERROR, TURN_END, CHILD_STARTED] }))
    renderShell('/timeline', rpc)

    expect(
      await screen.findByRole('heading', { name: 'Activity timeline', level: 1 }),
    ).toBeVisible()
    await waitFor(() => feed())
    expect(screen.getByRole('heading', { name: 'Today', level: 2 })).toBeVisible()
    const items = within(feed()).getAllByRole('listitem')
    expect(items).toHaveLength(4)
    expect(within(items[0]!).getByText('Waiting for your approval: exec_command')).toBeVisible()
    expect(within(items[0]!).getByRole('link', { name: /Answer in the inbox/ })).toHaveAttribute(
      'href',
      '/inbox',
    )
    expect(within(items[1]!).getByText('Error: ProviderError')).toBeVisible()
    expect(within(items[1]!).getByRole('link', { name: /in webchat:other/ })).toHaveAttribute(
      'href',
      `/timeline?session=${encodeURIComponent(OTHER)}`,
    )
    expect(within(items[2]!).getByText('Turn finished')).toBeVisible()
    expect(within(items[2]!).getByText('ran 1m 15s')).toBeVisible()
    expect(within(items[3]!).getByText('Started a subagent')).toBeVisible()
    expect(within(items[3]!).getByRole('link', { name: /subagent:c1/ })).toHaveAttribute(
      'href',
      `/timeline?session=${encodeURIComponent(CHILD)}`,
    )
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100 })
    // The runtime-wide view offers only the kinds it can list.
    const kinds = screen.getByRole('group', { name: /Show these kinds of events/ })
    expect(
      within(kinds)
        .getAllByRole('button')
        .map((b) => b.textContent),
    ).toEqual(['Turns', 'Subagents', 'Scheduled', 'Errors', 'Approvals'])
    expect(screen.getByText(/Open a session to see its tool calls/)).toBeVisible()
  })

  it('shows one session’s tool calls by name, never naming an unnamed one', async () => {
    const rpc = timelineRpc(() => ({
      events: [TURN_END, TOOL_FAILED, TOOL, TOOL_UNNAMED, COMPACTION, TOOL_ACP],
    }))
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)

    await waitFor(() => feed())
    expect(document.querySelector('[data-session-filter]')).toHaveTextContent(SESSION)
    expect(screen.getByRole('link', { name: /Open chat/ })).toHaveAttribute(
      'href',
      '/chat/main/webchat/owner',
    )
    const items = within(feed()).getAllByRole('listitem')
    expect(within(items[1]!).getByText('read_file').tagName).toBe('CODE')
    expect(within(items[1]!).getByText('failed')).toBeVisible()
    expect(within(items[2]!).getByText('exec_command').tagName).toBe('CODE')
    expect(within(items[2]!).getByText('worked')).toBeVisible()
    expect(within(items[3]!).getByText('Tool call')).toBeVisible()
    // Why a tool is unnamed is said once above the list, not on every row.
    const hint = document.querySelector<HTMLElement>('[data-unnamed-hint]')!
    expect(
      within(hint)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual([
      'Tool calls of a coding agent, or of a session the gateway has no record of, are not named: a coding agent’s harness names its steps in free text.',
      'Some tool calls are not named: the name the model used is not a plain identifier.',
    ])
    expect(within(items[3]!).queryByText(/not named/)).toBeNull()
    expect(within(items[4]!).getByText('Compacted the transcript')).toBeVisible()
    expect(
      within(items[4]!).getByText('12 messages summarized, 90.0K → 20.0K tokens'),
    ).toBeVisible()
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION })
    await waitFor(() =>
      expect(rpc.callsTo('sessions.messages.subscribe')).toEqual([{ key: SESSION }]),
    )
  })

  it('loads older pages with the cursor and says where the record starts', async () => {
    const rpc = timelineRpc((params) =>
      params.before === 'c1'
        ? { events: [CHILD_STARTED], nextCursor: null }
        : { events: [TURN_END], nextCursor: 'c1' },
    )
    renderShell('/timeline', rpc)
    const older = await screen.findByRole('button', { name: 'Load older' })
    await userEvent.click(older)
    await waitFor(() => expect(within(feed()).getAllByRole('listitem')).toHaveLength(2))
    expect(timelineCalls(rpc).at(-1)).toEqual({ limit: 100, before: 'c1' })
    expect(screen.queryByRole('button', { name: 'Load older' })).toBeNull()
    expect(screen.getByText('The start of the record.')).toBeVisible()
  })

  it('says when a page stopped at its read budget and keeps the cursor', async () => {
    const rpc = timelineRpc((params) =>
      params.before === 'c1'
        ? { events: [TOOL] }
        : { events: [], nextCursor: 'c1', truncated: true },
    )
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}&kinds=tool`, rpc)
    expect(await screen.findByText(/Some older rows had nothing to show/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await waitFor(() => expect(within(feed()).getAllByRole('listitem')).toHaveLength(1))
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION, kinds: ['tool'] })
  })

  it('narrows the kinds with pressed toggles kept in the URL', async () => {
    const rpc = timelineRpc((params) => ({
      events: Array.isArray(params.kinds) && !params.kinds.includes('turn') ? [ERROR] : [TURN_END],
    }))
    renderShell('/timeline', rpc)
    await waitFor(() => feed())
    const turns = screen.getByRole('button', { name: 'Turns' })
    expect(turns).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(turns)
    await waitFor(() =>
      expect(timelineCalls(rpc).at(-1)).toEqual({
        limit: 100,
        kinds: ['subagent', 'cron', 'error', 'approval'],
      }),
    )
    expect(screen.getByRole('button', { name: 'Turns' })).toHaveAttribute('aria-pressed', 'false')
    expect(await screen.findByText('Error: ProviderError')).toBeVisible()
  })

  it('shows every kind again when the last one is turned off', async () => {
    const rpc = timelineRpc(() => ({ events: [TOOL] }))
    renderShell(`/timeline?session=${encodeURIComponent(SESSION)}&kinds=tool`, rpc)
    await waitFor(() => feed())
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION, kinds: ['tool'] })
    await userEvent.click(screen.getByRole('button', { name: 'Tools' }))
    await waitFor(() =>
      expect(timelineCalls(rpc).at(-1)).toEqual({ limit: 100, sessionKey: SESSION }),
    )
    for (const name of ['Turns', 'Tools', 'Compactions']) {
      expect(screen.getByRole('button', { name })).toHaveAttribute('aria-pressed', 'true')
    }
    // The filter changes what is read, not the session's subscription.
    expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(1)
    expect(rpc.callsTo('sessions.messages.unsubscribe')).toHaveLength(0)
  })

  it('shows the empty, refused and unsupported states', async () => {
    const empty = timelineRpc(() => ({ events: [] }))
    const view = renderShell('/timeline', empty)
    expect(await screen.findByText('Nothing has happened yet')).toBeVisible()
    view.unmount()

    resetShellState()
    const refused = shellRpc().handle('activity.timeline', () => {
      throw Object.assign(new RpcError('The activity timeline is the gateway owner’s.'), {
        code: 'activity.operator_required',
      })
    })
    const second = renderShell('/timeline', refused)
    expect(
      await screen.findByText(/This connection is an agent’s/, {}, { timeout: 4000 }),
    ).toBeVisible()
    second.unmount()

    resetShellState()
    const old = shellRpc()
    old.methods = ['sessions.list']
    renderShell('/timeline', old)
    expect(await screen.findByText('Not available on this gateway')).toBeVisible()
  })
})

describe('Activity timeline, live', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
    setVisibility('visible')
  })

  /** Let a burst settle: the page reads once per LIVE_SETTLE_MS. */
  async function settle(ms = LIVE_SETTLE_MS + 50): Promise<void> {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  }

  function setVisibility(state: 'visible' | 'hidden'): void {
    Object.defineProperty(document, 'visibilityState', { value: state, configurable: true })
    document.dispatchEvent(new Event('visibilitychange'))
  }

  async function opened(path: string, rpc: FakeRpc): Promise<number> {
    renderShell(path, rpc)
    await waitFor(() => feed())
    return timelineCalls(rpc).length
  }

  it('reads the first page again, once per burst, on activity, approvals and tasks', async () => {
    let events = [TURN_END]
    const rpc = timelineRpc(() => ({ events }))
    const before = await opened('/timeline', rpc)
    events = [APPROVAL, TURN_END]
    act(() => rpc.emit('approval.requested', { id: 'a1' }))
    act(() => rpc.emit('activity.changed', { reasons: ['approval'] }))
    await settle()
    await waitFor(() => expect(shownIds()).toEqual([APPROVAL.id, TURN_END.id]))
    expect(timelineCalls(rpc).length).toBe(before + 1)
    expect(timelineCalls(rpc).at(-1)).toEqual({ limit: 100 })
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 2))
    act(() => rpc.emit('sessions.changed', { key: SESSION, reason: 'turn_complete' }))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 3))
  })

  it('reads again after a reconnect', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const before = await opened('/timeline', rpc)
    act(() => rpc.emit('_hello'))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 1))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before + 1)
  })

  it('re-subscribes and reads again after a reconnect in one session’s view', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const before = await opened(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)
    await waitFor(() => expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(1))
    act(() => rpc.emit('_hello'))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 1))
    expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(2)
  })

  it('reads one session’s timeline again on its own frames only', async () => {
    let events = [TURN_END]
    const rpc = timelineRpc(() => ({ events }))
    const before = await opened(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)
    act(() => rpc.emit('session.event.tool_result', { session_key: OTHER }))
    act(() => rpc.emit('session.event.text_delta', { session_key: SESSION }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before)
    events = [TOOL, TURN_END]
    act(() => rpc.emit('session.event.tool_use_start', { session_key: SESSION }))
    await settle()
    await waitFor(() => expect(shownIds()).toEqual([TOOL.id, TURN_END.id]))
    expect(timelineCalls(rpc).length).toBe(before + 1)
  })

  it('follows a hand-typed session key as the gateway names it', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const before = await opened(
      '/timeline?session=' + encodeURIComponent(' agent:Main:webchat:owner '),
      rpc,
    )
    expect(timelineCalls(rpc)[0]).toEqual({ limit: 100, sessionKey: SESSION })
    act(() => rpc.emit('task.running', { session_key: SESSION }))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 1))
  })

  it('reads again once a change that landed during a read has settled', async () => {
    let release: (() => void) | null = null
    let events = [TURN_END]
    const rpc = timelineRpc(() => ({ events }))
    const before = await opened('/timeline', rpc)
    rpc.handle('activity.timeline', async () => {
      await new Promise<void>((resolve) => {
        release = resolve
      })
      return { events, nextCursor: null, truncated: false, now: NOW }
    })
    act(() => rpc.emit('activity.changed', { reasons: ['child'] }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before + 1) // in flight
    events = [ERROR, TURN_END]
    act(() => rpc.emit('activity.changed', { reasons: ['child'] }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before + 1) // waits for the read in flight
    rpc.handle('activity.timeline', () => ({
      events,
      nextCursor: null,
      truncated: false,
      now: NOW,
    }))
    await act(async () => {
      release?.()
    })
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 2))
    await waitFor(() => expect(shownIds()).toEqual([ERROR.id, TURN_END.id]))
  })

  /**
   * A gateway that pages *rows* (the latest first) by `limit`, with offset
   * cursors `c<n>`: the shape a real page has, so a live re-read meets pages
   * of the same size as the loaded ones.
   */
  function pagingRpc(rows: () => TimelineEvent[]): FakeRpc {
    return timelineRpc((params) => {
      const all = rows()
      const start = typeof params.before === 'string' ? Number(params.before.slice(1)) : 0
      const limit = Number(params.limit)
      const end = start + limit
      return { events: all.slice(start, end), nextCursor: end < all.length ? `c${end}` : null }
    })
  }

  const turns = (n: number, from = 1, top = NOW - 60_000) =>
    Array.from({ length: n }, (_, i) =>
      ev({ id: `turn:t${from + i}:end`, kind: 'turn', ts: top - (from + i) * 1_000 }),
    )

  async function twoPagesLoaded(rpc: FakeRpc): Promise<void> {
    await opened('/timeline', rpc)
    await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
    await waitFor(() => expect(shownIds()).toHaveLength(150))
  }

  it('keeps every loaded page when one event is new, reading one page', async () => {
    let rows = turns(150)
    const rpc = pagingRpc(() => rows)
    await twoPagesLoaded(rpc)
    const before = timelineCalls(rpc).length
    const news = ev({ id: 'turn:new:end', kind: 'turn', ts: NOW - 1_000 })
    rows = [news, ...rows]
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    await waitFor(() => expect(shownIds()).toHaveLength(151))
    expect(shownIds()).toEqual(rows.map((e) => e.id))
    expect(timelineCalls(rpc).slice(before)).toEqual([{ limit: 100 }])
  })

  it('loses no event when the old first page’s last event moved to the top', async () => {
    let rows = turns(150)
    const rpc = pagingRpc(() => rows)
    await twoPagesLoaded(rpc)
    const moved = { ...rows[99]!, ts: NOW - 1_000, state: 'failed' as const }
    rows = [moved, ...rows.slice(0, 99), ...rows.slice(100)]
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    await waitFor(() => expect(shownIds()[0]).toBe(moved.id))
    expect(shownIds()).toEqual(rows.map((e) => e.id))
  })

  it('reads on past more than a page of news, then keeps the loaded pages', async () => {
    let rows = turns(150)
    const rpc = pagingRpc(() => rows)
    await twoPagesLoaded(rpc)
    const before = timelineCalls(rpc).length
    rows = [...turns(120, 1_000, NOW + 2_000_000), ...rows] // all newer than the loaded ones
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    await waitFor(() => expect(shownIds()).toHaveLength(270))
    expect(shownIds()).toEqual(rows.map((e) => e.id))
    expect(timelineCalls(rpc).slice(before)).toEqual([
      { limit: 100 },
      { limit: 100, before: 'c100' },
    ])
  })

  async function loadPages(rpc: FakeRpc, count: number): Promise<void> {
    await opened('/timeline', rpc)
    for (let n = 1; n < count; n++) {
      await userEvent.click(screen.getByRole('button', { name: 'Load older' }))
      await waitFor(() => expect(shownIds()).toHaveLength((n + 1) * 100))
    }
  }

  it('adds no page per change, so a reconnect reads only the pages on screen', async () => {
    let rows = turns(10_000)
    const rpc = pagingRpc(() => rows)
    await loadPages(rpc, 2)
    // 30 changes that bring no news: turns on screen change and move up.
    for (let n = 0; n < 30; n++) {
      const moved = { ...rows[n * 3]!, ts: NOW + n }
      rows = [moved, ...rows.filter((e) => e.id !== moved.id)]
      const calls = timelineCalls(rpc).length
      act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
      await settle()
      await waitFor(() => expect(timelineCalls(rpc).length).toBe(calls + 1))
    }
    await waitFor(() => expect(shownIds()[0]).toBe(rows[0]!.id))
    expect(shownIds()).toEqual(rows.slice(0, 200).map((e) => e.id))
    let before = timelineCalls(rpc).length
    act(() => rpc.emit('_hello'))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 2))
    await settle()
    expect(timelineCalls(rpc).slice(before)).toEqual([
      { limit: 100 },
      { limit: 100, before: 'c100' },
    ])
    expect(shownIds()).toHaveLength(200)
    // 30 new events: the list grows by 30, and only real news adds a page.
    for (let n = 0; n < 30; n++) {
      rows = [ev({ id: `turn:news${n}:end`, kind: 'turn', ts: NOW + 1_000 + n }), ...rows]
      const calls = timelineCalls(rpc).length
      act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
      await settle()
      await waitFor(() => expect(timelineCalls(rpc).length).toBe(calls + 1))
    }
    await waitFor(() => expect(shownIds()).toHaveLength(230))
    before = timelineCalls(rpc).length
    act(() => rpc.emit('_hello'))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 3))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before + 3) // 230 events on screen: three pages
    await waitFor(() => expect(shownIds()).toEqual(rows.slice(0, 300).map((e) => e.id)))
  }, 30_000) // 60 live changes over a list of hundreds of rows

  it('stops reading on for a view that changed while it read', async () => {
    let rows = turns(300)
    let hold: Promise<void> | null = null
    let release: () => void = () => {}
    const paging = pagingRpc(() => rows)
    const page = paging.handlers.get('activity.timeline')!
    paging.handle('activity.timeline', async (params: Record<string, unknown>) => {
      if (hold && params.before === 'c100' && params.kinds === undefined) await hold
      return page(params)
    })
    await loadPages(paging, 3)
    rows = [...turns(500, 1_000, NOW + 2_000_000), ...rows] // more news than three pages hold
    hold = new Promise<void>((resolve) => {
      release = resolve
    })
    act(() => paging.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    await waitFor(() =>
      expect(timelineCalls(paging).at(-1)).toEqual({ limit: 100, before: 'c100' }),
    )
    const held = timelineCalls(paging).length
    await userEvent.click(screen.getByRole('button', { name: 'Turns' })) // the view changes
    await act(async () => {
      release()
    })
    await settle()
    const readOn = timelineCalls(paging)
      .slice(held)
      .filter((p) => p.kinds === undefined)
    expect(readOn).toEqual([])
  }, 30_000) // three pages loaded, 500 news

  it('does not read every page again when the tab is focused after a while', async () => {
    const rpc = pagingRpc(() => turns(150))
    await twoPagesLoaded(rpc)
    const before = timelineCalls(rpc).length
    act(() => {
      setVisibility('hidden')
      focusManager.setFocused(false)
    })
    await settle(6_000) // longer than the shell's stale time
    act(() => {
      setVisibility('visible')
      focusManager.setFocused(true)
    })
    await settle()
    await settle()
    focusManager.setFocused(undefined)
    // The page's own first-page read, and no refetch of both pages.
    expect(timelineCalls(rpc).slice(before)).toEqual([{ limit: 100 }])
  })

  it('lets go of everything when the page closes', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const view = renderShell('/timeline', rpc)
    await waitFor(() => feed())
    expect(rpc.listenerCount('tasks.changed')).toBe(1)
    expect(rpc.listenerCount('approval.resolved')).toBeGreaterThan(0)
    const resolvedListeners = rpc.listenerCount('approval.resolved')
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))
    await userEvent.click(screen.getAllByRole('link', { name: /^Home$/ })[0]!)
    await waitFor(() => expect(rpc.listenerCount('tasks.changed')).toBe(0))
    expect(rpc.listenerCount('approval.resolved')).toBe(resolvedListeners - 1)
    await waitFor(() => expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1))
    const calls = timelineCalls(rpc).length
    act(() => rpc.emit('activity.changed', { reasons: ['child'] }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(calls)
    view.unmount()
  })

  it('listens to nothing across sessions while the tab is hidden', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const before = await opened('/timeline', rpc)
    expect(rpc.listenerCount('tasks.changed')).toBe(1)
    act(() => setVisibility('hidden'))
    await waitFor(() => expect(rpc.listenerCount('tasks.changed')).toBe(0))
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before)
  })

  it('unsubscribes one session’s stream on leaving and while the tab is hidden', async () => {
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    const before = await opened(`/timeline?session=${encodeURIComponent(SESSION)}`, rpc)
    await waitFor(() => expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(1))
    const frameListeners = rpc.listenerCount('*')
    act(() => setVisibility('hidden'))
    await waitFor(() =>
      expect(rpc.callsTo('sessions.messages.unsubscribe')).toEqual([{ key: SESSION }]),
    )
    expect(rpc.listenerCount('*')).toBe(frameListeners - 1)
    act(() => rpc.emit('session.event.tool_result', { session_key: SESSION }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(before)
    // Shown again: subscribed again, and what changed meanwhile is read once.
    act(() => setVisibility('visible'))
    await waitFor(() => expect(rpc.callsTo('sessions.messages.subscribe')).toHaveLength(2))
    await settle()
    await waitFor(() => expect(timelineCalls(rpc).length).toBe(before + 1))
    await userEvent.click(screen.getAllByRole('link', { name: /^Home$/ })[0]!)
    await waitFor(() => expect(rpc.callsTo('sessions.messages.unsubscribe')).toHaveLength(2))
    const calls = timelineCalls(rpc).length
    act(() => rpc.emit('session.event.tool_result', { session_key: SESSION }))
    await settle()
    expect(timelineCalls(rpc).length).toBe(calls)
  })

  it('keeps the events on screen while a kind toggle reads', async () => {
    let release: (() => void) | null = null
    const rpc = timelineRpc(() => ({ events: [TURN_END] }))
    await opened('/timeline', rpc)
    rpc.handle('activity.timeline', async () => {
      await new Promise<void>((resolve) => {
        release = resolve
      })
      return { events: [ERROR], nextCursor: null, truncated: false, now: NOW }
    })
    await userEvent.click(screen.getByRole('button', { name: 'Turns' }))
    await waitFor(() => expect(timelineCalls(rpc).at(-1)?.kinds).toBeDefined())
    expect(screen.queryByText('Loading the timeline…')).toBeNull()
    expect(shownIds()).toEqual([TURN_END.id])
    await act(async () => {
      release?.()
    })
    await waitFor(() => expect(shownIds()).toEqual([ERROR.id]))
  })
})
