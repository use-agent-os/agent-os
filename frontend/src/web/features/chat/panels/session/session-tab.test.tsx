import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { useLocation } from 'react-router'
import { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { RpcError } from '@/lib/ws-rpc'
import type { ChildRowWire } from '@/lib/session-panel/children'
import type { ChangesSummaryWire } from '@/lib/session-panel/changes'
import { SessionTab } from './SessionTab'
import { ListedSubagentAvatar } from './SubagentAvatar'
import { avatarFor, avatarId, avatarsFor } from '@/lib/subagent-avatar'
import { CHANGES_REFRESH_MS, EVENT_SETTLE_MS } from '@/lib/session-panel/use-session-children'
import { SESSIONS_REFRESH_MS } from '@/web/shell/session-data'

// The rows and payloads follow the real examples of sessions.children,
// checkpoints.summary and checkpoints.diff (gateway PR #4078).

const PARENT = 'agent:main:webchat:demo'
const T0 = 1_796_014_000_000

function child(id: string, extra: Partial<ChildRowWire> = {}): ChildRowWire {
  return {
    key: `agent:main:subagent:${id}`,
    agent_id: 'main',
    runtime: 'subagent',
    label: `Child ${id}`,
    status: 'done',
    task_status: 'succeeded',
    created_at: T0,
    started_at: T0 + 10_000,
    ended_at: T0 + 143_000,
    ...extra,
  }
}

const SUMMARY: ChangesSummaryWire = {
  key: PARENT,
  available: true,
  reason: null,
  added: 943,
  removed: 12,
  files_changed: 3,
  binary_files: 1,
  files: [
    { path: 'src/app.py', status: 'modified', added: 2, removed: 1, binary: false, root: '/w' },
    { path: 'logo.png', status: 'modified', added: null, removed: null, binary: true, root: '/w' },
    {
      path: 'new_name.py',
      old_path: 'old_name.py',
      status: 'renamed',
      added: 0,
      removed: 0,
      binary: false,
      root: '/w',
    },
  ],
  files_truncated: false,
  computed_at: T0 + 771_981,
}

const DIFF_TEXT =
  "diff --git a/src/app.py b/src/app.py\nindex b3eb725..80cd71a 100644\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,3 @@\n def main():\n-    return 1\n+    print('hi')\n+    return 0\n"

function methodNotFound(method: string): RpcError {
  return Object.assign(new RpcError(`unknown method ${method}`), { code: 'METHOD_NOT_FOUND' })
}

interface Setup {
  children?: ChildRowWire[] | ((params: Record<string, unknown>) => unknown)
  summary?: ChangesSummaryWire | ((params: Record<string, unknown>) => unknown)
  diff?: (params: Record<string, unknown>) => unknown
  sessions?: Record<string, unknown>[]
  methods?: string[] | null
}

function sessionRpc(setup: Setup = {}): FakeRpc {
  const rpc = new FakeRpc()
  rpc.methods = setup.methods ?? null
  const children = setup.children ?? []
  rpc
    .handle('sessions.list', () => ({ sessions: structuredClone(setup.sessions ?? []) }))
    .handle('sessions.subscribe', null)
    .handle('sessions.unsubscribe', null)
    .handle(
      'sessions.children',
      typeof children === 'function'
        ? children
        : () => ({
            key: PARENT,
            children: structuredClone(children),
            count: children.length,
            total: children.length,
            offset: 0,
            has_more: false,
          }),
    )
    .handle('checkpoints.summary', setup.summary ?? SUMMARY)
    .handle(
      'checkpoints.diff',
      setup.diff ??
        ((p: { path?: string }) => ({
          key: PARENT,
          available: true,
          path: p.path,
          status: 'modified',
          binary: false,
          text: DIFF_TEXT,
          truncated: false,
        })),
    )
  return rpc
}

function ChildPage() {
  return <p>Opened {useLocation().pathname}</p>
}

function renderTab(rpc: FakeRpc, active = true) {
  return renderRoutes(
    [
      { path: '/', element: <SessionTab sessionKey={PARENT} agentId="main" active={active} /> },
      { path: '/chat/*', element: <ChildPage /> },
    ],
    { rpc },
  )
}

function rows() {
  return within(screen.getByRole('list', { name: 'Subagents of this session' })).getAllByRole(
    'link',
  )
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})

