import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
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

function tasksRpc(answer: () => TaskRow[]) {
  return shellRpc()
    .handle('tasks.active', () => ({ tasks: answer(), now: NOW }))
    .handle('sessions.subscribe', { subscribed: true })
    .handle('sessions.unsubscribe', { subscribed: false })
    .handle('sessions.abort', { aborted: ['t-run'], children_aborted: [], key: 'x' })
    .handle('acp.cancel', { session_key: 'agent:main:acp:aa01', cancelled: true })
}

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
    expect(rpc.callsTo('tasks.active')[0]).toEqual({ includeRecent: true, recentLimit: 50 })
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
    await user.click(await screen.findByRole('button', { name: 'Stop Release prep' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText(/Every child session it started/)).toBeVisible()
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

    await user.click(await screen.findByRole('button', { name: 'Stop Fix the build' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    )
    expect(rpc.callsTo('acp.cancel')).toEqual([])

    await user.click(screen.getByRole('button', { name: 'Stop Fix the build' }))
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

  it('asks for system runs only with System on', async () => {
    const user = userEvent.setup()
    const rpc = tasksRpc(() => [])
    renderShell('/tasks', rpc)
    const toggle = await screen.findByRole('switch', { name: /System runs/ })
    expect(toggle).not.toBeChecked()
    await waitFor(() => expect(rpc.callsTo('tasks.active')).toHaveLength(1))
    expect(rpc.callsTo('tasks.active')[0]).not.toHaveProperty('kinds')

    await user.click(toggle)
    await waitFor(() => expect(rpc.callsTo('tasks.active').length).toBeGreaterThan(1))
    const last = rpc.callsTo('tasks.active').at(-1)!
    expect(last.kinds).toEqual(expect.arrayContaining(['heartbeat', 'memory']))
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
})
