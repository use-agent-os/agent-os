import { describe, expect, it } from 'vitest'
import {
  ALL_KINDS,
  elapsedMs,
  readTasks,
  runningSummary,
  splitTasks,
  stopCall,
  stopConfirmBody,
  taskState,
  taskStep,
  taskTitle,
  tasksErrorText,
  tasksParams,
  type TaskRow,
} from './logic'

const NOW = 1_800_000_000_000

function taskRow(extra: Partial<TaskRow> = {}): TaskRow {
  return {
    taskId: 't1',
    sessionKey: 'agent:main:webchat:a',
    agentId: 'main',
    kind: 'main',
    status: 'running',
    queuedAt: NOW - 60_000,
    startedAt: NOW - 50_000,
    finishedAt: null,
    parentSessionKey: null,
    title: null,
    currentTool: null,
    toolStartedAt: null,
    acpActivity: null,
    usage: { totalTokens: 0, costUsd: 0 },
    cancel: 'session',
    ...extra,
  }
}

describe('tasks.active params', () => {
  it('asks for finished work too, and for system runs only when System is on', () => {
    expect(tasksParams(false)).toEqual({ includeRecent: true, recentLimit: 50 })
    expect(tasksParams(true)).toEqual({
      includeRecent: true,
      recentLimit: 50,
      kinds: [...ALL_KINDS],
    })
    expect(tasksParams(true).kinds).toContain('heartbeat')
    expect(tasksParams(true).kinds).toContain('memory')
  })

  it('reads a partial or empty answer as no rows', () => {
    expect(readTasks(null)).toEqual([])
    expect(readTasks({})).toEqual([])
    expect(readTasks({ tasks: [taskRow()] })).toHaveLength(1)
  })
})

describe('rows', () => {
  it('splits live rows from finished ones, keeping the order', () => {
    const rows = [
      taskRow({ taskId: 'a' }),
      taskRow({ taskId: 'b', status: 'queued' }),
      taskRow({ taskId: 'c', status: 'succeeded', cancel: null }),
      taskRow({ taskId: 'd', status: 'failed', cancel: null }),
    ]
    const { live, recent } = splitTasks(rows)
    expect(live.map((r) => r.taskId)).toEqual(['a', 'b'])
    expect(recent.map((r) => r.taskId)).toEqual(['c', 'd'])
  })

  it('maps statuses onto the shared glyph states', () => {
    expect(taskState('running')).toBe('working')
    expect(taskState('queued')).toBe('idle')
    expect(taskState('succeeded')).toBe('done')
    expect(taskState('cancelled')).toBe('idle')
    expect(taskState('failed')).toBe('failed')
    expect(taskState('timeout')).toBe('failed')
  })

  it('names a row by its session title, else the end of its key', () => {
    expect(taskTitle(taskRow({ title: 'Release prep' }))).toBe('Release prep')
    expect(taskTitle(taskRow({ sessionKey: 'agent:main:subagent:c1' }))).toBe('subagent:c1')
    expect(taskTitle(taskRow({ sessionKey: 'cron:nightly' }))).toBe('cron:nightly')
  })

  it('says what a live task does: its tool, a harness step, or that it waits', () => {
    expect(
      taskStep(taskRow({ currentTool: 'read_file', toolStartedAt: NOW - 5_000 })),
    ).toMatchObject({ tool: 'read_file', since: NOW - 5_000 })
    expect(taskStep(taskRow())?.text).toBe('Working')
    expect(taskStep(taskRow({ status: 'queued' }))?.text).toBe('Waiting for its turn')
    expect(
      taskStep(
        taskRow({
          kind: 'acp',
          acpActivity: { kind: 'execute', toolCalls: 3, live: true, turnElapsedS: 4 },
        }),
      )?.text,
    ).toBe('Running a command · 3 steps')
    expect(taskStep(taskRow({ status: 'succeeded' }))).toBeNull()
  })

  it('times a run from start to end, or to now while it runs', () => {
    expect(elapsedMs(taskRow(), NOW)).toBe(50_000)
    expect(elapsedMs(taskRow({ status: 'queued', startedAt: null }), NOW)).toBe(60_000)
    expect(elapsedMs(taskRow({ status: 'succeeded', finishedAt: NOW - 20_000 }), NOW)).toBe(30_000)
    expect(elapsedMs(taskRow({ startedAt: NOW + 5_000 }), NOW)).toBe(0)
  })
})

describe('running now', () => {
  it('counts running and waiting work and sums each running session once', () => {
    const summary = runningSummary([
      taskRow({ taskId: 'a', usage: { totalTokens: 1000, costUsd: 0.5 } }),
      taskRow({ taskId: 'b', usage: { totalTokens: 1000, costUsd: 0.5 } }), // same session
      taskRow({
        taskId: 'c',
        sessionKey: 'agent:main:subagent:c1',
        usage: { totalTokens: 200, costUsd: 0.25 },
      }),
      taskRow({
        taskId: 'd',
        status: 'queued',
        sessionKey: 'agent:x:y:z',
        usage: { totalTokens: 9, costUsd: 9 },
      }),
    ])
    expect(summary).toEqual({ running: 3, queued: 1, totalTokens: 1200, costUsd: 0.75 })
  })
})

describe('stop', () => {
  it('calls sessions.abort with the task id, or acp.cancel, and nothing for a finished row', () => {
    expect(stopCall(taskRow())).toEqual({
      method: 'sessions.abort',
      params: { key: 'agent:main:webchat:a', taskId: 't1' },
    })
    expect(
      stopCall(taskRow({ kind: 'acp', cancel: 'acp', sessionKey: 'agent:main:acp:1' })),
    ).toEqual({ method: 'acp.cancel', params: { key: 'agent:main:acp:1' } })
    expect(stopCall(taskRow({ status: 'succeeded', cancel: null }))).toBeNull()
    expect(stopCall(taskRow({ status: 'failed', cancel: 'session' }))).toBeNull()
    expect(stopCall(taskRow({ cancel: null }))).toBeNull()
  })

  it('says child sessions stop too', () => {
    expect(stopConfirmBody(taskRow({ title: 'Prep' }))).toMatch(/child session/i)
    expect(stopConfirmBody(taskRow({ title: 'Prep', cancel: 'acp' }))).toMatch(/child session/i)
    expect(stopConfirmBody(taskRow({ title: 'Prep', status: 'queued' }))).toMatch(/waiting/i)
  })
})

describe('errors', () => {
  it('explains a refusal to a connection the gateway counts as an agent’s', () => {
    const refused = (via: string) =>
      Object.assign(new Error('The task list is the gateway owner’s.'), {
        code: 'tasks.operator_required',
        details: { via },
      })
    expect(tasksErrorText(refused('window'))).toMatch(/Reload the page once the shell has finished/)
    expect(tasksErrorText(refused('token'))).toMatch(/belongs to an agent/)
    expect(tasksErrorText(new Error('gateway busy'))).toBe('gateway busy')
  })
})