describe('Session tab: subagents', () => {
  it('shows three finished subagents with their durations and the Changes row', async () => {
    renderTab(
      sessionRpc({
        children: [
          child('a1', { label: 'Survey the open issues about flaky CI and list the top causes' }),
          child('b2', { label: 'Index migration', ended_at: T0 + 10_000 + 48_000 }),
          child('c3', { label: 'Run the benchmark suite', ended_at: T0 + 10_000 + 3_840_000 }),
        ],
      }),
    )
    const changes = await screen.findByRole('button', {
      name: 'Changes +943 −12, show the changed files',
    })
    expect(within(changes).getByText('+943')).toBeInTheDocument()
    expect(within(changes).getByText('−12')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Environment' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Subagents, 3 subagents' })).toBeInTheDocument()
    await waitFor(() => expect(rows()).toHaveLength(3))
    const [first, second, third] = rows()
    expect(first).toHaveAccessibleName(
      'Survey the open issues about flaky CI and list the top causes, Done, 2m 13s. Open session',
    )
    expect(first).toHaveAttribute('title', expect.stringContaining('list the top causes'))
    expect(first).toHaveAttribute('href', '/chat/main/subagent/a1')
    expect(second).toHaveTextContent('48s')
    expect(third).toHaveTextContent('1h 04m')
  })

  it('names each state, without the duration while queued', async () => {
    renderTab(
      sessionRpc({
        children: [
          child('q', { status: 'queued', started_at: null, ended_at: null }),
          child('r', { status: 'running', ended_at: null, started_at: Date.now() - 5_000 }),
          child('d'),
          child('f', { status: 'failed', task_status: 'timeout' }),
          child('x', { status: 'cancelled', task_status: 'cancelled' }),
        ],
      }),
    )
    await waitFor(() => expect(rows()).toHaveLength(5))
    const [queued, running, done, failed, cancelled] = rows()
    expect(queued).toHaveAccessibleName('Child q, Queued. Open session')
    expect(queued).toHaveTextContent('Queued')
    expect(running).toHaveAccessibleName(/^Child r, Running, [56]s\. Open session$/)
    expect(done).toHaveAccessibleName('Child d, Done, 2m 13s. Open session')
    expect(failed).toHaveAccessibleName('Child f, Failed (timed out), 2m 13s. Open session')
    expect(cancelled).toHaveAccessibleName('Child x, Cancelled, 2m 13s. Open session')
    for (const [row, status] of [
      [queued, 'queued'],
      [running, 'running'],
      [done, 'done'],
      [failed, 'failed'],
      [cancelled, 'cancelled'],
    ] as const) {
      expect(row).toHaveAttribute('data-status', status)
    }
    // Running gets the pulsing badge (which reduced motion slows to a breathe).
    expect(
      running!.querySelector('.ws-subagent-badge.motion-status[data-status="running"]'),
    ).not.toBeNull()
  })

  it('says so when the session has no subagents', async () => {
    renderTab(sessionRpc({ children: [] }))
    expect(await screen.findByRole('heading', { name: 'No subagents yet' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Subagents of this session' })).toBeNull()
  })

  it('pages through many children as the list asks for more', async () => {
    const all = Array.from({ length: 150 }, (_, i) => child(String(i).padStart(3, '0')))
    const rpc = sessionRpc({
      children: (p) => {
        const offset = Number(p.offset ?? 0)
        const limit = Number(p.limit ?? 100)
        const page = all.slice(offset, offset + limit)
        return {
          key: PARENT,
          children: page,
          count: page.length,
          total: all.length,
          offset,
          has_more: offset + page.length < all.length,
        }
      },
    })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(100))
    expect(screen.getByRole('heading', { name: 'Subagents, 150 subagents' })).toBeInTheDocument()
    expect(rpc.callsTo('sessions.children')).toEqual([{ key: PARENT, limit: 100, offset: 0 }])
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() => expect(rows()).toHaveLength(150))
    expect(rpc.callsTo('sessions.children').at(-1)).toEqual({
      key: PARENT,
      limit: 100,
      offset: 100,
    })
    expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull()
    // The list scrolls inside its group.
    expect(screen.getByRole('list', { name: 'Subagents of this session' })).toHaveClass(
      'scroll-contained',
    )
  })

  it('opens the child session on click and on Enter, and moves with the arrow keys', async () => {
    const user = userEvent.setup()
    const view = renderTab(sessionRpc({ children: [child('a1'), child('b2')] }))
    await waitFor(() => expect(rows()).toHaveLength(2))
    rows()[0]!.focus()
    await user.keyboard('{ArrowDown}')
    expect(rows()[1]).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(await screen.findByText('Opened /chat/main/subagent/b2')).toBeInTheDocument()
    await act(() => view.router.navigate('/'))
    await waitFor(() => expect(rows()).toHaveLength(2))
    await user.click(rows()[0]!)
    expect(await screen.findByText('Opened /chat/main/subagent/a1')).toBeInTheDocument()
  })

  it('falls back to the session list on a gateway without sessions.children', async () => {
    const sessions = [
      { key: PARENT, display_name: 'Parent' },
      {
        key: 'agent:main:subagent:old1',
        parent_session_key: PARENT,
        origin: { task: 'Summarise the logs' },
        last_task: { status: 'succeeded', started_at: T0, finished_at: T0 + 48_000 },
      },
    ]
    // Advertised list without it: never called.
    const rpc = sessionRpc({ sessions, methods: ['sessions.list'] })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(rows()[0]).toHaveAccessibleName('Summarise the logs, Done, 48s. Open session')
    expect(rpc.callsTo('sessions.children')).toEqual([])
    expect(screen.getByText(/this gateway can’t list children/)).toBeInTheDocument()
    // No checkpoints.summary either: the Environment group is not there at all.
    expect(screen.queryByRole('heading', { name: 'Environment' })).toBeNull()
    expect(screen.queryByRole('button', { name: /^Changes/ })).toBeNull()
    expect(rpc.callsTo('checkpoints.summary')).toEqual([])
  })

  it('falls back when the gateway answers METHOD_NOT_FOUND and hides the changes', async () => {
    const sessions = [
      { key: 'agent:main:subagent:old1', parent_session_key: PARENT, display_name: 'Old child' },
    ]
    const rpc = sessionRpc({
      sessions,
      children: () => {
        throw methodNotFound('sessions.children')
      },
      summary: () => {
        throw methodNotFound('checkpoints.summary')
      },
    })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(rows()[0]).toHaveAccessibleName(/^Old child, Done/)
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Environment' })).toBeNull())
    // Asked once each: an old gateway is not retried.
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
    expect(rpc.callsTo('checkpoints.summary')).toHaveLength(1)
  })

  it('shows a failed load with Retry', async () => {
    let fail = true
    const rpc = sessionRpc({
      children: () => {
        if (fail) throw Object.assign(new RpcError('boom'), { code: 'INTERNAL' })
        return { key: PARENT, children: [child('a1')], total: 1, offset: 0, has_more: false }
      },
    })
    renderTab(rpc)
    expect(
      await screen.findByText('Couldn’t load the subagents', undefined, { timeout: 4000 }),
    ).toBeInTheDocument()
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(rows()).toHaveLength(1))
  })
})

