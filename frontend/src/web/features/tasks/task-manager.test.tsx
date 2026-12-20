import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { FakeRpc } from '@/test/fake-rpc'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { RpcError } from '@/lib/ws-rpc'
import type { TaskRow } from './logic'

function row(extra: Partial<TaskRow> = {}): TaskRow {
  return {
    taskId: 't-run',
    sessionKey: 'agent:main:webchat:a',
    agentId: 'main',
    kind: 'main',
    status: 'running',
    queuedAt: NOW - 90_000,
    startedAt: NOW - 80_000,
    finishedAt: null,
    parentSessionKey: null,
    title: 'Release prep',
    currentTool: null,
    toolStartedAt: null,
    acpActivity: null,
    usage: { totalTokens: 1500, costUsd: 0.42 },
    cancel: 'session',
    ...extra,
  }
}

const RUNNING = row({ currentTool: 'read_file', toolStartedAt: NOW - 3_000 })
const CHILD = row({
  taskId: 't-child',
  sessionKey: 'agent:main:subagent:c1',
  kind: 'subagent',
  title: 'Check the tests',
  parentSessionKey: 'agent:main:webchat:a',
  usage: { totalTokens: 500, costUsd: 0.08 },
})
const HARNESS = row({
  taskId: 't-acp',
  sessionKey: 'agent:main:acp:aa01',
  kind: 'acp',
  title: 'Fix the build',
  cancel: 'acp',
  acpActivity: { kind: 'execute', toolCalls: 2, live: true, turnElapsedS: 12 },
  usage: { totalTokens: 0, costUsd: 0 },
})
const DONE = row({
  taskId: 't-done',
  sessionKey: 'agent:coder:webchat:b',
  agentId: 'coder',
  title: 'Old work',
  status: 'succeeded',
  startedAt: NOW - 600_000,
  finishedAt: NOW - 540_000,
  cancel: null,
})

const isLive = (row: TaskRow) => row.status === 'queued' || row.status === 'running'

/** `tasks.active` as the gateway answers it: live rows, or finished ones with `includeLive: false`. */
function tasksRpc(answer: () => TaskRow[], now: number = NOW) {
  return shellRpc()
    .handle('tasks.active', (params: Record<string, unknown>) => {
      const rows = answer()
      return {
        tasks: params.includeLive === false ? rows.filter((r) => !isLive(r)) : rows.filter(isLive),
        now,
      }
    })
    .handle('sessions.subscribe', { subscribed: true })
    .handle('sessions.unsubscribe', { subscribed: false })
    .handle('sessions.abort', { aborted: ['t-run'], children_aborted: [], key: 'x' })
    .handle('acp.cancel', { session_key: 'agent:main:acp:aa01', cancelled: true })
}

const liveCalls = (rpc: FakeRpc) =>
  rpc.callsTo('tasks.active').filter((p) => p.includeLive !== false)
const recentCalls = (rpc: FakeRpc) =>
  rpc.callsTo('tasks.active').filter((p) => p.includeLive === false)

function list(name: RegExp) {
  return screen.getByRole('list', { name })
}

beforeEach(() => {
  resetShellState()
})

