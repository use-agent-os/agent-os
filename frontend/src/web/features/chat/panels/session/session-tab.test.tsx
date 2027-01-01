import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { useLocation } from 'react-router'
import { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import { letThingsMove, withMotion } from '@/test/web-motion'
import { RpcError } from '@/lib/ws-rpc'
import type { ChildRowWire } from '@/lib/session-panel/children'
import type { ChangesSummaryWire } from '@/lib/session-panel/changes'
import type { Item } from '../../model/types'
import { CardItem } from '../../cards/CoreCards'
import { SessionTab } from './SessionTab'
import { AVATAR_BADGE_TRANSFORM, avatarFor, avatarId } from '@/lib/subagent-avatar'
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
    // The panel sits under the chat's h1, so its groups start the outline at h2.
    expect(screen.getByRole('heading', { level: 2, name: 'Environment' })).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { level: 2, name: 'Subagents, 3 subagents' }),
    ).toBeInTheDocument()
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

  it('marks a child that was refused tool calls, though it ended done', async () => {
    renderTab(
      sessionRpc({
        children: [
          child('d'),
          child('w', {
            blocked_tools: [
              { tool: 'write_file', reason: 'requires human approval, but this run is unattended' },
              { tool: 'cron', reason: '' },
            ],
          }),
        ],
      }),
    )
    await waitFor(() => expect(rows()).toHaveLength(2))
    const [done, refused] = rows()
    expect(done).not.toHaveAttribute('data-refused')
    expect(done!.querySelector('.ws-subagent-time')).toHaveTextContent('2m 13s')
    expect(refused).toHaveAttribute('data-status', 'done')
    expect(refused).toHaveAttribute('data-refused', 'true')
    expect(refused).toHaveAccessibleName('Child w, Done, 2 refused, 2m 13s. Open session')
    expect(refused!.querySelector('.ws-subagent-time')).toHaveTextContent('2m 13s · 2 refused')
    expect(refused).toHaveAttribute(
      'title',
      expect.stringContaining(
        'write_file: requires human approval, but this run is unattended\ncron',
      ),
    )
  })

  it("shows a child's own status note as plain text, and its attempt", async () => {
    renderTab(
      sessionRpc({
        children: [
          child('d'),
          child('n', {
            status: 'running',
            ended_at: null,
            started_at: Date.now() - 5_000,
            attempt: 2,
            status_note: {
              phase: 'blocked',
              note: '<img src=x onerror=alert(1)>\nwaiting\u202e for the key',
              updated_at: T0,
            },
          }),
        ],
      }),
    )
    await waitFor(() => expect(rows()).toHaveLength(2))
    const [plainRow, noted] = rows()
    expect(plainRow!.querySelector('.ws-subagent-note')).toBeNull()
    const note = noted!.querySelector('.ws-subagent-note')
    expect(note).toHaveAttribute('data-phase', 'blocked')
    // Text, never markup: no element is made from it, and no line break or bidi control survives.
    expect(note).toHaveTextContent('Blocked: <img src=x onerror=alert(1)> waiting for the key')
    expect(note!.querySelector('img')).toBeNull()
    expect(noted).toHaveAccessibleName(/^Child n, Running, attempt 2, [56]s\. Open session$/)
    expect(noted).toHaveAttribute('title', expect.stringContaining('\nBlocked: <img'))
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

  it('reads a session the gateway has not seen yet as one with no subagents, without retrying', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let known = false
    const rpc = sessionRpc({
      children: () => {
        if (!known) {
          throw Object.assign(new RpcError('unknown session'), {
            code: 'NOT_FOUND',
            details: { code: 'session.not_found' },
          })
        }
        return { key: PARENT, children: [child('a1')], total: 1, offset: 0, has_more: false }
      },
    })
    renderTab(rpc)
    // Asked once, answered at once: an empty page, not an error behind two retries.
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(screen.getByRole('heading', { name: 'No subagents yet' })).toBeInTheDocument()
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
    expect(screen.queryByText('Couldn’t load the subagents')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()

    // Its first turn runs and spawns a child: the next poll lists it.
    known = true
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS))
    expect(rows()).toHaveLength(1)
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
    expect(screen.getByRole('heading', { level: 2, name: 'Changes' })).toBeInTheDocument()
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
    // Both polls are back: the changes every 10 s, the children every 5 s.
    const before = rpc.callsTo('checkpoints.summary').length
    const asked = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 100))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked + 1)
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked + 2)
    expect(rpc.callsTo('checkpoints.summary').length).toBeGreaterThan(before)
  })

  it('shows the error with Retry when a later poll is refused, and lists again after Retry', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let refuse = false
    const rpc = sessionRpc({
      children: () => {
        if (refuse) throw rpcError('FORBIDDEN', { code: 'session.read_forbidden' })
        return { key: PARENT, children: [child('a')], total: 1, offset: 0, has_more: false }
      },
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(screen.getByRole('heading', { name: 'Subagents, 1 subagent' })).toBeInTheDocument()

    // The first load answered; the next poll is refused.
    refuse = true
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 100))
    expect(await screen.findByText('Couldn’t load the subagents')).toBeInTheDocument()
    expect(screen.getByText('FORBIDDEN refused')).toBeInTheDocument()
    // Not a list frozen at its last answer: the rows and their count are gone.
    expect(screen.queryByRole('list', { name: 'Subagents of this session' })).toBeNull()
    expect(screen.getByRole('heading', { name: 'Subagents' })).toBeInTheDocument()
    const asked = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS * 3))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked)
    // Nor does an event ask again.
    act(() => rpc.emit('sessions.changed', { key: child('a').key, parent_session_key: PARENT }))
    await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 50))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked)

    // Still refused: Retry asks once and the error stays.
    const retry = () =>
      within(screen.getByText('Couldn’t load the subagents').closest('[role="alert"]')!).getByRole(
        'button',
        { name: /retry/i },
      )
    await user.click(retry())
    await waitFor(() => expect(rpc.callsTo('sessions.children')).toHaveLength(asked + 1))
    await waitFor(() => expect(retry()).toBeEnabled())
    expect(screen.queryByRole('list', { name: 'Subagents of this session' })).toBeNull()
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS * 2))
    expect(rpc.callsTo('sessions.children')).toHaveLength(asked + 1)

    // Allowed again: Retry lists the children and the poll resumes.
    refuse = false
    await user.click(retry())
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(screen.queryByText('Couldn’t load the subagents')).toBeNull()
    const listed = rpc.callsTo('sessions.children').length
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 100))
    expect(rpc.callsTo('sessions.children')).toHaveLength(listed + 1)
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