describe('Session tab: live updates', () => {
  it('refreshes on a child event, on a spawn, and lets the clock stop when a child ends', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const start = Date.now()
    let list = [child('r', { status: 'running', started_at: start - 5_000, ended_at: null })]
    const rpc = sessionRpc({
      children: () => ({
        key: PARENT,
        children: structuredClone(list),
        total: list.length,
        offset: 0,
        has_more: false,
      }),
    })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))
    const running = () => rows()[0]!.querySelector('.ws-subagent-time')!.textContent
    const before = running()
    await act(() => vi.advanceTimersByTimeAsync(3_000))
    expect(running()).not.toBe(before)

    // The child ends: its event names the parent.
    list = [child('r', { status: 'done', started_at: start - 5_000, ended_at: start + 1_000 })]
    act(() =>
      rpc.emit('sessions.changed', {
        key: 'agent:main:subagent:r',
        reason: 'task_terminal',
        parent_session_key: PARENT,
      }),
    )
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    await waitFor(() => expect(rows()[0]).toHaveAttribute('data-status', 'done'))
    expect(running()).toBe('6s')
    await act(() => vi.advanceTimersByTimeAsync(4_000))
    expect(running()).toBe('6s')

    // Another session's child: no refetch.
    const asked = rpc.callsTo('sessions.children').length
    act(() =>
      rpc.emit('sessions.changed', {
        key: 'agent:main:subagent:zz',
        parent_session_key: 'agent:main:webchat:other',
      }),
    )
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked)

    // This session's turn spawns a child: the spawn's result is the signal.
    list = [...list, child('q', { status: 'queued', started_at: null, ended_at: null })]
    act(() =>
      rpc.emit('session.event.tool_result', {
        session_key: PARENT,
        tool_name: 'sessions_spawn',
        result: '{"status":"queued"}',
      }),
    )
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    await waitFor(() => expect(rows()).toHaveLength(2))
  })

  it('subscribes to session changes once per connection and lets go when hidden', async () => {
    const rpc = sessionRpc({ children: [child('a1')] })
    const view = renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))
    // A reconnect asks again.
    act(() => rpc.emit('_hello', {}))
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(2))
    view.unmount()
    await waitFor(() => expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1))
  })
})

