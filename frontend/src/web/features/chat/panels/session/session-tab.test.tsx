import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useLocation } from 'react-router'
import { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { RpcError } from '@/lib/ws-rpc'
import type { ChildRowWire } from './children'
import type { ChangesSummaryWire } from './changes'
import { SessionTab } from './SessionTab'
import { EVENT_SETTLE_MS } from './use-session-children'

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
      name: 'Changes: 943 lines added, 12 removed. Show the changed files.',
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
    // Running gets the live dot (which reduced motion slows to a breathe).
    expect(running!.querySelector('.status-dot[data-live].motion-status')).not.toBeNull()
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
    expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1)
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
    expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1)
    // A reconnect asks again.
    act(() => rpc.emit('_hello', {}))
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(2))
    view.unmount()
    expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1)
  })
})

describe('Session tab: changes', () => {
  async function openChanges(rpc: FakeRpc) {
    const user = userEvent.setup()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes: / }))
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
    await waitFor(() => expect(screen.getByRole('button', { name: /^Changes: / })).toHaveFocus())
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
    const row = await screen.findByRole('button', { name: `Changes: ${state}. Show details.` })
    expect(within(row).queryByText('+0')).toBeNull()
    fireEvent.click(row)
    expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument()
    expect(rpc.callsTo('checkpoints.diff')).toEqual([])
  })

  it('hides the removed count when nothing was removed', async () => {
    renderTab(sessionRpc({ summary: { ...SUMMARY, added: 5, removed: 0 } }))
    const row = await screen.findByRole('button', { name: /^Changes: 5 lines added, 0 removed/ })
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