describe('Session tab: a long list and a long diff', () => {
  it('lays them out in pieces the browser can skip, with every line still there', async () => {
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
      binary: false,
      root: '/w',
    }))
    renderTab(
      sessionRpc({
        summary: { ...SUMMARY, files, files_changed: 1000 },
        diff: (p) => ({ available: true, path: p.path, binary: false, text, truncated: false }),
      }),
    )
    await userEvent.click(await screen.findByRole('button', { name: /^Changes / }))
    const list = await screen.findByRole('list', { name: 'Changed files' })
    const items = within(list).getAllByRole('listitem')
    expect(items).toHaveLength(1000)
    expect(items.every((item) => item.classList.contains('ws-changes-item'))).toBe(true)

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
    // Every changed line has its number, which takes a note.
    expect(within(blocks[2]!).getByRole('button', { name: 'Note line 450' })).toBeInTheDocument()
    expect([...blocks[2]!.querySelectorAll('.hljs-addition')].at(-1)).toHaveTextContent('+line 449')
  })
})

/** A row's avatar. */
function avatarOf(row: Element): Element {
  return row.querySelector('[data-slot="subagent-avatar"]')!
}

/** What an avatar draws: its tile and its shapes, whatever its size and place. */
function drawing(avatar: Element): string {
  return avatar.querySelector('rect')!.outerHTML + avatar.querySelector('g')!.innerHTML
}