describe('Task Manager', () => {
  it('lists running work across sessions with kind, step, parent and usage, then finished work', async () => {
    const rpc = tasksRpc(() => [RUNNING, CHILD, HARNESS, DONE])
    renderShell('/tasks', rpc)

    expect(await screen.findByRole('heading', { name: 'Task Manager', level: 1 })).toBeVisible()
    const live = await waitFor(() => list(/Running and waiting/))
    const rows = within(live).getAllByRole('listitem')
    expect(rows).toHaveLength(3)
    const first = within(rows[0]!)
    expect(first.getByText('Release prep')).toBeVisible()
    expect(first.getByText('read_file')).toBeVisible()
    expect(first.getByText(/1\.5K tokens · \$0\.42/)).toBeVisible()
    const child = within(rows[1]!)
    expect(child.getByText('Subagent')).toBeVisible()
    expect(child.getByRole('link', { name: /From webchat:a/ })).toHaveAttribute(
      'href',
      '/chat/main/webchat/a',
    )
    expect(within(rows[2]!).getByText('Running a command · 2 steps')).toBeVisible()

    const recent = list(/Recently finished/)
    expect(within(recent).getByText('Old work')).toBeVisible()
    expect(within(recent).queryByRole('button', { name: /Stop/ })).toBeNull()
    expect(liveCalls(rpc)[0]).toEqual({})
    expect(recentCalls(rpc)[0]).toEqual({
      includeLive: false,
      includeRecent: true,
      recentLimit: 50,
    })
  })

  it('shows "Running now" totals once per running session', async () => {
    renderShell(
      '/tasks',
      tasksRpc(() => [RUNNING, row({ taskId: 'same' }), CHILD, DONE]),
    )
    const panel = within(
      (await screen.findByRole('heading', { name: 'Running now' })).closest('section')!,
    )
    expect(panel.getByText('3')).toBeVisible() // running
    expect(panel.getByText('2.0K')).toBeVisible() // 1500 + 500, the repeated session once
    expect(panel.getByText('$0.50')).toBeVisible()
  })

  it('stops a turn through sessions.abort after a confirmation that says children stop too', async () => {
    const user = userEvent.setup()
    const rpc = tasksRpc(() => [RUNNING])
    renderShell('/tasks', rpc)
    await user.click(
      await screen.findByRole('button', { name: 'Stop Release prep, Chat, Running' }),
    )

    const dialog = await screen.findByRole('alertdialog')
    expect(
      within(dialog).getByText(/Every running subagent and coding agent under this session/),
    ).toBeVisible()
    expect(rpc.callsTo('sessions.abort')).toEqual([])
    await user.click(within(dialog).getByRole('button', { name: 'Stop run' }))

    await waitFor(() =>
      expect(rpc.callsTo('sessions.abort')).toEqual([
        { key: 'agent:main:webchat:a', taskId: 't-run' },
      ]),
    )
    expect(rpc.callsTo('acp.cancel')).toEqual([])
  })

  it('stops a coding agent through acp.cancel, and cancelling the dialog stops nothing', async () => {
    const user = userEvent.setup()
    const rpc = tasksRpc(() => [HARNESS])
    renderShell('/tasks', rpc)

    await user.click(
      await screen.findByRole('button', { name: 'Stop Fix the build, Coding agent, Running' }),
    )
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    )
    expect(rpc.callsTo('acp.cancel')).toEqual([])

    await user.click(
      screen.getByRole('button', { name: 'Stop Fix the build, Coding agent, Running' }),
    )
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Stop run' }),
    )
    await waitFor(() => expect(rpc.callsTo('acp.cancel')).toEqual([{ key: 'agent:main:acp:aa01' }]))
    expect(rpc.callsTo('sessions.abort')).toEqual([])
  })

  it('reads the list again on tasks.changed, so a tool that ends clears', async () => {
    let rows: TaskRow[] = [RUNNING]
    const rpc = tasksRpc(() => rows)
    renderShell('/tasks', rpc)
    expect(await screen.findByText('read_file')).toBeVisible()

    rows = [row({ currentTool: null, toolStartedAt: null })]
    act(() => rpc.emit('tasks.changed', { reasons: ['tool'] }))
    await waitFor(() => expect(screen.queryByText('read_file')).toBeNull())
    expect(screen.getByText('Working')).toBeVisible()

    rows = []
    act(() => rpc.emit('tasks.changed', { reasons: ['finished'] }))
    expect(await screen.findByText('Nothing is running')).toBeVisible()
  })

  it('reads the list again when a session changes', async () => {
    const rpc = tasksRpc(() => [RUNNING])
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Release prep')).toBeVisible()
    const before = rpc.callsTo('tasks.active').length
    act(() =>
      rpc.emit('sessions.changed', { key: 'agent:main:webchat:a', reason: 'turn_complete' }),
    )
    await waitFor(() => expect(rpc.callsTo('tasks.active').length).toBeGreaterThan(before))
  })

  it('asks for system runs only with System on, keeping the rows shown meanwhile', async () => {
    const user = userEvent.setup()
    let held: (() => void) | null = null
    const rpc = tasksRpc(() => [RUNNING])
    const base = rpc.handlers.get('tasks.active')!
    rpc.handle('tasks.active', (params: Record<string, unknown>) =>
      params.kinds
        ? new Promise((resolve) => {
            held = () => resolve(base(params))
          })
        : base(params),
    )
    renderShell('/tasks', rpc)
    const toggle = await screen.findByRole('switch', { name: /System runs/ })
    expect(toggle).not.toBeChecked()
    expect(await screen.findByText('Release prep')).toBeVisible()
    for (const params of rpc.callsTo('tasks.active')) expect(params).not.toHaveProperty('kinds')

    await user.click(toggle)
    await waitFor(() => expect(held).not.toBeNull())
    // The new read is in flight: the rows stay, no skeleton.
    expect(screen.getByText('Release prep')).toBeVisible()
    expect(screen.queryByRole('status', { name: 'Loading tasks' })).toBeNull()
    const asked = rpc.callsTo('tasks.active').filter((p) => p.kinds)
    expect(asked.length).toBeGreaterThan(0)
    for (const params of asked) {
      expect(params.kinds).toEqual(expect.arrayContaining(['heartbeat', 'memory']))
    }
    act(() => held!())
  })

  it('shows the empty state when nothing runs or ran', async () => {
    renderShell(
      '/tasks',
      tasksRpc(() => []),
    )
    expect(await screen.findByText('Nothing is running')).toBeVisible()
  })

  it('shows an error with Retry when the list cannot be read', async () => {
    const user = userEvent.setup()
    let fail = true
    const rpc = tasksRpc(() => {
      if (fail) throw new Error('gateway busy')
      return [RUNNING]
    })
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Could not load tasks')).toBeVisible()
    expect(screen.getByText('gateway busy')).toBeVisible()
    fail = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Release prep')).toBeVisible()
  })

  it('says so on a gateway without the method', async () => {
    const rpc = tasksRpc(() => [])
    rpc.methods = ['sessions.list']
    renderShell('/tasks', rpc)
    expect(await screen.findByText('This gateway does not list tasks')).toBeVisible()
    expect(rpc.callsTo('tasks.active')).toEqual([])
  })

  it('reads only the live rows on a tool change, and the finished ones too when work finished', async () => {
    const rpc = tasksRpc(() => [RUNNING, DONE])
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Old work')).toBeVisible()
    await waitFor(() => expect(liveCalls(rpc)).toHaveLength(1))
    await waitFor(() => expect(recentCalls(rpc)).toHaveLength(1))

    act(() => rpc.emit('tasks.changed', { reasons: ['tool'] }))
    await waitFor(() => expect(liveCalls(rpc)).toHaveLength(2))
    expect(recentCalls(rpc)).toHaveLength(1)

    act(() => rpc.emit('tasks.changed', { reasons: ['finished', 'tool'] }))
    await waitFor(() => expect(recentCalls(rpc)).toHaveLength(2))
    await waitFor(() => expect(liveCalls(rpc)).toHaveLength(3))
  })

  it('reads everything again on a new connection', async () => {
    const rpc = tasksRpc(() => [RUNNING, DONE])
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Old work')).toBeVisible()
    const [live, recent] = [liveCalls(rpc).length, recentCalls(rpc).length]
    act(() => rpc.emit('_hello', {}))
    await waitFor(() => expect(liveCalls(rpc)).toHaveLength(live + 1))
    await waitFor(() => expect(recentCalls(rpc)).toHaveLength(recent + 1))
  })

  it('reads again once a read in flight settles when a change came meanwhile', async () => {
    let release: (() => void) | null = null
    const rpc = tasksRpc(() => [RUNNING])
    const base = rpc.handlers.get('tasks.active')!
    let hold = false
    rpc.handle('tasks.active', (params: Record<string, unknown>) =>
      hold && params.includeLive !== false
        ? new Promise((resolve) => {
            release = () => resolve(base(params))
          })
        : base(params),
    )
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Release prep')).toBeVisible()
    hold = true
    act(() => rpc.emit('tasks.changed', { reasons: ['tool'] }))
    await waitFor(() => expect(release).not.toBeNull())
    const inFlight = liveCalls(rpc).length
    // A second change while that read is in flight.
    hold = false
    act(() => rpc.emit('tasks.changed', { reasons: ['tool'] }))
    expect(liveCalls(rpc)).toHaveLength(inFlight)
    act(() => release!())
    await waitFor(() => expect(liveCalls(rpc)).toHaveLength(inFlight + 1))
  })

  it('lets go of its listeners and the sessions subscription when it leaves or hides', async () => {
    const rpc = tasksRpc(() => [RUNNING])
    const { unmount } = renderShell('/tasks', rpc)
    expect(await screen.findByText('Release prep')).toBeVisible()
    expect(rpc.listenerCount('tasks.changed')).toBe(1)
    await waitFor(() => expect(rpc.callsTo('sessions.subscribe')).toHaveLength(1))

    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(rpc.listenerCount('tasks.changed')).toBe(0)
    await waitFor(() => expect(rpc.callsTo('sessions.unsubscribe')).toHaveLength(1))

    visibility.mockReturnValue('visible')
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(rpc.listenerCount('tasks.changed')).toBe(1)
    visibility.mockRestore()

    unmount()
    expect(rpc.listenerCount('tasks.changed')).toBe(0)
  })

  it('says why a connection bound to an agent shell is refused', async () => {
    const rpc = tasksRpc(() => [])
    rpc.handle('tasks.active', () => {
      throw Object.assign(new RpcError('The task list is the gateway owner’s.'), {
        code: 'tasks.operator_required',
        details: { via: 'window' },
      })
    })
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Could not load tasks')).toBeVisible()
    expect(screen.getByText(/Reload the page once the shell has finished/)).toBeVisible()
  })

  it('keeps the rows on screen when a later read fails', async () => {
    let fail = false
    const rpc = tasksRpc(() => {
      if (fail) throw new Error('gateway busy')
      return [RUNNING]
    })
    renderShell('/tasks', rpc)
    expect(await screen.findByText('Release prep')).toBeVisible()
    fail = true
    act(() => rpc.emit('tasks.changed', { reasons: ['tool'] }))
    expect(await screen.findByText('gateway busy')).toBeVisible()
    expect(screen.getByText('Release prep')).toBeVisible()
  })

  it('says a Stop came too late when the run had already ended', async () => {
    const user = userEvent.setup()
    const rpc = tasksRpc(() => [RUNNING]).handle('sessions.abort', { aborted: [], key: 'x' })
    renderShell('/tasks', rpc)
    await user.click(
      await screen.findByRole('button', { name: 'Stop Release prep, Chat, Running' }),
    )
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Stop run' }),
    )
    expect(await screen.findByText('It had already ended')).toBeVisible()
  })

  it('times runs on the gateway clock, and shows no run time for a message that never ran', async () => {
    const withdrawn = row({
      taskId: 't-withdrawn',
      title: 'Withdrawn ask',
      status: 'cancelled',
      startedAt: null,
      finishedAt: NOW - 60_000,
      cancel: null,
    })
    // The gateway's clock is 2 minutes ahead of this browser's.
    const rpc = tasksRpc(() => [row({ startedAt: NOW - 60_000 }), withdrawn], NOW + 120_000)
    renderShell('/tasks', rpc)
    const live = await waitFor(() => list(/Running and waiting/))
    await waitFor(() => expect(within(live).getByText(/^3m 0[0-2]s$/)).toBeVisible())
    const recent = list(/Recently finished/)
    expect(within(recent).getByText('Never started')).toBeVisible()
    expect(within(recent).queryByText(/^Ran /)).toBeNull()
  })
})