describe('Session tab: changes', () => {
  async function openChanges(rpc: FakeRpc) {
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    return user
  }

  it('lists the files and shows the selected file’s highlighted diff', async () => {
    const rpc = sessionRpc()
    const user = await openChanges(rpc)
    const back = await screen.findByRole('button', { name: 'Session' })
    await waitFor(() => expect(back).toHaveFocus())
    expect(screen.getByText('3 files · +943 −12')).toBeInTheDocument()
    const files = within(screen.getByRole('list', { name: 'Changed files' })).getAllByRole('button')
    expect(files.map((f) => f.getAttribute('aria-label'))).toEqual([
      'src/app.py, Modified. 2 added, 1 removed',
      'logo.png, Modified. Binary',
      'new_name.py, Renamed. 0 added, 0 removed',
    ])
    expect(files[0]).toHaveAttribute('aria-current', 'true')
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await waitFor(() => expect(diff.querySelector('.hljs-addition')).not.toBeNull())
    expect(diff.querySelector('.hljs-deletion')).toHaveTextContent('-    return 1', {
      normalizeWhitespace: false,
    })
    expect(rpc.callsTo('checkpoints.diff')).toEqual([
      { key: PARENT, path: 'src/app.py', root: '/w' },
    ])

    // A binary file: no diff is asked for.
    await user.click(files[1]!)
    expect(await screen.findByRole('heading', { name: 'Binary file' })).toBeInTheDocument()
    expect(rpc.callsTo('checkpoints.diff')).toHaveLength(1)
    expect(files[2]).toHaveAttribute('title', expect.stringContaining('Renamed from old_name.py'))

    // Back to the overview, focus on the row that opened it.
    await user.click(screen.getByRole('button', { name: 'Session' }))
    await waitFor(() => expect(screen.getByRole('button', { name: /^Changes / })).toHaveFocus())
  })

  it('says when a diff was cut at the gateway’s cap', async () => {
    const rpc = sessionRpc({
      diff: (p) => ({
        available: true,
        path: p.path,
        binary: false,
        text: DIFF_TEXT,
        truncated: true,
      }),
    })
    await openChanges(rpc)
    expect(await screen.findByRole('note')).toHaveTextContent(
      'The diff is too long to show in full',
    )
    expect(screen.getByRole('region', { name: 'Diff of src/app.py' })).toBeInTheDocument()
  })

  it.each([
    ['no_checkpoints', 'None yet', 'No file changes yet'],
    ['disabled', 'Off', 'Checkpoints are turned off'],
    ['git_missing', 'Unavailable', 'Git isn’t installed'],
    ['error', 'Unavailable', 'Couldn’t compute the changes'],
  ])('explains a summary that is unavailable (%s)', async (reason, state, title) => {
    const rpc = sessionRpc({
      summary: {
        key: PARENT,
        available: false,
        reason,
        added: 0,
        removed: 0,
        files_changed: 0,
        files: [],
      },
    })
    renderTab(rpc)
    const row = await screen.findByRole('button', { name: `Changes ${state}, show details` })
    expect(within(row).queryByText('+0')).toBeNull()
    fireEvent.click(row)
    expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument()
    expect(rpc.callsTo('checkpoints.diff')).toEqual([])
  })

  it('hides the removed count when nothing was removed', async () => {
    renderTab(sessionRpc({ summary: { ...SUMMARY, added: 5, removed: 0 } }))
    const row = await screen.findByRole('button', { name: /^Changes \+5, show the changed files$/ })
    expect(within(row).getByText('+5')).toBeInTheDocument()
    expect(within(row).queryByText(/−/)).toBeNull()
  })

  it('refreshes past the gateway cache on Refresh', async () => {
    const rpc = sessionRpc()
    const user = await openChanges(rpc)
    await user.click(await screen.findByRole('button', { name: 'Refresh' }))
    await waitFor(() =>
      expect(rpc.callsTo('checkpoints.summary').at(-1)).toEqual({ key: PARENT, refresh: true }),
    )
  })
})

function rpcError(code: string, details?: Record<string, unknown>): RpcError {
  return Object.assign(new RpcError(`${code} refused`), { code, details })
}

function pagedChildren(total: number) {
  const all = Array.from({ length: total }, (_, i) => child(String(i).padStart(3, '0')))
  return (p: Record<string, unknown>) => {
    const offset = Number(p.offset ?? 0)
    const page = all.slice(offset, offset + Number(p.limit ?? 100))
    return {
      key: PARENT,
      children: page,
      count: page.length,
      total,
      offset,
      has_more: offset + page.length < total,
    }
  }
}

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: state })
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

describe('Session tab: another session', () => {
  it('starts the new session on the overview, with nothing picked', async () => {
    const OTHER = 'agent:main:webchat:other'
    const rpc = sessionRpc()
    function Switch() {
      const [key, setKey] = useState(PARENT)
      return (
        <>
          <button onClick={() => setKey(OTHER)}>switch</button>
          <SessionTab sessionKey={key} agentId="main" active />
        </>
      )
    }
    renderRoutes([{ path: '/', element: <Switch /> }], { rpc })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    await user.click(await screen.findByRole('button', { name: /^logo\.png/ }))
    expect(await screen.findByRole('heading', { name: 'Binary file' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'switch' }))
    expect(await screen.findByRole('heading', { name: 'Environment' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Session' })).toBeNull()
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    // The first file is selected again, not logo.png.
    const files = within(await screen.findByRole('list', { name: 'Changed files' })).getAllByRole(
      'button',
    )
    expect(files[0]).toHaveAttribute('aria-current', 'true')
    expect(rpc.callsTo('sessions.children').at(-1)).toMatchObject({ key: OTHER })
  })
})

describe('Session tab: refused and missing', () => {
  it('shows a refusal as an error with Retry, not as a missing method', async () => {
    const rpc = sessionRpc({
      children: () => {
        throw rpcError('FORBIDDEN', { code: 'session.read_forbidden', reason: 'agent_scope' })
      },
      summary: () => {
        throw rpcError('FORBIDDEN', { code: 'session.read_forbidden', reason: 'agent_scope' })
      },
    })
    renderTab(rpc)
    expect(await screen.findByText('Couldn’t load the subagents')).toBeInTheDocument()
    expect(screen.getByText('Couldn’t load the workspace changes')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /retry/i })).toHaveLength(2)
    // Not folded into the session-list fallback.
    expect(screen.queryByText(/Listed from recent sessions/)).toBeNull()
    // A refusal is asked once, not retried.
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
  })
})

describe('Session tab: the clock and the poll', () => {
  it('shows a child that started after the tab opened from its start, and stops while hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = sessionRpc({ children: [child('d')] })
    let list = [child('d')]
    rpc.handle('sessions.children', () => ({
      key: PARENT,
      children: structuredClone(list),
      total: list.length,
      offset: 0,
      has_more: false,
    }))
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    // No child runs: no clock. A minute passes, then one starts just now.
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    list = [...list, child('r', { status: 'running', started_at: Date.now(), ended_at: null })]
    act(() => rpc.emit('session.event.subagent_completion', { session_key: PARENT }))
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 10))
    await waitFor(() => expect(rows()).toHaveLength(2))
    // Not "1m 0s" from a stale clock.
    expect(rows()[1]!.querySelector('.ws-subagent-time')).toHaveTextContent(/^[01]s$/)

    setVisibility('hidden')
    const shown = rows()[1]!.querySelector('.ws-subagent-time')!.textContent
    const children = rpc.callsTo('sessions.children').length
    const summaries = rpc.callsTo('checkpoints.summary').length
    const lists = rpc.callsTo('sessions.list').length
    await act(() => vi.advanceTimersByTimeAsync(60_000))
    expect(rows()[1]!.querySelector('.ws-subagent-time')!.textContent).toBe(shown)
    expect(rpc.callsTo('sessions.children')).toHaveLength(children)
    expect(rpc.callsTo('checkpoints.summary')).toHaveLength(summaries)
    expect(rpc.callsTo('sessions.list')).toHaveLength(lists)

    setVisibility('visible')
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 1_000))
    expect(rows()[1]!.querySelector('.ws-subagent-time')!.textContent).not.toBe(shown)
  })

  it('polls the first page only, and reads the others on demand', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const rpc = sessionRpc({ children: pagedChildren(250) })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(100))
    await userEvent
      .setup({ advanceTimers: vi.advanceTimersByTime })
      .click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() => expect(rows()).toHaveLength(200))
    const before = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS * 2 + 100))
    const polled = rpc.callsTo('sessions.children').slice(before)
    expect(polled.length).toBeGreaterThanOrEqual(2)
    expect(polled.every((p) => p.offset === 0)).toBe(true)
    // Still 200 rows: the later pages were kept.
    expect(rows()).toHaveLength(200)
  })
})