/** Each row's avatar markup, by the child's href. */
function avatarsShown(): Map<string, string> {
  return new Map(rows().map((row) => [row.getAttribute('href')!, avatarOf(row).outerHTML]))
}

function hrefOf(key: string): string {
  return `/chat/${key.split(':').slice(1).join('/')}`
}

/** Every row shows what its key alone draws. */
function expectOwnAvatars(keys: readonly string[]) {
  const shown = new Map(
    rows().map((row) => [row.getAttribute('href'), avatarOf(row).getAttribute('data-avatar')]),
  )
  expect(shown.size).toBe(keys.length)
  for (const key of keys) expect(shown.get(hrefOf(key))).toBe(avatarId(avatarFor(key)))
}

describe('Session tab: avatars', () => {
  const STATES = [
    child('q', { status: 'queued', started_at: null, ended_at: null }),
    child('r', { status: 'running', ended_at: null }),
    child('d'),
    child('f', { status: 'failed', task_status: 'timeout' }),
    child('x', { status: 'cancelled', task_status: 'cancelled' }),
  ]
  /** Twelve children, a millisecond apart. */
  const TWELVE = Array.from({ length: 12 }, (_, i) => child(`s${i}`, { created_at: T0 + i }))

  function page(list: () => ChildRowWire[]) {
    return () => {
      const children = structuredClone(list())
      return { key: PARENT, children, total: children.length, offset: 0, has_more: false }
    }
  }

  it('gives each row its own decorative avatar, in every state, under the same badge', async () => {
    renderTab(sessionRpc({ children: STATES }))
    await waitFor(() => expect(rows()).toHaveLength(5))
    for (const [i, row] of rows().entries()) {
      const tile = row.querySelector('.ws-subagent-avatar')!
      expect(tile).toHaveAttribute('aria-hidden', 'true')
      const avatar = tile.querySelector('svg[data-slot="subagent-avatar"]')!
      expect(avatar).toHaveAttribute('aria-hidden', 'true')
      expect(avatar).toHaveAttribute('width', '24')
      // The one rule: what the child's key draws, whatever its state.
      expect(avatar).toHaveAttribute('data-avatar', avatarId(avatarFor(STATES[i]!.key)))
      // The character sits clear of the badge on the lower right corner.
      expect(avatar.querySelector('g')).toHaveAttribute('transform', AVATAR_BADGE_TRANSFORM)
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
    expect(rows()[2]).toHaveAccessibleName('Child d, Done, 2m 13s. Open session')
  })

  it('keeps a child’s avatar when it finishes, when another is spawned and when an earlier one is removed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let list = [
      child('a', { status: 'running', ended_at: null }),
      child('b', { status: 'running', ended_at: null, created_at: T0 + 1 }),
      child('c', { status: 'running', ended_at: null, created_at: T0 + 2 }),
    ]
    const rpc = sessionRpc({ children: page(() => list) })
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(3))
    const before = avatarsShown()
    const change = async (next: ChildRowWire[]) => {
      list = next
      act(() => rpc.emit('sessions.changed', { key: next.at(-1)!.key, parent_session_key: PARENT }))
      await act(() => vi.advanceTimersByTimeAsync(EVENT_SETTLE_MS + 50))
      await waitFor(() => expect(rows()).toHaveLength(next.length))
      const after = avatarsShown()
      for (const href of after.keys())
        if (before.has(href)) expect(after.get(href)).toBe(before.get(href))
      expectOwnAvatars(next.map((row) => row.key))
    }
    // Two finish and a fourth is spawned.
    await change([
      child('a'),
      child('b', { status: 'failed', created_at: T0 + 1 }),
      child('c', { status: 'running', ended_at: null, created_at: T0 + 2 }),
      child('e', { status: 'running', ended_at: null, created_at: T0 + 3 }),
    ])
    // The first child's session is deleted: every later sibling keeps its face and its tile.
    await change(list.slice(1))
    // And the second.
    await change(list.slice(1))
  })

  it('gives the same avatars whatever order the gateway lists the children in', async () => {
    const shown: Map<string, string>[] = []
    const orders = [TWELVE, [...TWELVE].reverse(), [...TWELVE.slice(5), ...TWELVE.slice(0, 5)]]
    for (const order of orders) {
      const view = renderTab(sessionRpc({ children: order }))
      await waitFor(() => expect(rows()).toHaveLength(12))
      expect(rows().map((row) => row.getAttribute('href'))).toEqual(
        order.map((row) => hrefOf(row.key)),
      )
      shown.push(avatarsShown())
      view.unmount()
    }
    for (const other of shown.slice(1))
      for (const [href, markup] of shown[0]!) expect(other.get(href)).toBe(markup)
    // Twelve keys, more than one tile colour and face: not one avatar repeated.
    expect(new Set(shown[0]!.values()).size).toBeGreaterThanOrEqual(10)
  })

  it('keeps every avatar when the next page loads, and a page by itself draws the same', async () => {
    const paged = pagedChildren(130)
    const view = renderTab(sessionRpc({ children: paged }))
    await waitFor(() => expect(rows()).toHaveLength(100))
    const first = avatarsShown()
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() => expect(rows()).toHaveLength(130))
    const all = avatarsShown()
    for (const [href, markup] of first) expect(all.get(href)).toBe(markup)
    expectOwnAvatars(
      Array.from({ length: 130 }, (_, i) => `agent:main:subagent:${String(i).padStart(3, '0')}`),
    )
    view.unmount()

    // The second page alone (a gateway that pages differently): the same avatars for its rows.
    const tail = (paged({ offset: 100, limit: 100 }) as { children: ChildRowWire[] }).children
    renderTab(sessionRpc({ children: tail }))
    await waitFor(() => expect(rows()).toHaveLength(30))
    for (const [href, markup] of avatarsShown()) expect(markup).toBe(all.get(href))
  })

  it('draws the same avatars from the session list on a gateway without sessions.children', async () => {
    // From sessions.children first.
    const view = renderTab(sessionRpc({ children: TWELVE }))
    await waitFor(() => expect(rows()).toHaveLength(12))
    const viaRpc = avatarsShown()
    view.unmount()

    vi.useFakeTimers({ shouldAdvanceTime: true })
    // Newest first, as sessions.list answers.
    let sessions: Record<string, unknown>[] = [
      { key: PARENT },
      ...TWELVE.map((row, i) => ({
        key: row.key,
        parent_session_key: PARENT,
        origin: { task: `Task ${i}` },
        created_at: T0 + i,
        last_task: { status: 'succeeded', created_at: T0 + i, finished_at: T0 + i + 5000 },
      })).reverse(),
    ]
    const rpc = sessionRpc({ methods: ['sessions.list'] })
    rpc.handle('sessions.list', () => ({ sessions: structuredClone(sessions) }))
    renderTab(rpc)
    await waitFor(() => expect(rows()).toHaveLength(12))
    expect(screen.getByText(/Listed from recent sessions/)).toBeInTheDocument()
    expect(rpc.callsTo('sessions.children')).toHaveLength(0)
    const viaList = avatarsShown()
    expect(viaList).toEqual(viaRpc)

    // A finished child is sent a message: its new task moves it to the end of
    // the fallback's order. Its avatar, and every other, stays.
    const moved = TWELVE[2]!.key
    sessions = sessions.map((row) =>
      row.key === moved
        ? { ...row, active_task: { status: 'running', created_at: T0 + 60_000 } }
        : row,
    )
    await act(() => vi.advanceTimersByTimeAsync(SESSIONS_REFRESH_MS + 100))
    await waitFor(() => expect(rows().at(-1)).toHaveAttribute('href', hrefOf(moved)))
    expect(rows().at(-1)).toHaveAttribute('data-status', 'running')
    expect(avatarsShown()).toEqual(viaRpc)
  })

  it('draws the transcript card and the row alike, before and after the tab loads', async () => {
    const shownChild = TWELVE[7]!
    const item = {
      id: 'c1',
      kind: 'subagentCompletion',
      payload: { child_session_key: shownChild.key, status: 'completed' },
    } as unknown as Item
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    const rpc = sessionRpc({
      children: async () => {
        await gate
        return { key: PARENT, children: TWELVE, total: 12, offset: 0, has_more: false }
      },
    })
    renderRoutes(
      [
        {
          path: '/',
          element: (
            <>
              <div data-testid="card">
                <CardItem item={item} answered={false} />
              </div>
              <SessionTab sessionKey={PARENT} agentId="main" active />
            </>
          ),
        },
      ],
      { rpc },
    )
    const card = () => screen.getByTestId('card').querySelector('[data-slot="subagent-avatar"]')
    // The tab has listed nothing yet: the card already shows the child's avatar.
    await waitFor(() => expect(card()).not.toBeNull())
    expect(screen.queryByRole('list', { name: 'Subagents of this session' })).toBeNull()
    const before = card()!.outerHTML
    expect(card()).toHaveAttribute('data-avatar', avatarId(avatarFor(shownChild.key)))
    expect(card()).toHaveAttribute('width', '30')
    // No badge on it, so the character stays centred and full size.
    expect(card()!.querySelector('g')).not.toHaveAttribute('transform')

    release()
    await waitFor(() => expect(rows()).toHaveLength(12))
    const row = rows().find((link) => link.getAttribute('href') === hrefOf(shownChild.key))!
    // The same tile and the same shapes as the row, and nothing about the card changed.
    expect(drawing(avatarOf(row))).toBe(drawing(card()!))
    expect(avatarOf(row).getAttribute('data-avatar')).toBe(card()!.getAttribute('data-avatar'))
    expect(card()!.outerHTML).toBe(before)
    // The card asked the gateway for nothing: the one call is the tab's.
    expect(rpc.callsTo('sessions.children')).toHaveLength(1)
  })
})

describe('Session tab: rows that come and go', () => {
  it('makes room for a new one and lets one go, and says a new state in its place', async () => {
    letThingsMove()
    let list = [child('a'), child('b', { status: 'running', task_status: 'running' })]
    const rpc = sessionRpc({
      children: () => ({ key: PARENT, children: list, total: list.length, offset: 0 }),
    })
    const tab = <SessionTab sessionKey={PARENT} agentId="main" active />
    renderRoutes([{ path: '/', element: withMotion(tab) }], { rpc })
    await screen.findByTestId('motion-ready')
    await waitFor(() => expect(rows()).toHaveLength(2))
    const row = (id: string) => screen.getByText(`Child ${id}`).closest('li')!
    const first = row('b')
    list = [child('b'), child('c', { status: 'running', task_status: 'running' })]
    act(() => rpc.emit('sessions.changed', { key: list[1]!.key, parent_session_key: PARENT }))
    await waitFor(() => expect(row('c')).toBeInTheDocument(), { timeout: 3000 })
    expect(row('c').style.overflow).toBe('hidden')
    expect(row('a')).toHaveAttribute('inert')
    expect(row('b')).toBe(first)
    expect(row('b').querySelector('.ws-subagent-badge svg')).toHaveClass('anim-fade-in')
    await waitFor(() => expect(screen.queryByText('Child a')).toBeNull())
  })
})