describe('Session tab: Show more', () => {
  it('loads one page by itself on scrolling into view, then waits for a press', async () => {
    const instances: { cb: (entries: { isIntersecting: boolean }[]) => void }[] = []
    class FakeObserver {
      constructor(public cb: (entries: { isIntersecting: boolean }[]) => void) {
        instances.push(this)
      }
      observe() {}
      disconnect() {}
      unobserve() {}
    }
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    try {
      const rpc = sessionRpc({ children: pagedChildren(350) })
      renderTab(rpc)
      await waitFor(() => expect(rows()).toHaveLength(100))
      const seen = () => instances.at(-1)!.cb([{ isIntersecting: true }])
      act(seen)
      await waitFor(() => expect(rows()).toHaveLength(200))
      // The button is in view again after the second page: still no third.
      act(seen)
      await new Promise((r) => setTimeout(r, 50))
      expect(rows()).toHaveLength(200)
      expect(rpc.callsTo('sessions.children').filter((p) => p.offset === 200)).toHaveLength(0)
      await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
      await waitFor(() => expect(rows()).toHaveLength(300))
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('keeps the one-page cap after leaving and re-entering the changes view', async () => {
    const instances: { cb: (entries: { isIntersecting: boolean }[]) => void }[] = []
    class FakeObserver {
      constructor(public cb: (entries: { isIntersecting: boolean }[]) => void) {
        instances.push(this)
      }
      observe() {}
      disconnect() {}
      unobserve() {}
    }
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    try {
      const rpc = sessionRpc({ children: pagedChildren(350) })
      renderTab(rpc)
      await waitFor(() => expect(rows()).toHaveLength(100))
      act(() => instances.at(-1)!.cb([{ isIntersecting: true }]))
      await waitFor(() => expect(rows()).toHaveLength(200))
      const user = userEvent.setup()
      await user.click(await screen.findByRole('button', { name: /^Changes / }))
      await user.click(await screen.findByRole('button', { name: 'Session' }))
      await waitFor(() => expect(rows()).toHaveLength(200))
      act(() => instances.at(-1)!.cb([{ isIntersecting: true }]))
      await new Promise((r) => setTimeout(r, 50))
      expect(rows()).toHaveLength(200)
      expect(rpc.callsTo('sessions.children').filter((p) => p.offset === 200)).toHaveLength(0)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('Session tab: gateway fields', () => {
  it('names the agent and prefers the gateway’s duration for a finished child', async () => {
    renderTab(
      sessionRpc({
        children: [
          child('a', {
            agent_id: 'researcher',
            agent_name: 'Researcher',
            ended_at: T0 + 999_000,
            duration_ms: 61_000,
          }),
        ],
      }),
    )
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(rows()[0]).toHaveAccessibleName('Child a (Researcher), Done, 1m 01s. Open session')
    expect(rows()[0]).toHaveAttribute('title', expect.stringContaining('Researcher'))
  })

  it('shows the display path of a multi-root session, never the host root', async () => {
    const files = [
      {
        path: 'src/a.py',
        status: 'modified',
        added: 1,
        removed: 0,
        binary: false,
        root: '/srv/ws/api',
        root_label: 'api',
        display_path: 'api/src/a.py',
      },
      {
        path: 'src/a.py',
        status: 'added',
        added: 3,
        removed: 0,
        binary: false,
        root: '/srv/ws/web',
        root_label: 'web',
        display_path: 'web/src/a.py',
      },
    ]
    const rpc = sessionRpc({ summary: { ...SUMMARY, files, files_changed: 2 } })
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const list = await screen.findByRole('list', { name: 'Changed files' })
    const buttons = within(list).getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('aria-label'))).toEqual([
      'api/src/a.py, Modified. 1 added, 0 removed',
      'web/src/a.py, Added. 3 added, 0 removed',
    ])
    await user.click(buttons[1]!)
    expect(await screen.findByRole('region', { name: 'Diff of web/src/a.py' })).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('/srv/ws')
    // The request keeps the bare path and the root.
    expect(rpc.callsTo('checkpoints.diff').at(-1)).toEqual({
      key: PARENT,
      path: 'src/a.py',
      root: '/srv/ws/web',
    })
  })

  it('says the changes may be incomplete when the gateway could not read every workspace', async () => {
    const user = userEvent.setup()
    renderTab(sessionRpc({ summary: { ...SUMMARY, partial: true } }))
    const row = await screen.findByRole('button', {
      name: /^Changes \+943 −12, may be incomplete, show the changed files$/,
    })
    expect(within(row).getByText('may be incomplete')).toBeInTheDocument()
    await user.click(row)
    expect(await screen.findByText(/3 files · \+943 −12 · may be incomplete/)).toBeInTheDocument()
  })

  it('says how much of a cut diff is shown when the gateway gives the total', async () => {
    const rpc = sessionRpc({
      diff: (p) => ({
        available: true,
        path: p.path,
        binary: false,
        text: DIFF_TEXT,
        truncated: true,
        total_bytes: 3 * 1024 * 1024,
      }),
    })
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    expect(await screen.findByRole('note')).toHaveTextContent(
      `The diff is too long to show in full: showing the first ${new TextEncoder().encode(DIFF_TEXT).length} B of 3 MiB.`,
    )
  })

  it('names the count in the singular for one file', async () => {
    const user = userEvent.setup()
    renderTab(
      sessionRpc({ summary: { ...SUMMARY, files_changed: 1, files: SUMMARY.files!.slice(0, 1) } }),
    )
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    expect(await screen.findByText('1 file · +943 −12')).toBeInTheDocument()
  })

  it('strips bidi controls from a path it shows and keeps the raw one for the request', async () => {
    const tricky = 'invoice‮fdp.exe'
    const rpc = sessionRpc({
      summary: {
        ...SUMMARY,
        files_changed: 1,
        files: [{ path: tricky, status: 'added', added: 1, removed: 0, binary: false, root: '/w' }],
      },
    })
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const file = await screen.findByRole('button', { name: /^invoicefdp\.exe, Added/ })
    expect(file.getAttribute('aria-label')).not.toMatch(/[‪-‮⁦-⁩]/)
    expect(file.getAttribute('title')).not.toMatch(/[‪-‮⁦-⁩]/)
    await screen.findByRole('region', { name: 'Diff of invoicefdp.exe' })
    expect(rpc.callsTo('checkpoints.diff')).toEqual([{ key: PARENT, path: tricky, root: '/w' }])
  })

  it('says a file is gone when the gateway answers checkpoints.unknown_path', async () => {
    const rpc = sessionRpc({
      diff: () => {
        throw rpcError('NOT_FOUND', { code: 'checkpoints.unknown_path' })
      },
    })
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    expect(await screen.findByText('Couldn’t load the diff')).toBeInTheDocument()
    expect(screen.getByText(/no longer among the changes/)).toBeInTheDocument()
  })
})

describe('Session tab: an open diff while the summary refreshes', () => {
  it('keeps the diff and its scroll when the summary is recomputed with the same counts', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let computed = T0
    const rpc = sessionRpc({
      summary: () => ({ ...structuredClone(SUMMARY), computed_at: (computed += 10_000) }),
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await waitFor(() => expect(diff.querySelector('.hljs-addition')).not.toBeNull())
    diff.scrollTop = 40

    const summaries = rpc.callsTo('checkpoints.summary').length
    await act(() => vi.advanceTimersByTimeAsync(CHANGES_REFRESH_MS * 2 + 100))
    expect(rpc.callsTo('checkpoints.summary').length).toBeGreaterThan(summaries)
    // Same element, no skeleton, no second diff request.
    expect(screen.getByRole('region', { name: 'Diff of src/app.py' })).toBe(diff)
    expect(diff.scrollTop).toBe(40)
    expect(document.querySelector('[aria-busy="true"]')).toBeNull()
    expect(rpc.callsTo('checkpoints.diff')).toHaveLength(1)
  })

  it('keeps the old diff on screen while a changed file’s is read again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let added = 2
    let release: () => void = () => {}
    let gate: Promise<void> | null = null
    const rpc = sessionRpc({
      summary: () => {
        const s = structuredClone(SUMMARY)
        s.files![0]!.added = added
        return s
      },
      diff: async (p) => {
        if (gate) await gate
        return {
          available: true,
          path: p.path,
          binary: false,
          text: DIFF_TEXT,
          truncated: false,
        }
      },
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await waitFor(() => expect(diff.querySelector('.hljs-addition')).not.toBeNull())

    added = 5
    gate = new Promise<void>((resolve) => (release = resolve))
    await act(() => vi.advanceTimersByTimeAsync(CHANGES_REFRESH_MS + 100))
    await waitFor(() => expect(rpc.callsTo('checkpoints.diff')).toHaveLength(2))
    expect(screen.getByRole('region', { name: 'Diff of src/app.py' })).toBe(diff)
    expect(document.querySelector('[aria-busy="true"]')).toBeNull()
    release()
  })
})

describe('Session tab: the changes go away under the open view', () => {
  it('returns to the overview and puts focus on it when checkpoints.summary goes missing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let missing = false
    const rpc = sessionRpc({
      summary: () => {
        if (missing) throw methodNotFound('checkpoints.summary')
        return structuredClone(SUMMARY)
      },
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    expect(await screen.findByRole('button', { name: 'Session' })).toBeInTheDocument()
    missing = true
    await act(() => vi.advanceTimersByTimeAsync(CHANGES_REFRESH_MS + 100))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Session' })).toBeNull())
    expect(screen.queryByRole('heading', { name: 'Environment' })).toBeNull()
    expect(screen.getByRole('heading', { name: /^Subagents/ }).closest('.ws-session')).toHaveFocus()
  })
})

describe('Session tab: Refresh re-reads the open diff', () => {
  it('shows the new text when the counts are unchanged, with no skeleton', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let text = DIFF_TEXT
    const rpc = sessionRpc({
      diff: (p) => ({ available: true, path: p.path, binary: false, text, truncated: false }),
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await waitFor(() => expect(diff.textContent).toContain("print('hi')"))
    text = DIFF_TEXT.replace("print('hi')", 'print("size=30")')
    await user.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => expect(diff.textContent).toContain('size=30'))
    expect(screen.getByRole('region', { name: 'Diff of src/app.py' })).toBe(diff)
    expect(document.querySelector('[aria-busy="true"]')).toBeNull()
    expect(rpc.callsTo('checkpoints.diff')).toHaveLength(2)
  })
})

describe('Session tab: a refused method is not polled', () => {
  it('stops asking after FORBIDDEN until Retry', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let refuse = true
    const forbid = () => {
      if (refuse) throw rpcError('FORBIDDEN', { code: 'session.read_forbidden' })
      return { key: PARENT, children: [], total: 0, offset: 0, has_more: false }
    }
    const rpc = sessionRpc({
      children: forbid,
      summary: () => {
        if (refuse) throw rpcError('FORBIDDEN', { code: 'session.read_forbidden' })
        return structuredClone(SUMMARY)
      },
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    expect(await screen.findByText('Couldn’t load the subagents')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(CHANGES_REFRESH_MS * 3))
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
    expect(rpc.callsTo('checkpoints.summary')).toHaveLength(1)
    refuse = false
    const retries = screen.getAllByRole('button', { name: /retry/i })
    for (const retry of retries) await user.click(retry)
    await waitFor(() => expect(screen.queryByText('Couldn’t load the subagents')).toBeNull())
    const before = rpc.callsTo('checkpoints.summary').length
    await act(() => vi.advanceTimersByTimeAsync(CHANGES_REFRESH_MS + 100))
    expect(rpc.callsTo('checkpoints.summary').length).toBeGreaterThan(before)
  })

  it('stops the children poll when a poll is refused', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let refuse = false
    const rpc = sessionRpc({
      children: () => {
        if (refuse) throw rpcError('FORBIDDEN', { code: 'session.read_forbidden' })
        return { key: PARENT, children: [child('a')], total: 1, offset: 0, has_more: false }
      },
    })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    refuse = true
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 100))
    const asked = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS * 3))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked)
  })
})

describe('Session tab: bidi controls in a diff', () => {
  it('are not shown', async () => {
    const text = DIFF_TEXT.replace("print('hi')", 'name = "invoice\u202Efdp.exe"')
    renderTab(
      sessionRpc({
        diff: (p) => ({ available: true, path: p.path, binary: false, text, truncated: false }),
      }),
    )
    await userEvent.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await waitFor(() => expect(diff.textContent).toContain('invoicefdp.exe'))
    expect(diff.textContent).not.toContain('\u202E')
    expect(diff.querySelector('.hljs-addition')).not.toBeNull()
  })
})

/** Each row's avatar, by the child's href. */
function avatarsShown(): Map<string, string> {
  return new Map(
    rows().map((row) => [
      row.getAttribute('href')!,
      row.querySelector('[data-slot="subagent-avatar"]')!.getAttribute('data-avatar')!,
    ]),
  )
}

describe('Session tab: avatars', () => {
  const STATES = [
    child('q', { status: 'queued', started_at: null, ended_at: null }),
    child('r', { status: 'running', ended_at: null }),
    child('d'),
    child('f', { status: 'failed', task_status: 'timeout' }),
    child('x', { status: 'cancelled', task_status: 'cancelled' }),
  ]

  it('gives each row its own decorative avatar, in every state, under the same badge', async () => {
    renderTab(sessionRpc({ children: STATES }))
    await waitFor(() => expect(rows()).toHaveLength(5))
    // All spawned in the same millisecond: the key breaks the tie, as the gateway's order does.
    const expected = avatarsFor(STATES.map((row) => ({ seed: row.key, order: row.created_at })))
    for (const [i, row] of rows().entries()) {
      const tile = row.querySelector('.ws-subagent-avatar')!
      expect(tile).toHaveAttribute('aria-hidden', 'true')
      const avatar = tile.querySelector('svg[data-slot="subagent-avatar"]')!
      expect(avatar).toHaveAttribute('aria-hidden', 'true')
      expect(avatar).toHaveAttribute('width', '24')
      expect(avatar).toHaveAttribute('data-avatar', avatarId(expected.get(STATES[i]!.key)!))
      // The character sits clear of the badge on the lower right corner.
      expect(avatar.querySelector('g')).toHaveAttribute('transform', 'translate(-1.4 -0.8)')
      // Inline shapes only: nothing to fetch, nothing animated.
      expect(avatar.querySelector('image, use, animate, animateTransform')).toBeNull()
      expect(tile.querySelector('.ws-subagent-badge')).toHaveAttribute(
        'data-status',
        STATES[i]!.status,
      )
      // No agent tile under it any more, and no name from the picture.
      expect(tile.querySelector('[data-slot="agent-avatar"]')).toBeNull()
      expect(avatar.querySelector('title')).toBeNull()
    }
    expect(new Set(avatarsShown().values()).size).toBe(5)
    expect(rows()[2]).toHaveAccessibleName('Child d, Done, 2m 13s. Open session')
  })

  it('keeps a child’s avatar when it finishes and when another is spawned', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let list = [
      child('a', { status: 'running', ended_at: null }),
      child('b', { status: 'running', ended_at: null, created_at: T0 + 1 }),
    ]
    const rpc = sessionRpc({
      children: () => ({
        key: PARENT,
        children: structuredClone(list),
        total: list.length,
        offset: 0,
        has_more: false,
      }),
    })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(2))
    const before = avatarsShown()
    list = [
      child('a'),
      child('b', { status: 'failed', created_at: T0 + 1 }),
      child('c', { status: 'running', ended_at: null, created_at: T0 + 2 }),
    ]
    act(() => rpc.emit('sessions.changed', { key: list[2]!.key, parent_session_key: PARENT }))
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 50))
    await waitFor(() => expect(rows()).toHaveLength(3))
    const after = avatarsShown()
    for (const [href, avatar] of before) expect(after.get(href)).toBe(avatar)
  })

  it('keeps the first page’s avatars when the next page loads, with no look-alike neighbours', async () => {
    renderTab(sessionRpc({ children: pagedChildren(130) }))
    await waitFor(() => expect(rows()).toHaveLength(100))
    const first = avatarsShown()
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() => expect(rows()).toHaveLength(130))
    const all = avatarsShown()
    for (const [href, avatar] of first) expect(all.get(href)).toBe(avatar)
    // Colour and head: the first twenty rows are all different.
    const looks = [...all.values()].slice(0, 20).map((id) => id.split('-').slice(0, 2).join('-'))
    expect(new Set(looks).size).toBe(20)
  })

  it('draws the same avatars from the session list on a gateway without sessions.children', async () => {
    const keys = ['aa', 'bb', 'cc'].map((id) => `agent:main:subagent:${id}`)
    renderTab(
      sessionRpc({
        methods: ['sessions.list'],
        sessions: [
          { key: PARENT },
          // Newest first, as sessions.list answers: the avatars follow spawn order.
          ...keys
            .map((key, i) => ({
              key,
              parent_session_key: PARENT,
              origin: { task: `Task ${i}` },
              created_at: T0 + i,
            }))
            .reverse(),
        ],
      }),
    )
    await waitFor(() => expect(rows()).toHaveLength(3))
    const expected = avatarsFor(keys.map((seed, order) => ({ seed, order })))
    expect([...avatarsShown().values()]).toEqual(keys.map((key) => avatarId(expected.get(key)!)))
    expect(avatarId(expected.get(keys[0]!)!)).toBe(avatarId(avatarFor(keys[0]!)))
  })

  it('shows a child the same avatar outside the list once the tab has listed its siblings', async () => {
    const list = Array.from({ length: 12 }, (_, i) => child(`s${i}`, { created_at: T0 + i }))
    const expected = avatarsFor(list.map((row, order) => ({ seed: row.key, order })))
    // One whose hue the list stepped: by its key alone it would be drawn differently.
    const stepped = list.find(
      (row) => avatarId(expected.get(row.key)!) !== avatarId(avatarFor(row.key)),
    )!
    const rpc = sessionRpc({ children: list })
    renderRoutes(
      [
        {
          path: '/',
          element: (
            <>
              <span data-testid="card">
                <ListedSubagentAvatar parent={PARENT} seed={stepped.key} size={30} />
              </span>
              <SessionTab sessionKey={PARENT} agentId="main" active />
            </>
          ),
        },
      ],
      { rpc },
    )
    const card = () => screen.getByTestId('card').querySelector('[data-slot="subagent-avatar"]')!
    // Before the list is known: what the key draws. Reading it asked for nothing.
    expect(card()).toHaveAttribute('data-avatar', avatarId(avatarFor(stepped.key)))
    await waitFor(() => expect(rows()).toHaveLength(12))
    await waitFor(() =>
      expect(card()).toHaveAttribute('data-avatar', avatarId(expected.get(stepped.key)!)),
    )
    expect(card()).toHaveAttribute('width', '30')
    // No badge on it, so the character stays centred.
    expect(card().querySelector('g')).not.toHaveAttribute('transform')
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
  })
})