describe('Session tab: line notes on the changes', () => {
  /** A gateway that keeps one session's notes, as `sessions.diff_notes.*` do. */
  function notesRpc(initial: Record<string, unknown>[] = []): FakeRpc {
    let stored = { notes: initial, updatedAt: initial.length ? 5 : 0 }
    return sessionRpc()
      .handle('sessions.diff_notes.get', () => ({ sessionKey: PARENT, ...structuredClone(stored) }))
      .handle('sessions.diff_notes.set', (p: { notes?: Record<string, unknown>[] }) => {
        stored = { notes: structuredClone(p.notes ?? []), updatedAt: stored.updatedAt + 1 }
        return { sessionKey: PARENT, ...structuredClone(stored) }
      })
      .handle('chat.send', { runId: 'r1' })
  }

  it('notes a range of lines, keeps it on the gateway and sends it as one message', async () => {
    const user = userEvent.setup()
    const rpc = notesRpc()
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    await user.click(await within(diff).findByRole('button', { name: 'Note line 2' }))
    await user.keyboard('{Shift>}')
    await user.click(within(diff).getByRole('button', { name: 'Note line 3' }))
    await user.keyboard('{/Shift}')
    const field = screen.getByRole('textbox', { name: 'Note on Lines 2–3 (Markdown)' })
    await user.type(field, 'Log instead of print.')
    await user.click(screen.getByRole('button', { name: 'Save note' }))

    await waitFor(() => expect(rpc.callsTo('sessions.diff_notes.set')).toHaveLength(1))
    const [saved] = rpc.callsTo('sessions.diff_notes.set')
    expect(saved).toMatchObject({ sessionKey: PARENT, baseUpdatedAt: 0 })
    expect((saved!.notes as Record<string, unknown>[])[0]).toMatchObject({
      path: 'src/app.py',
      side: 'new',
      start: 2,
      end: 3,
      text: 'Log instead of print.',
      resolved: false,
      anchor: { lines: ["+    print('hi')", '+    return 0'], hunk: '@@ -1,2 +1,3 @@' },
    })
    expect(await screen.findByRole('article', { name: /^src\/app.py:L2-L3: / })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Send 1 note' }))
    // The exact message shows first; nothing is sent until its Send.
    const review = await screen.findByRole('region', { name: 'Message to send' })
    const message = 'Notes on your changes:\n\n- src/app.py:L2-L3\n  > Log instead of print.'
    expect(
      within(review).getByLabelText('The message, exactly as it will be sent').textContent,
    ).toBe(message)
    expect(rpc.callsTo('chat.send')).toEqual([])
    await user.click(within(review).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
    expect(rpc.callsTo('chat.send')[0]).toMatchObject({ sessionKey: PARENT, message })
    expect(typeof rpc.callsTo('chat.send')[0]!.idempotency_key).toBe('string')
    await waitFor(() => expect(rpc.callsTo('sessions.diff_notes.set')).toHaveLength(2))
    const sent = (rpc.callsTo('sessions.diff_notes.set')[1]!.notes as Record<string, unknown>[])[0]
    expect(typeof sent!.sentAt).toBe('number')
    expect(await screen.findByText('Sent 1 note to the session')).toBeInTheDocument()
    await waitFor(() => expect(document.querySelector('.nd-chip--sent')).not.toBeNull())
    // Unresolved, it goes again with the next batch; resolved, it does not.
    expect(screen.getByRole('button', { name: 'Send 1 note' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Resolve' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send notes' })).toBeDisabled())
  })

  it('shows a note whose lines left the diff as outdated, and follows lines that moved', async () => {
    const note = (id: string, lines: string[], start: number) => ({
      id,
      path: 'src/app.py',
      side: 'new',
      start,
      end: start,
      text: `note ${id}`,
      anchor: { lines },
      resolved: false,
      createdAt: 1,
    })
    renderTab(notesRpc([note('gone', ['+    return 2'], 2), note('moved', ['+    return 0'], 9)]))
    await userEvent.click(await screen.findByRole('button', { name: /^Changes / }))
    const outdated = await screen.findByRole('article', { name: /note gone$/ })
    expect(within(outdated).getByText('Outdated')).toBeInTheDocument()
    const moved = screen.getByRole('article', { name: /note moved$/ })
    expect(within(moved).queryByText('Outdated')).toBeNull()
    expect(within(moved).getByText('Line 3')).toBeInTheDocument()
  })

  it('places every note, of files not opened too, in the message before it is sent', async () => {
    const note = (id: string, path: string, lines: string[], start: number) => ({
      id,
      path,
      side: 'new',
      start,
      end: start,
      text: `note ${id}`,
      anchor: { lines },
      resolved: false,
      createdAt: 1,
    })
    const user = userEvent.setup()
    const rpc = notesRpc([
      // Never opened: its lines moved from 9 to 3.
      note('moved', 'new_name.py', ['+    return 0'], 9),
      note('gone', 'src/app.py', ['+    return 2'], 2),
      note('elsewhere', 'src/removed.py', ['+x'], 4),
      note('binary', 'logo.png', ['+x'], 1),
    ])
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    await user.click(await screen.findByRole('button', { name: 'Send 4 notes' }))
    const review = await screen.findByRole('region', { name: 'Message to send' })
    expect(rpc.callsTo('checkpoints.diff').map((c) => c.path)).toEqual(
      expect.arrayContaining(['src/app.py', 'new_name.py']),
    )
    expect(within(review).getByText('1 note on lines changed since')).toBeInTheDocument()
    expect(
      within(review).getByText('1 note on a file not in the change list now'),
    ).toBeInTheDocument()
    expect(
      within(review).getByText("1 note on a file whose diff can't be read now"),
    ).toBeInTheDocument()
    expect(
      within(review).getByLabelText('The message, exactly as it will be sent').textContent,
    ).toBe(
      [
        'Notes on your changes:',
        '',
        '- logo.png:L1 (diff not readable now)',
        '  > note binary',
        '- new_name.py:L3',
        '  > note moved',
        '- src/app.py:L2 (lines changed since)',
        '  > note gone',
        '- src/removed.py:L4 (file not in the change list now)',
        '  > note elsewhere',
      ].join('\n'),
    )
    await user.click(within(review).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('region', { name: 'Message to send' })).toBeNull()
    expect(rpc.callsTo('chat.send')).toEqual([])
  })

  it('sends a confirmed batch once, however fast Send is clicked', async () => {
    const user = userEvent.setup()
    let release: () => void = () => undefined
    const rpc = notesRpc([
      {
        id: 'n1',
        path: 'src/app.py',
        side: 'new',
        start: 3,
        end: 3,
        text: 'x',
        anchor: { lines: ['+    return 0'] },
        resolved: false,
        createdAt: 1,
      },
    ]).handle(
      'chat.send',
      () => new Promise((resolve) => (release = () => resolve({ runId: 'r1' }))),
    )
    renderTab(rpc)
    await user.click(await screen.findByRole('button', { name: /^Changes / }))
    await user.click(await screen.findByRole('button', { name: 'Send 1 note' }))
    const send = within(await screen.findByRole('region', { name: 'Message to send' })).getByRole(
      'button',
      { name: 'Send' },
    )
    send.click()
    send.click()
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
    release()
    expect(await screen.findByText('Sent 1 note to the session')).toBeInTheDocument()
    expect(rpc.callsTo('chat.send')).toHaveLength(1)
  })

  it('takes no notes from a gateway that does not keep them', async () => {
    renderTab(sessionRpc())
    await userEvent.click(await screen.findByRole('button', { name: /^Changes / }))
    const diff = await screen.findByRole('region', { name: 'Diff of src/app.py' })
    expect(await within(diff).findByRole('button', { name: 'Note line 2' })).toBeDisabled()
  })
})
